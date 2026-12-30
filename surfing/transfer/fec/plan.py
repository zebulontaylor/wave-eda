"""Choose a fixed capture test on a reserved prefix. No holdout timing is used."""

import argparse
import math
from pathlib import Path

import numpy as np
import torch

from ..backannotate.fit import physical_words, restore
from ..backannotate.generic import transfer
from ..backannotate.replay import endpoints
from ..compiled.samples import graph_hash
from ..predict import digest, load
from . import BENCH, REFERENCE, fingerprint, fixture, save

# isort: split
from surfing.registered_pvt.limits import capture


def capture_window(calibration, period, k, first, last, stress):
    """Absolute delays refer to one external root edge. The next wave starts T ps later."""
    s = calibration["settings"]
    b = calibration["budget_ps"]
    budget = capture(
        s["corner"], [b["data_slew"]] * 2, [b["clock_slew"]] * 2, period, k
    )
    lo, _, hi = calibration["observed"]["capture_clock_ps"]
    early, late = 1 - stress, 1 + stress
    start = last * late + budget["setup"] - lo * early
    stop = period + first * early - budget["hold"] - hi * late
    return {
        "root_window_ps": [round(start, 3), round(stop, 3)],
        "setup_ps": round(k * period - start, 3),
        "hold_ps": round(stop - k * period, 3),
        "high_ps": round(s["high_ps"] * early - budget["high"], 3),
        "low_ps": round((period - s["high_ps"]) * early - budget["low"], 3),
    }


def internal(model, data, stress):
    """Screen overlap on each XOR input and separation between different launches."""
    early, late = 1 - stress, 1 + stress
    rise, fall = data[..., 0], data[..., 1]
    gap = model.period + early * rise[:, 1:] - late * fall[:, :-1]
    reset = gap - model.tau[:, None] * math.log(5)
    join = clear = np.inf
    for _, _, pins, _, _ in model.groups:
        start, end = rise[pins], fall[pins]
        join = min(join, (early * end.min(1) - late * start.max(1)).min())
        clear = min(
            clear,
            (
                model.period + early * start.min(1)[:, 1:] - late * end.max(1)[:, :-1]
            ).min(),
        )
    return {
        "width_ps": round(float((early * fall - late * rise).min()), 3),
        "gap_ps": round(float(gap.min()), 3),
        "overlap_ps": round(float(join), 3),
        "input_gap_ps": round(float(clear), 3),
        "reset_margin_ps": round(float(reset.min()), 3),
    }


def screen(graph, train, reference, period):
    cal = transfer(graph, reference, period)
    model = restore(graph, cal)
    words = [word for word, _, _ in train]
    bits, edges, _, _ = model.replay(physical_words(graph, words), "cpu")
    if not np.isfinite(edges).all():
        raise ValueError("nonfinite driver edges")
    actual = bits[model.outputs] ^ model.invert[:, None]
    for j, (_, expected, _) in enumerate(train):
        if sum(int(b) << i for i, b in enumerate(actual[:, j])) != expected:
            raise ValueError(f"wrong kernel arithmetic on launch {j}")
    changes = endpoints(bits, edges, model)
    first, last = min(x[3] for x in changes), max(x[4] for x in changes)
    trials = {}
    for stress in (0, 0.05):
        checks = internal(model, edges, stress)
        windows = {}
        for k in (1, 2, 3):
            timing = capture_window(cal, period, k, first, last, stress)
            scores = [v for v in timing.values() if type(v) is not list]
            windows[str(k)] = {**timing, "minimum_ps": min(*checks.values(), *scores)}
        trials[str(stress)] = {"internal": checks, "capture": windows}
    return {
        "period_ps": period,
        "edges_fs_sha256": digest(edges),
        "d_changes": len(changes),
        "d_range_ps": [round(first, 3), round(last, 3)],
        "stress": trials,
    }


def plan(graph, train, reference):
    # Hold the 380 ps high phase and -255 ps external change of the training deck.
    # Every low phase includes the full 80 ps input ramp.
    periods = [720, 750, 800, 850, 900, 950, 1000, 1050, 1100, 1506]
    results = [screen(graph, train, reference, p) for p in periods]
    best = max(results, key=lambda r: r["stress"]["0.05"]["capture"]["2"]["minimum_ps"])
    return {
        "graph_sha256": graph_hash(graph),
        "reference_sha256": fingerprint(reference),
        "prefix_sha256": fingerprint(train),
        "prefix_length": len(train),
        "boundary_source": "registered TT760 Folded, estimated wiring",
        "target_profile": "weak",
        "modeled_profile": "folded",
        "tx_aperture": "unqualified on this graph",
        "high_ps": reference["settings"]["high_ps"],
        "phase_ps": reference["settings"]["data_offset_ps"],
        "k2_test_ps": best["period_ps"]
        if best["stress"]["0.05"]["capture"]["2"]["minimum_ps"] > 0
        else None,
        "trials": results,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("graph", type=Path)
    p.add_argument("--bench", type=Path, default=BENCH)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(1)
    g = load(args.graph)
    save(args.out, plan(g, fixture(g, args.bench)[:192], load(REFERENCE)))
