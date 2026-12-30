"""Replay continuous FEC bursts with a bounded pulse history on CPU and CUDA."""

import itertools
import math
import resource
import time
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from ..backannotate.__main__ import compare_devices
from ..backannotate.fit import physical_words, restore
from ..backannotate.generic import transfer
from ..backannotate.replay import launch_margin
from ..compiled import launch_groups
from ..compiled.samples import graph_hash
from ..predict import digest, load
from . import BENCH, HERE, REFERENCE, fingerprint, fixture, save
from .plan import capture_window


def trajectory(model, words, start, stop, device):
    # One predecessor per combinational level, one at TX, and two retained
    # launches for the oldest output and cross-boundary spacers.
    base = max(0, start - model.graph["depth"] - 3)
    keep = min(start, 2)
    bits, edges, _, _ = model.replay(words[base:stop], device)
    cut = start - base - keep
    return bits[:, cut:], edges[:, cut:]


def compare(cpu_bits, cuda_bits, cpu, cuda):
    if not np.array_equal(cpu_bits, cuda_bits):
        raise ValueError("CPU and CUDA disagree on pulse polarity")
    result = {"edges_fs_sha256": digest(cpu)}
    compare_devices(result, {"edges_fs_sha256": digest(cuda)}, cpu, cuda)
    return result


class Summary:
    def __init__(self, model, calibration, stream, stress):
        self.model = model
        self.calibration = calibration
        self.stream = stream
        self.stress = stress
        self.counts = Counter()
        self.worst = {}
        self.active = {k: Counter() for k in ("all", "payload")}
        self.first_lead = {}

    def minimum(self, name, grid, ids, base):
        if not grid.size:
            return
        self.counts[name] += int((grid <= 0).sum())
        i, j = np.unravel_index(grid.argmin(), grid.shape)
        point = [round(float(grid[i, j]), 6), int(ids[i]), base + int(j)]
        if name not in self.worst or point < self.worst[name]:
            self.worst[name] = point

    def activity(self, start, edges, live):
        m = self.model
        tx = edges[: m.size]
        finish = tx[..., 0].max(0)
        young = tx[..., 1].min(0) > finish
        older = np.ones(len(finish), dtype=bool)
        payload = np.array(live, dtype=bool)
        for k in (1, 2):
            if len(live) <= k:
                break
            stamp = finish[k:] + k * m.period
            old = edges[m.size :, :-k]
            on = ((old[..., 0] <= stamp) & (old[..., 1] > stamp)).any(0)
            older[k:] &= on
            payload[k:] &= live[:-k]
            first = edges[m.outputs, :-k, 0].min(0)
            lead = first - stamp
            current = np.arange(k, len(finish)) >= start
            for group, use in (("all", current), ("payload", current & payload[k:])):
                counts = self.active[group]
                if k == 1 and use.any():
                    value = float(lead[use].min())
                    self.first_lead[group] = min(
                        self.first_lead.get(group, value), value
                    )
                counts[f"windows_{k + 1}"] += int(use.sum())
                counts[f"before_first_output_{k + 1}"] += int(
                    (use & young[k:] & (lead > 0)).sum()
                )
                counts[f"active_{k + 1}"] += int((use & young[k:] & older[k:]).sum())

    def observe(self, first, stop, bits, edges):
        m = self.model
        skip = min(first, 2)
        base = first - skip
        j = max(1, skip)
        early, late = 1 - self.stress, 1 + self.stress
        rise, fall = edges[..., 0], edges[..., 1]
        gap = m.period + early * rise[:, j:] - late * fall[:, j - 1 : -1]
        ids = np.arange(m.count)
        self.minimum(
            "width", early * fall[:, skip:] - late * rise[:, skip:], ids, first
        )
        self.minimum("gap", gap, ids, base + j)
        self.minimum("reset", gap - m.tau[:, None] * math.log(5), ids, base + j)
        self.minimum("tx_gap", gap[: m.size], ids[: m.size], base + j)
        self.minimum("receiver_gap", gap[m.outputs], m.outputs, base + j)
        for _, group, pins, _, _ in m.groups:
            up, down = rise[pins], fall[pins]
            self.minimum(
                "overlap",
                early * down.min(1)[:, skip:] - late * up.max(1)[:, skip:],
                group,
                first,
            )
            self.minimum(
                "input_gap",
                m.period + early * up.min(1)[:, j:] - late * down.max(1)[:, j - 1 : -1],
                group,
                base + j,
            )
        decoded = bits[m.outputs] ^ m.invert[:, None]
        previous = np.zeros_like(decoded)
        previous[:, 1:] = decoded[:, :-1]
        changed = decoded != previous
        changed[:, :skip] = False
        self.counts["changes"] += int(changed.sum())
        dt = m.rx[np.arange(m.width)[:, None], decoded] + rise[m.outputs, :, None]
        # Negate for a maximum with the same stable tie break.
        if changed.any():
            self.minimum(
                "first_contamination", np.where(changed, dt[..., 0], np.inf), ids, base
            )
            self.minimum(
                "negative_settle", np.where(changed, -dt[..., 1], np.inf), ids, base
            )
        if not self.stress:
            self.activity(skip, edges, [live for _, _, live in self.stream[base:stop]])
            tx = bits[: m.size, max(skip - 1, 0) :]
            for key, row in launch_margin(tx, self.calibration).items():
                self.counts["tx_" + key] += row["count"]

    def finish(self):
        first = self.worst.pop("first_contamination", None)
        last = self.worst.pop("negative_settle", None)
        result = {
            "minimum_ps_pair_launch": self.worst,
            "nonpositive": {k: self.counts[k] for k in self.worst},
            "d_transitions": self.counts["changes"],
        }
        if first:
            last[0] = -last[0]
            result.update(
                first_contamination_ps_bit_launch=first,
                latest_settle_ps_bit_launch=last,
            )
            result["capture"] = {
                str(k): capture_window(
                    self.calibration,
                    self.model.period,
                    k,
                    first[0],
                    last[0],
                    self.stress,
                )
                for k in (1, 2, 3)
            }
        if not self.stress:
            result["occupancy"] = self.active
            result["tx_pair_changes"] = [self.counts["tx_0"], self.counts["tx_1"]]
        return result


