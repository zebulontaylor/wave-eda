"""Find capture or reset challenges for the registered TT tile, including drain clocks."""

import gzip
import json
from argparse import ArgumentParser
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from ...native import digest as word_digest
from ...native import words
from ..metrics import confusion, errors, stats
from ..model import previous
from ..predict import PHYSICAL, digest, load
from .forecast import HERE
from .holdout import gap, waveform_stats, worst
from .portable import ARRAYS, encode, restore
from .probe import WORK
from .rail_state import predictions, rate_table
from .signals import stamps
from .stream import fit_stream
from .stress import record
from .tensor import check

# isort: split
from surfing.readout import registered as rd

ARCHIVE = HERE / "registered624.json.gz"
BASE = PHYSICAL / "readout/registered-tile.json"
PINS = BASE.with_name("registered-tile-pins.json")
DRAIN = rd.connected.DRAIN


def design(stress=False, custom=None):
    """Use the routed register deck unchanged except for explicitly supplied operands."""
    config = load(BASE)
    route = rd.physical.BUILD / config["annotation"]["route"]
    period = config["source"]["period_ps"]
    high, phase = config["high_ps"], config["data_offset_ps"]
    return rd.circuit(route, period, high, phase, stress=stress, vectors=custom)


def bounds(events, bit, launch):
    """Measured D-pin departure from the old state and settlement of the new state."""
    records = events["windows"][f"pin_xout{bit}_d"]
    before, after = records[launch + DRAIN - 1 : launch + DRAIN + 1]
    if before[0] == after[0]:
        raise ValueError("expected a data transition")
    return np.array([before[2], after[1]])


def calibrate(folder):
    template = restore("tile680")
    base = load(BASE)
    d = rd.readout(design())
    if d["graph"] != template.circuit["graph"] or d["source"] != base["source"]:
        raise ValueError("incompatible registered arithmetic")
    if sha256(d["deck"].encode()).hexdigest() != base["deck_sha256"]:
        raise ValueError("wrong training deck")
    rc = load(rd.physical.BUILD / d["annotation"]["route"] / "rc.json")
    caps = np.array(
        [[rc[f"{c}{i}"]["cap_ff"] for c in "nt"] for i in range(len(template.tau))]
    )
    model = fit_stream(
        d, folder, base["output"]["read_ps"], template.prior, template.correction, caps
    )
    if (
        model.source != base["samples_sha256"]
        or sha256(PINS.read_bytes()).hexdigest() != base["events_sha256"]
        or (folder / "pins.json").read_bytes() != PINS.read_bytes()
    ):
        raise ValueError("wrong nominal samples")
    lows = waveform_stats(d, folder, range(len(model.tau)))
    stream = d["source"]["words"]
    events = load(PINS)
    # Use sampled stable windows at the local D pins, not interpolated SR voltages.
    _, data, rx, _ = stamps(d, folder, False)
    outputs = d["graph"]["outputs"]
    roots = np.array(rd.replay.roots(d))
    clock_delay = (
        np.array([events["half"][k]["rise_ps"] for k in d["capture_clocks"]]) - roots
    )
    bits = model.replay(stream)[0][outputs]
    seen = np.zeros((len(outputs), 2), dtype=int)
    for k, op in enumerate(outputs):
        samples = [[], []]
        for i, j, _, _ in rx:
            if i == op:
                samples[bits[k, j]].append(
                    bounds(events, k, j) - roots[j] - data[i, j, 0]
                )
        for bit, rows in enumerate(samples):
            seen[k, bit] = len(rows)
            if rows:
                model.receiver[k, bit] = np.median(rows, axis=0)
            else:
                model.receiver[k, bit] += np.array([-2.5, 2.5])
    return encode(
        {
            "samples_sha256": model.source,
            "events_sha256": base["events_sha256"],
            "shared_sha256": sha256(
                encode([template.prior, template.correction])
            ).hexdigest(),
            "spef_sha256": d["annotation"]["spef_sha256"],
            "slew_ps": {
                k: base["output"]["measured_ps"][k] for k in ("clock_slew", "data_slew")
            },
            "budget_ps": base["output"]["budget_ps"],
            "clock_delay_ps": np.stack(
                (clock_delay.min(1), clock_delay.max(1)), axis=-1
            ).round(3),
            "seen": seen,
            "rates": rate_table(model, stream, lows),
            **{k: getattr(model, k) for k in (*ARRAYS, "cap_ff")},
        }
    )


