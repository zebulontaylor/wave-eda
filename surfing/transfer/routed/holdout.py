"""Transfer a full reference to a different SPEF, then score a frozen prediction."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from ..metrics import errors
from ..predict import digest, guarded, load
from .forecast import HERE, full_folder, observed_q
from .model import fit, loads
from .probe import DOT, WORK, design, run, simulate, stage, trial
from .reset import cone, select
from .signals import edges, events, payload_sha256, read_raw, stamps, truth

# A reference is a prior full simulation. Freeze before opening the target.
TRIALS = {
    "guide640_coupled": ("cut2_guide", 640, "tile640_coupled"),
    "matched600_coupled": ("dot4_matched", 600, "tight600_coupled"),
    "matched560_coupled": ("dot4_matched", 560, "tight600_coupled"),
}


def waveform_stats(d, folder, ids):
    """Sample every adjacent low interval and retain the polarity of the next edge."""
    src = d["source"]
    t, v = read_raw(folder / "trace.raw", src["stop_ps"])
    times = np.array(t)
    bits = truth(d["graph"], src["words"]).numpy()
    lows = np.zeros((len(bits), len(src["words"]) - 1))
    for i in ids:
        rails = [f"t{i}", f"n{i}"]
        seq = events(rails, {p: edges(t, v[p], d["supply_v"] / 2) for p in rails})
        if [x[2] for x in seq] != bits[i].tolist():
            raise ValueError(f"wrong pulse at {i}")
        both = np.maximum(v[rails[0]], v[rails[1]])
        for j, (a, width, _) in enumerate(seq[:-1]):
            left = times.searchsorted(a + width, side="right")
            right = times.searchsorted(seq[j + 1][0])
            lows[i, j] = both[left:right].min(initial=d["supply_v"] / 2)
    return lows


def leaf_peaks(d, folder):
    """Conserve the full reference peak and add only the change due to target loading."""
    t, v = read_raw(folder / "trace.raw", d["source"]["stop_ps"])
    return np.array(
        [
            edges(t, v[p], d["supply_v"] / 2)["peak_v"]
            for bank in d["pins"]["leaves"]
            for p in bank
        ]
    )


def worst(lows, bits):
    i, j = (int(n) for n in np.unravel_index(lows.argmax(), lows.shape))
    return {
        "volts": round(float(lows[i, j]), 5),
        "gate": i,
        "pin": f"{'nt'[bits[i, j + 1]]}{i}",
        "pulse_index": j + 1,
    }


def gap(d, data):
    return d["source"]["period_ps"] + data[:, 1:, 0] - data[:, :-1, 1]


def projected_lows(d, ref, bits, actual, arrival, lows):
    """Approximate decay during a shorter or longer gap on the old active rail."""
    ratio = gap(d, arrival) / gap(ref, actual)
    # A nominal 10 fF internal and pin term tempers very short wires.
    ratio *= (10 + loads(ref, bits)[:, :-1]) / (10 + loads(d, bits)[:, :-1])
    half = d["supply_v"] / 2
    return np.where(
        lows > 0, half * np.maximum(lows / half, 1e-5) ** np.maximum(ratio, 0), 0
    )


def cut(case, d, bits, targets, simulate_cut):
    route, period, _ = TRIALS[case]
    base = trial(route, period, coupled=False)
    sub = cone(
        base, load(DOT.parent / route / "graph.json"), targets, d["source"]["stop_ps"]
    )
    folder = WORK / (case + "_critical")
    if simulate_cut and not folder.exists():
        stage(sub, folder)
        simulate(folder)
    if sub["deck"] != (folder / "run.sp").read_text() or any(
        (folder / key).read_text() != value for key, value in sub["cell_files"].items()
    ):
        raise ValueError("critical cut changed")
    lows = waveform_stats(d, folder, targets)
    return {
        "targets": targets,
        "active_cells": sub["active_cells"],
        "load_cells": sub["load_cells"],
        "samples_sha256": payload_sha256(folder / "trace.raw"),
        "worst": worst(lows, bits),
        "troughs_v": {str(i): lows[i].round(5).tolist() for i in targets},
    }


def estimate(case, calibration, simulate_cut):
    route, period, reference = TRIALS[case]
    d = trial(route, period)
    ref = design(reference)
    src = d["source"]
    if (
        d["graph"] != ref["graph"]
        or src["words"] != ref["source"]["words"]
        or d["annotation"]["spef_sha256"] == ref["annotation"]["spef_sha256"]
    ):
        raise ValueError("expected a new route with identical logic and words")
    g = d["graph"]
    bits = truth(g, src["words"]).numpy()
    ids = [n["id"] for n in g["nodes"]]
    full = full_folder(reference)
    _, actual, rx, origin = stamps(ref, full, False)
    if simulate_cut and not (WORK / case).exists():
        run(case, target=d)
    reference_probe = stamps(ref, WORK / reference, True)
    probe = stamps(d, WORK / case, True)
    old, _, _ = calibration.predict(ref, reference_probe, corrected=True)
    new, _, summary = calibration.predict(d, probe, corrected=True)
    delta = new - old
    arrival = actual + delta
    q = observed_q(
        d, [(i, j, a + delta[i, j, 0], b + delta[i, j, 0]) for i, j, a, b in rx]
    )
    read = round(sum(q) / 10) * 5
    lows = waveform_stats(ref, full, ids)
    extrapolated = projected_lows(d, ref, bits, actual, arrival, lows)
    predicted = worst(extrapolated, bits)
    prior = worst(lows, bits)
    targets = sorted({select(d)[0], prior["gate"], predicted["gate"]})
    critical = cut(case, d, bits, targets, simulate_cut)
    peak = (
        leaf_peaks(ref, full)
        + leaf_peaks(d, WORK / case)
        - leaf_peaks(ref, WORK / reference)
    )
    limit = round(d["supply_v"] * 0.1, 5)
    minimum = float(gap(d, arrival).min())
    rejects = {
        "reset_cut": critical["worst"]["volts"] >= limit,
        "reset_projection": predicted["volts"] >= limit,
        "timing_peak": bool(peak.min() < 0.9 * d["supply_v"]),
        "pulse_order": minimum <= 0 or bool(np.any(arrival[..., 1] <= arrival[..., 0])),
        "storage": not guarded(q, read),
    }
    plan = {
        "case": case,
        "route": route,
        "reference": reference,
        "reference_sha256": origin["samples_sha256"],
        "period_ps": period,
        "spef_sha256": d["annotation"]["spef_sha256"],
        "deck_sha256": sha256(d["deck"].encode()).hexdigest(),
        "probe_sha256": probe[-1]["samples_sha256"],
        "unanchored": summary,
        "copy_reference_q_ps": observed_q(d, rx),
        "edges_fs_sha256": digest(arrival),
        "q_ps": q,
        "read_ps": read,
        "min_gap_ps": round(minimum, 3),
        "min_leaf_v": round(float(peak.min()), 5),
        "previous_reset": prior,
        "predicted_reset": predicted,
        "cut": critical,
        "warnings": [k for k, v in rejects.items() if v],
        "prediction": "fail" if any(rejects.values()) else "pass",
    }
    return plan, d, (actual, new, arrival)


def score(case, plan, d, predictions, root):
    folder = full_folder(case) if root is None else root / case
    observed = load(folder / "results.json")
    _, data, rx, source = stamps(d, folder, False)
    if plan["deck_sha256"] != source["deck_sha256"]:
        raise ValueError("target differs from frozen deck")
    g = d["graph"]
    audit = {}
    sampled = observed["common_q_bands_ps"]
    reference = plan["copy_reference_q_ps"]
    gate_ids = plan["cut"]["targets"]
    failure = observed["quality"]["gates"]["max_reset"]
    i, j = int(failure["pin"][1:]), failure["pulse_index"] - 1
    troughs = waveform_stats(d, folder, [*gate_ids, i])
    if j < 0 or round(float(troughs[i, j]), 5) != failure["volts"]:
        raise ValueError("worst driver reset index mismatch")
    ref = design(plan["reference"])
    prior_lows = waveform_stats(ref, full_folder(plan["reference"]), [i])
    bits = truth(g, d["source"]["words"]).numpy()
    projection = projected_lows(
        d, ref, bits, predictions[0], predictions[2], prior_lows
    )
    at_worst = {}
    for key, circuit, edges_ps, volts in (
        ("reference", ref, predictions[0], prior_lows),
        ("forecast", d, predictions[2], projection),
        ("target", d, data, troughs),
    ):
        at_worst[key] = {
            "gap_ps": round(float(gap(circuit, edges_ps)[i, j]), 3),
            "trough_v": round(float(volts[i, j]), 5),
        }
    windows = (reference, plan["unanchored"]["q_ps"], plan["q_ps"])
    actual_q = observed_q(d, rx)
    for key, x, window in zip(
        ("copy_reference", "unanchored", "transfer"), predictions, windows, strict=True
    ):
        delta = x - data
        audit[key] = {
            "outputs": errors(delta[g["outputs"]]),
            "q_endpoint_error_ps": [
                round(a - b, 3) for a, b in zip(window, actual_q, strict=True)
            ],
            "gates": errors(delta[len(g["inputs"]) :]),
        }
    return {
        "case": case,
        "source_sha256": source["samples_sha256"],
        "electrical": observed["verdict"],
        "errors": observed["errors"],
        "sampled_q_ps": sampled,
        "read_guard": any(guarded(window, plan["read_ps"]) for window in sampled),
        "cut_targets_v": {str(i): troughs[i].round(5).tolist() for i in gate_ids},
        "observed_q_ps": observed_q(d, rx),
        "worst_reset": failure,
        "at_worst_reset": at_worst,
        "min_leaf": observed["quality"]["timing"]["min_peak"],
        "timing_error_ps": audit,
    }


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("cases", nargs="+", choices=TRIALS)
    p.add_argument(
        "--full-root",
        type=Path,
        help="parent directory of target full runs for scoring",
    )
    choices = p.add_mutually_exclusive_group(required=True)
    choices.add_argument("--freeze", action="store_true")
    choices.add_argument("--score", action="store_true")
    choices.add_argument("--check", action="store_true")
    args = p.parse_args()
    if args.freeze and args.full_root is not None:
        p.error("--full-root only applies after a forecast")
    torch.set_num_threads(1)
    calibration = fit()
    for case in args.cases:
        result, d, predictions = estimate(case, calibration, args.freeze)
        output = HERE / (case + "_plan.json")
        if not args.freeze:
            if load(output) != result:
                raise ValueError("forecast changed before scoring")
            result = score(case, result, d, predictions, args.full_root)
            output = HERE / (case + "_observed.json")
        if args.check:
            if result != load(output):
                raise ValueError("score changed")
        else:
            with output.open("x") as f:
                json.dump(result, f, indent=2, allow_nan=False)
                f.write("\n")
        print(result, flush=True)


if __name__ == "__main__":
    main()
