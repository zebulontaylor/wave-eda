"""Replay arbitrary unit-depth pulse networks with optional measured calibration."""

from hashlib import sha256

import numpy as np
import torch

from ..model import Samples, previous
from ..predict import digest, guarded, load
from ..routed.portable import encode
from ..routed.tensor import TensorOps
from . import clock_rows, degrees, launch_groups, library
from .samples import check, emit, graph_hash, physical_words, sample
from .train import groups


def wires(graph, route, estimated, guide, tight, lower_sha256):
    count = len(graph["nodes"]) + len(graph["inputs"])
    nominal = np.ones((count, 2))
    nominal[graph["outputs"]] = 3
    if route is None:
        if estimated or guide:
            raise ValueError("estimated loads need a placement directory")
        return np.zeros_like(nominal), np.zeros(count), {"method": "nominal"}
    layout = load(route / "graph.json")
    if (
        layout["lower_sha256"] != lower_sha256
        or layout["topology"] != "compiled"
        or layout["profile"] != ("tight" if tight else "folded")
    ):
        raise ValueError("placement uses a different graph or cell profile")
    if estimated or guide or not (route / "rc.json").is_file():
        from surfing.compile_rc import predict

        rc = predict(route, guide=guide)["rc"]
        kind = "guide" if guide else "placement"
    else:
        rc = load(route / "rc.json")
        kind = "extracted"
    actual = np.array(
        [[rc[f"{rail}{i}"]["cap_ff"] for rail in "nt"] for i in range(count)]
    )
    # Charge the local timing chain up to this stage. Retain the generated
    # branch and leaf occupancy from the calibrated clock equation.
    path = np.zeros(count)

    def load_ff(net):
        return rc.get(net, {}).get("cap_ff", 0)

    totals = {}
    for i, k, level, branch, leaf, _ in clock_rows(graph):
        if (k, level) not in totals:
            totals[k, level] = totals.get((k, level - 1), 0) + sum(
                load_ff(f"b{k}_{stage}{level}") - 1 for stage in ("neg", "clk")
            )
        path[i] = (
            totals[k, level]
            + load_ff(f"b{k}_{level}")
            + 0.4 * load_ff(f"p{k}_{level}_b{branch}")
            + 0.55 * load_ff(f"p{k}_{level}_l{leaf}")
        )
    if not np.isfinite(actual).all() or not np.isfinite(path).all() or actual.min() < 0:
        raise ValueError("invalid wire loads")
    # Placement diagnostics evolve independently of the wire loads used here.
    if kind != "extracted":
        rc = {net: row["cap_ff"] for net, row in rc.items()}
    stamp = sha256(encode(rc)).hexdigest()
    return actual - nominal, path, {"method": kind, "rc_sha256": stamp}


def table(values, states, slots):
    out = np.empty((len(states), slots, values.shape[-1]))
    for i, row in enumerate(states):
        out[i] = np.median(values[i], axis=0)
        for s in np.unique(row):
            out[i, s] = np.median(values[i, row == s], axis=0)
    return out