def calibrated():
    shared = restore("tile680")
    params = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    base = load(BASE)
    if (
        params["shared_sha256"]
        != sha256(encode([shared.prior, shared.correction])).hexdigest()
        or params["spef_sha256"] != base["annotation"]["spef_sha256"]
        or params["events_sha256"] != sha256(PINS.read_bytes()).hexdigest()
        or params["samples_sha256"] != base["samples_sha256"]
        or params["budget_ps"] != base["output"]["budget_ps"]
    ):
        raise ValueError("changed registered reference")
    d = shared.circuit | {"source": base["source"], "annotation": base["annotation"]}
    return replace(
        shared,
        circuit=d,
        source=params["samples_sha256"],
        read=base["output"]["read_ps"],
        **{k: np.array(params[k]) for k in (*ARRAYS, "cap_ff")},
    ), params


def margins(model, params, bits, data):
    """Measure launch j setup against clock j+3 and hold against clock j+2."""
    outputs = np.array(model.circuit["graph"]["outputs"])
    b = bits[outputs]
    changed = b != previous(b, 0)
    pin = np.arange(len(b))[:, None]
    times = data[outputs, :, 0, None] + model.receiver[pin, b]
    period = model.circuit["source"]["period_ps"]
    delay = np.array(params["clock_delay_ps"])
    budget = params["budget_ps"]
    slacks = {
        "setup": DRAIN * period + delay[:, 0, None] - times[..., 1] - budget["setup"],
        "hold": times[..., 0]
        - (DRAIN - 1) * period
        - delay[:, 1, None]
        - budget["hold"],
    }
    report = {}
    for key, slack in slacks.items():
        if not changed.any():
            report[key] = None
            continue
        i, j = np.unravel_index(np.where(changed, slack, np.inf).argmin(), b.shape)
        report[key] = {
            "margin_ps": round(float(slack[i, j]), 3),
            "bit": int(i),
            "gate": int(outputs[i]),
            "launch": int(j),
            "clock_index": int(j + DRAIN - (key == "hold")),
            "value": int(b[i, j]),
            "warnings": int((changed & (slack < 0)).sum()),
            "d_window_ps": times[i, j].round(3).tolist(),
        }
    report["unseen_transitions"] = int(
        (changed & (np.array(params["seen"])[pin, b] == 0)).sum()
    )
    return report


def loaded_majority(model, bits, data):
    """Rank same-rail majority intervals by total effective load over output gap."""
    d = model.circuit
    fanout = Counter(i for n in d["graph"]["nodes"] for i in n["args"])
    rows = []
    for node in d["graph"]["nodes"]:
        if node["op"] != "smaj":
            continue
        i = node["id"]
        same = bits[i, 1:] == bits[i, :-1]
        if not same.any():
            continue
        spacing = gap(d, data[i : i + 1])[0]
        weight = model.cap_ff[i, bits[i, 1:]] + 10 + 3 * fanout[i]
        scores = np.where(same, weight / np.maximum(spacing, 1e-3), 0)
        j = int(scores.argmax())
        rows.append((scores[j], i, j + 1, spacing[j]))
    if not rows:
        return None
    score, i, j, delta = max(rows)
    return {
        "gate": i,
        "pulse_index": j,
        "score": round(float(score), 6),
        "gap_ps": round(float(delta), 3),
    }


def forecast(model, params, stream, device=None):
    replay = bits, data = model.replay(stream)
    result = {
        "reference_sha256": model.source,
        "launches": len(stream),
        "word_sha256": word_digest(stream),
        "edges_fs_sha256": digest(data),
        "capture": margins(model, params, bits, data),
        "majority": loaded_majority(model, bits, data),
        "min_gap_ps": round(float(gap(model.circuit, data).min()), 3),
    }
    if device:
        verified = check(model, stream, device, replay)
        result["comparison"] = {
            key: verified[key]
            for key in (
                "device",
                "edges",
                "arithmetic_bits",
                "max_abs_difference_ps",
                "same_rounded_fs",
            )
        }
    summary, _ = predictions(model, stream, params["rates"], replay)
    result["reset"] = summary
    return result, data