def replay(graph, calibration, stream, *, chunk=192, cuda=False, flight=False):
    if len(stream) < 3 or chunk < 3:
        raise ValueError("at least three launches required")
    m = restore(graph, calibration)
    words = physical_words(graph, [x for x, _, _ in stream])
    devices = ["cpu", "cuda"] if cuda else ["cpu"]
    if cuda and not torch.cuda.is_available():
        raise RuntimeError("CUDA requested, but unavailable")
    seconds = dict.fromkeys(devices, 0.0)
    raw = {name: sha256() for name in devices}
    summaries = {s: Summary(m, calibration, stream, s) for s in (0, 0.05)}
    max_error = 0
    ties = []
    previous = {}
    for start in range(0, len(stream), chunk):
        stop = min(start + chunk, len(stream))
        keep = min(start, 2)
        for device in devices:
            t = time.perf_counter()
            bits, edges = trajectory(m, words, start, stop, device)
            seconds[device] += time.perf_counter() - t
            if not np.isfinite(edges).all():
                raise ValueError(f"nonfinite {device} pulse")
            if keep and not np.allclose(
                previous[device], edges[:, :keep], rtol=0, atol=1e-7
            ):
                raise ValueError(f"history discontinuity at {start} on {device}")
            previous[device] = edges[:, -2:].copy()
            raw[device].update(
                np.rint(edges[:, keep:] * 1000)
                .astype("<i8")
                .transpose(1, 0, 2)
                .tobytes()
            )
            if device == "cpu":
                cpu_bits, cpu = bits, edges
                decoded = bits[m.outputs, keep:] ^ m.invert[:, None]
                for j, (_, expected, _) in enumerate(stream[start:stop]):
                    if (
                        sum(int(v) << i for i, v in enumerate(decoded[:, j]))
                        != expected
                    ):
                        raise ValueError(f"wrong kernel result on launch {start + j}")
            else:
                match = compare(
                    cpu_bits[:, keep:], bits[:, keep:], cpu[:, keep:], edges[:, keep:]
                )
                max_error = max(max_error, match["cuda_max_error_ps"])
                if "rounding_ties_fs" in match:
                    ties.append([start, match])
        for summary in summaries.values():
            summary.observe(start, stop, cpu_bits, cpu)
    result = {
        "graph": graph["name"],
        "graph_sha256": graph_hash(graph),
        "calibration_sha256": fingerprint(calibration),
        "stream_sha256": fingerprint(stream),
        "period_ps": m.period,
        "slots": len(stream),
        "payload_slots": sum(row[2] for row in stream),
        "identical_neighbors": sum(a == b for a, b in itertools.pairwise(words)),
        "output_bit_checks": m.width * len(stream),
        "driver_pulses": m.count * len(stream),
        "launch_pairs": m.size,
        "dual_transmitters": sum(len(ids) == 2 for ids in launch_groups(graph)),
        "edges_fs_sha256": {
            device: hasher.hexdigest() for device, hasher in raw.items()
        },
        "stress": {str(key): summary.finish() for key, summary in summaries.items()},
    }
    if flight:
        result["minimum_first_output_lead_ps"] = {
            key: round(v, 6) for key, v in summaries[0].first_lead.items()
        }
    if cuda:
        result["cuda_max_error_ps"] = max_error
        result["cuda_rounding_ties"] = ties
    costs = {
        "chunk": chunk,
        "replay_seconds": seconds,
        "cpu_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "torch_version": torch.__version__,
    }
    if cuda:
        costs.update(
            device=torch.cuda.get_device_name(),
            cuda=torch.version.cuda,
            cuda_peak_reserved_bytes=torch.cuda.max_memory_reserved(),
        )
    return result, costs


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--bench", type=Path, default=BENCH)
    parser.add_argument("--plan", type=Path, default=HERE / "plan.json")
    parser.add_argument("--cuda", action="store_true")
    parser.add_argument("--chunk", type=int, default=192)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fit", type=Path)
    mode.add_argument(
        "--shortest", action="store_true", help="shortest positive stressed k2 trial"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--costs", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(1)
    graph = load(args.graph)
    rows = fixture(graph, args.bench)
    if args.fit:
        cal = load(args.fit)
    else:
        frozen = load(args.plan)
        ref = load(REFERENCE)
        if (
            graph_hash(graph) != frozen["graph_sha256"]
            or fingerprint(ref) != frozen["reference_sha256"]
            or fingerprint(rows[: frozen["prefix_length"]]) != frozen["prefix_sha256"]
        ):
            raise ValueError("wrong reference, training prefix or graph")
        period = frozen["k2_test_ps"]
        if args.shortest:
            period = min(
                t["period_ps"]
                for t in frozen["trials"]
                if t["stress"]["0.05"]["capture"]["2"]["minimum_ps"] > 0
            )
        cal = transfer(graph, ref, period)
    report, costs = replay(
        graph, cal, rows, chunk=args.chunk, cuda=args.cuda, flight=args.shortest
    )
    save(args.out, report)
    save(args.costs, costs)