class Screen:
    def __init__(
        self,
        graph,
        corner="tt",
        period=None,
        *,
        tight=False,
        route=None,
        estimated=False,
        guide=None,
        lower_sha256=None,
        training=None,
    ):
        emit.levels(graph)
        self.graph = graph
        self.corner = corner
        self.period = emit.PERIOD_PS[corner] if period is None else period
        if type(self.period) is not int or self.period < 240:
            raise ValueError("period must be an integer of at least 240 ps")
        fit = library()[corner]
        self.fit = fit
        self.size = len(graph["inputs"])
        self.count = self.size + len(graph["nodes"])
        self.width = len(graph["outputs"])
        self.outputs = np.array(graph["outputs"])
        self.invert = np.array(graph["output_invert"], dtype=int)
        self.groups = list(groups(graph))
        self.change, paths, self.route = wires(
            graph, route, estimated, guide, tight, lower_sha256
        )
        self.shifts = np.array([[0.0, 0.0]] * self.count)
        self.tau = np.zeros(self.count)
        fan = degrees(graph)
        self.tx = np.array(fit["tx"])[[fan[i] - 1 for i in graph["inputs"]]]
        self.rx = np.broadcast_to(np.array(fit["rx"]), (self.width, 2, 2)).copy()
        self.adjust = np.zeros((self.count, 2, 2))
        self.clock = np.empty((self.count, 2, 2))
        for i, _, _, _, _, row in clock_rows(graph):
            self.clock[i] = np.array(fit["clock"]) @ row + paths[i] * fit["scale"]
        self.profile = "tight" if tight else "folded"
        labels = ["tx"] * self.size + [n["op"] for n in graph["nodes"]]
        self.shifts = np.array([fit["load_slopes"][k] for k in labels])
        self.tau = np.array([fit["tau_ps"][k] for k in labels])
        self.evidence = None
        self.words = None
        if training is not None:
            row = sample(graph, training)
            meta = row["meta"]
            if (
                meta["corner"] != corner
                or meta["source"]["period_ps"] != self.period
                or meta["profile"] != self.profile
            ):
                raise ValueError("training needs matching corner, period and profile")
            nom = meta["annotation"].get("ideal", False)
            if nom != (route is None):
                raise ValueError("training and forecast need the same layout")
            if not nom:
                spef = route / "routed.spef"
                if (
                    self.route["method"] != "extracted"
                    or sha256(spef.read_bytes()).hexdigest()
                    != meta["annotation"]["spef_sha256"]
                ):
                    raise ValueError("training requires its exact extracted wires")
            self.calibrate(row)

    def calibrate(self, row):
        meta = row["meta"]
        self.words = meta["source"]["words"]
        self.evidence = meta["samples_sha256"]
        data, bits, f = row["data"], row["bits"], row["clock"]
        self.clock = np.stack((f[:, 0], np.median(f[:, 1:], axis=1)), axis=1)
        tx = bits[: self.size]
        self.tx = table(data[: self.size] - f[: self.size], previous(tx, 2) * 2 + tx, 6)
        self.change[: self.size] = 0
        # Fit gate residuals against measured predecessors only in calibration.
        physical = physical_words(self.graph, self.words)
        _, teacher, _, _ = self.replay(physical, "cpu", row)
        self.adjust = table(data - teacher, bits, 2)
        self.adjust[: self.size] = 0
        delays = {}
        for q, b, j, a, z in row["rx"]:
            delays.setdefault((q, b), []).append(
                np.array([a, z]) - data[self.outputs[q], j, 0]
            )
        for k, dt in delays.items():
            self.rx[k] = np.median(dt, axis=0)
        _, estimated, _, _ = self.replay(physical, "cpu")
        spacing = self.period + estimated[:, 1:, 0] - estimated[:, :-1, 1]
        fraction = np.clip(row["lows"] / (meta["supply_v"] / 2), 1e-5, 0.99999)
        self.tau = np.maximum(1, (-spacing / np.log(fraction)).max(1))

    def replay(self, stream, device, teacher=None):
        """Replay physical pair words. evaluate() handles logical launch aliases."""
        n = len(stream)
        xp = TensorOps(device)
        move = lambda a: torch.as_tensor(a, device=device)
        ids = xp.arange(self.count)[:, None]
        roots = xp.arange(n).clamp_max(1)
        times = (
            move(self.clock)[:, roots] if teacher is None else move(teacher["clock"])
        )
        source = None if teacher is None else move(teacher["data"])
        bits = torch.empty((self.count, n), dtype=torch.long, device=device)
        tx = move([[x >> i & 1 for x in stream] for i in range(self.size)])
        bits[: self.size] = tx
        state = previous(tx, 2, xp) * 2 + tx
        edges = torch.empty_like(times)
        cap, slopes, adjust = map(move, (self.change, self.shifts, self.adjust))
        edges[: self.size] = (
            times[: self.size]
            + move(self.tx)[ids[: self.size], state]
            + cap[ids[: self.size], tx][..., None] * slopes[: self.size, None, :]
        )
        overlap = torch.full_like(bits, torch.inf, dtype=torch.float64)
        gaps = torch.full_like(overlap, torch.inf)
        scale = self.fit["scale"]
        coeff = {
            k: [move(np.array(a)) for a in pair]
            for k, pair in self.fit["coeff"].items()
        }
        step = max(1, 65536 // n)
        for op, nodes, args, mask, fan in self.groups:
            for j in range(0, len(nodes), step):
                s = slice(j, j + step)
                active, pins = move(nodes[s]), move(args[s])
                values = bits[pins].permute(0, 2, 1) ^ move(mask[s])[:, None, :]
                count = values.sum(-1)
                b = (
                    count == 2
                    if op == "sand"
                    else count >= 2
                    if op == "smaj"
                    else count % 2
                ).long()
                bits[active] = b
                waves = (edges if source is None else source)[pins].permute(0, 2, 1, 3)
                overlap[active] = waves[..., 1].amin(-1) - waves[..., 0].amax(-1)
                gaps[active, 1:] = (
                    self.period
                    + waves[:, 1:, :, 0].amin(-1)
                    - waves[:, :-1, :, 1].amax(-1)
                )
                x = Samples(
                    values,
                    waves / scale,
                    times[active] / scale,
                    move(fan[s]),
                    self.period / scale,
                )
                features, base, _ = x.features(op, 3, xp)
                delay = torch.stack(
                    [a @ c for a, c in zip(features, coeff[op], strict=True)], -1
                )
                index = (active[:, None], b)
                edges[active] = (
                    (base + delay) * scale
                    + cap[index][..., None] * slopes[active, None, :]
                    + adjust[index]
                )

        def minimum(matrix):
            index = int(matrix.argmin())
            return {
                "gate": index // n,
                "launch": index % n,
                "ps": round(float(matrix.flatten()[index]), 3),
            }

        return bits.cpu().numpy(), edges.cpu().numpy(), minimum(overlap), minimum(gaps)

    def evaluate(self, rows, read=None, device="cpu"):
        check(self.graph, rows)
        if read is not None and (not np.isfinite(read) or read <= 0):
            raise ValueError("read delay must be finite and positive")
        words = [x for x, _ in rows]
        bits, data, overlap, clear = self.replay(physical_words(self.graph, words), device)
        if not np.isfinite(data).all():
            raise ValueError("timing diverged")
        b = bits[self.outputs] ^ self.invert[:, None]
        if any(
            sum(int(bit) << i for i, bit in enumerate(b[:, j])) != y
            for j, (_, y) in enumerate(rows)
        ):
            raise ValueError("replay disagrees with physical arithmetic")
        changed = b != previous(b, 0)
        dt = self.rx[np.arange(self.width)[:, None], b] + data[self.outputs, :, 0, None]

        def endpoint(which):
            valid = changed.copy()
            if which == 0:
                valid[:, 0] = False
            if not valid.any():
                return None, None
            sign = 1 if which else -1
            scores = np.where(valid, sign * dt[..., which], -np.inf)
            pin, j = np.unravel_index(scores.argmax(), scores.shape)
            return float(dt[pin, j, which] + (0 if which else self.period)), [
                int(self.outputs[pin]),
                int(j),
            ]

        start, setup = endpoint(1)
        end, hold = endpoint(0)
        window = [start, end]
        available = None not in window
        if read is None and available:
            read = round((start + end) / 2)
        gaps = self.period + data[:, 1:, 0] - data[:, :-1, 1]
        tau = self.tau[:, None]
        if self.evidence is None:
            tau = tau * (
                1 + self.change[np.arange(self.count)[:, None], bits[:, :-1]] / 18
            )
        residual = 0.5 * np.exp(-np.maximum(gaps, 0) / tau)
        i, j = np.unravel_index(residual.argmax(), residual.shape)
        widths = data[..., 1] - data[..., 0]
        warnings = {
            "storage": int(available and not guarded(window, read)),
            "reset": int((residual >= 0.1).sum()),
            "width": int((widths <= 0).sum()),
            "input_overlap": int(overlap["ps"] <= 0),
            "input_gap": int(clear["ps"] <= 0),
        }
        result = {
            "prediction": "fail"
            if any(warnings.values())
            else "pass"
            if available
            else "unknown",
            "period_ps": self.period,
            "corner": self.corner,
            "profile": self.profile,
            "graph_sha256": graph_hash(self.graph),
            "stimulus_sha256": sha256(encode(rows)).hexdigest(),
            "training_sha256": self.evidence,
            "same_calibration_words": self.words == words,
            "layout": self.route,
            "launches": len(words),
            "pairs": self.count,
            "read_ps": read,
            "q_ps": [None if v is None else round(v, 3) for v in window],
            "settle": setup,
            "next_change": hold,
            "warnings": warnings,
            "input_overlap": overlap,
            "input_gap": clear,
            "min_gap_ps": round(float(gaps.min()), 3),
            "min_width_ps": round(float(widths.min()), 3),
            "worst_reset": {
                "gate": int(i),
                "launch": int(j) + 1,
                "fraction_of_supply": round(float(residual[i, j]), 6),
            },
            "isolated_fallback": sorted(
                set(self.fit["isolated"]) & {n["op"] for n in self.graph["nodes"]}
            ),
            "edges_fs_sha256": digest(data),
        }
        if "input_bits" in self.graph or self.graph.get("capture_lead"):
            groups = launch_groups(self.graph)
            levels = {node["id"]:node["level"] for node in self.graph["nodes"]}
            result["topology"] = {
                "logical_bits": emit.launch_ids(self.graph)[-1]+1,
                "launch_pairs": self.size,
                "transmitters": len(groups),
                "dual_transmitters": sum(len(group) == 2 for group in groups),
                "capture_levels": [levels[i] for i in self.graph["outputs"]],
                "capture_lead": self.graph.get("capture_lead", 0),
                "launch_model": "local_transition_medians" if self.evidence else "single_tx_per_pair",
            }
        return result, data