def burst(model, params, stress):
    contexts = {}
    if stress:
        d = design(True)
    else:
        stream = words(model.circuit["graph"])
        report = load(HERE / "registered624_stream.json")
        if (
            report["reference_sha256"] != model.source
            or word_digest(stream) != report["word_sha256"]
        ):
            raise ValueError("wrong registered replay")
        # The stress burst already contains the three-word hold context.
        setup = report["capture"]["setup"]
        targets = {
            "setup": (setup["gate"], setup["launch"]),
            "reset": (
                report["reset"]["conditional"]["worst"]["gate"],
                report["reset"]["conditional"]["worst"]["pulse_index"],
            ),
            "majority": (report["majority"]["gate"], report["majority"]["pulse_index"]),
        }
        short = []
        for name, (i, j) in targets.items():
            if j < 2:
                raise ValueError("insufficient selected history")
            short.extend(stream[j - 2 : j + 1])
            contexts[name] = {"gate": i, "index": j, "burst": len(short) - 1}
        d = design(custom=short)
    stream = d["source"]["words"]
    plan, data = forecast(model, params, stream)
    plan.update(
        {
            "deck_sha256": sha256(d["deck"].encode()).hexdigest(),
            "words_hex": [f"{w:016x}" for w in stream],
            "drain": DRAIN,
            "contexts": contexts,
        }
    )
    return d, plan, data


def compare_capture(model, params, sequence, data, measured, events, physical):
    """Compare all transitions against the observed pin aperture and local clock."""
    d = model.circuit
    period = d["source"]["period_ps"]
    outputs = np.array(d["graph"]["outputs"])
    bits = model.replay(sequence)[0][outputs]
    changes = bits != previous(bits, 0)
    expected = np.array(params["clock_delay_ps"])
    criteria = physical["output"]["budget_ps"]
    actual = {"hold": [], "setup": []}
    forecast = {"hold": [], "setup": []}
    locations = []
    for i, j in zip(*np.nonzero(changes), strict=True):
        first, last = bounds(events, i, j)
        clock = events["half"][f"pin_xout{i}_clk"]["rise_ps"]
        actual["hold"].append(first - clock[j + DRAIN - 1] - criteria["hold"])
        actual["setup"].append(clock[j + DRAIN] - last - criteria["setup"])
        edge = data[outputs[i], j, 0] + model.receiver[i, bits[i, j]]
        forecast["setup"].append(
            DRAIN * period + expected[i, 0] - edge[1] - params["budget_ps"]["setup"]
        )
        forecast["hold"].append(
            edge[0]
            - (DRAIN - 1) * period
            - expected[i, 1]
            - params["budget_ps"]["hold"]
        )
        locations.append([int(i), int(j)])
    result = {"outputs": errors((data - measured)[outputs])}
    for name, observed in actual.items():
        y = np.round(observed, 3)
        estimate = np.array(forecast[name])
        idx = int(np.argmin(y))
        result[name] = {
            "worst_bit_launch": locations[idx],
            "margin_ps": float(y[idx]),
            "estimate_at_worst_ps": round(float(estimate[idx]), 3),
            "error_ps": stats(estimate - y),
            "decisions": confusion(estimate < 0, y < 0),
        }
    return result


def score(model, params, d, plan, data, folder):
    report = load(folder / "results.json")
    if (
        report["deck_sha256"] != plan["deck_sha256"]
        or report["source"] != d["source"]
        or report["annotation"]["spef_sha256"] != params["spef_sha256"]
        or any(
            sha256((folder / k).read_bytes()).hexdigest() != v
            for k, v in report["includes_sha256"].items()
        )
    ):
        raise ValueError("wrong registered validation deck or includes")
    _, measured, _, src = stamps(rd.readout(d), folder, False)
    sequence = d["source"]["words"]
    replay = bits, _ = model.replay(sequence)
    lows = waveform_stats(d, folder, range(len(bits)))
    actual = worst(lows, bits)
    estimates, volts = predictions(model, sequence, params["rates"], replay)
    if (
        plan["reset"] != estimates
        or actual["volts"] != report["quality"]["gates"]["max_reset"]["volts"]
    ):
        raise ValueError("changed reset witness")
    result = {
        "samples_sha256": src["samples_sha256"],
        "deck_sha256": src["deck_sha256"],
        "spef_sha256": params["spef_sha256"],
        "passed": report["passed"],
        "source": report["source"],
        "errors": report["errors"],
        "worst_reset": actual,
        "coverage": report["coverage"],
        "quality": report["quality"],
        "energy_pj": report["energy_pj"],
        "tail": report["tail"],
        "input": report.get("launch"),
        "tx": report.get("tx"),
        "reset": {},
        "contexts": {},
    }
    for label, v in volts.items():
        i, j = actual["gate"], actual["pulse_index"] - 1
        result["reset"][label] = {
            "estimate_at_worst_v": round(float(v[i, j]), 5),
            "error_mv": stats(1000 * (v - lows)),
            "decisions": confusion(v >= 0.18, lows >= 0.18),
        }
    for key, context in plan["contexts"].items():
        i, j = context["gate"], context["burst"]
        result["contexts"][key] = {
            "gate": i,
            "launch": j,
            "measured_v": round(float(lows[i, j - 1]), 5),
            "predicted_v": round(float(volts["conditional"][i, j - 1]), 5),
            "edges_ps": measured[i, j].round(3).tolist(),
            "predicted_edges_ps": data[i, j].round(3).tolist(),
        }
    rd_design = rd.readout(d)
    t, values = rd.trace.read_raw(folder / "trace.raw", d["source"]["stop_ps"])
    reads = {}
    for offset in (-20, 0, 20):
        trial = rd_design | {"read_delay_ps": rd_design["read_delay_ps"] + offset}
        summary = rd.failed_output(trial, t, values)
        reads[str(summary["read_ps"])] = summary["bad_bits"]
    result["registered_read_errors"] = reads
    if "output" in report:
        pins = folder / "pins.json"
        if sha256(pins.read_bytes()).hexdigest() != report["events_sha256"]:
            raise ValueError("wrong registered pin records")
        events = load(pins)
        confirmation = rd.bank(rd_design, events)
        if confirmation != report["output"]:
            raise ValueError("changed DFF criteria")
        result["events_sha256"] = report["events_sha256"]
        result["output"] = {k: v for k, v in confirmation.items() if k != "bits"}
        baseline = replace(model, adjustment=np.zeros_like(model.adjustment))
        for key, edges in (
            ("without_adjustment", baseline.replay(sequence)[1]),
            ("calibrated", data),
        ):
            result[key] = compare_capture(
                model, params, sequence, edges, measured, events, report
            )
    return result


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument(
        "kind", choices=("calibrate", "long", "stress", "extremes", "replay")
    )
    p.add_argument("--work", type=Path)
    p.add_argument("--words", nargs="+", type=lambda s: int(s, 16))
    p.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    p.add_argument("--save", action="store_true")
    p.add_argument("--score", action="store_true")
    p.add_argument("--simulate", action="store_true")
    args = p.parse_args()
    torch.set_num_threads(1)
    if (args.simulate or args.score) and args.kind not in ("stress", "extremes"):
        p.error("only burst tests have measured results")
    if bool(args.words) != (args.kind == "replay"):
        p.error("use --words with replay")
    if args.kind == "calibrate":
        if not args.work:
            p.error("supply the six-launch reference directory with --work")
        fit = calibrate(args.work)
        if args.save:
            ARCHIVE.write_bytes(gzip.compress(fit, mtime=0))
        elif gzip.decompress(ARCHIVE.read_bytes()) != fit:
            raise ValueError("changed registered fit")
        print(ARCHIVE, ARCHIVE.stat().st_size)
    else:
        model, params = calibrated()
        if args.kind == "replay":
            seq = args.words + [args.words[-1]] * DRAIN
            report, _ = forecast(model, params, seq)
            print(json.dumps(report, indent=2, allow_nan=False))
        elif args.kind == "long":
            stream = words(model.circuit["graph"])
            report, _ = forecast(model, params, stream, args.device)
            if args.device == "cuda":
                record(HERE / "registered624_stream.json", report, args.save)
            else:
                print(report)
        else:
            d, plan, data = burst(model, params, args.kind == "stress")
            prefix = "registered624_" + args.kind
            record(
                HERE / f"{prefix}_plan.json",
                plan,
                args.save and not (args.simulate or args.score),
            )
            if args.simulate or args.score:
                folder = args.work or WORK / prefix
                if args.simulate:
                    rd.simulate(d, folder)
                    rd.collect(d, folder)
                result = score(model, params, d, plan, data, folder)
                record(HERE / f"{prefix}_observed.json", result, args.save)
                if args.kind == "extremes":
                    archive = HERE / "registered624_extremes_pins.json.gz"
                    payload = encode(
                        {
                            "physical": load(folder / "results.json"),
                            "pins_json": (folder / "pins.json").read_text(),
                        }
                    )
                    if args.save and not archive.exists():
                        archive.write_bytes(gzip.compress(payload, mtime=0))
                    if payload != gzip.decompress(archive.read_bytes()):
                        raise ValueError("changed archived registered evidence")
