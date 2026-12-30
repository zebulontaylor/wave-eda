"""Test common clock settings and pulse-net capacitance ceilings in the fitted model."""

import argparse
from copy import deepcopy
from math import ceil, floor
from pathlib import Path

import numpy as np
import torch

from ..predict import load
from ..routed.portable import encode
from .replay import predict
from .route import annotate


def screen(g, copper, meta, period, limit=None):
    """Hold all assist widths fixed. Only pulse wire loads and spacing change."""
    model = deepcopy(copper)
    s = model["settings"]
    nominal = s["period_ps"]
    s["period_ps"] = period
    # Fixed receiver budget applies on the same rounded Liberty guard grid.
    if ceil(period / 1000) != ceil(nominal / 1000):
        raise ValueError("different guard grid")
    stream = [
        (w, y, j < meta["useful"])
        for j, (w, y) in enumerate(
            zip(meta["source"]["words"], meta["expected"], strict=True)
        )
    ]
    increment = model["wire"]["cap_ff"]
    expected = np.ones_like(increment)
    expected[g["outputs"]] = 3
    exceeded = (
        (expected + increment) > limit
        if limit is not None
        else np.zeros_like(expected, dtype=bool)
    )
    if limit is not None:
        model["wire"]["cap_ff"] = np.minimum(increment, limit - expected)
    for window in model["min_tx_ps"]:
        if window is not None:
            window[1] += period - nominal
    before, _ = predict(g, model, stream)
    aperture = [r["slack_ps"] for r in before["tx_by_new_bit"].values()]
    margins = model["launch"]["slack_ps"]
    start = min(margins["ext_pre"], *(x[0] for x in aperture))
    stop = min(margins["ext_post"] + period - nominal, *(x[1] for x in aperture))
    offset = s["data_offset_ps"]
    phase = 5 * round((offset + (start - stop) / 2) / 5)
    phase = min(-40, max(phase, 5 * ceil((s["high_ps"] - period + 40) / 5)))
    margin = min(start - (phase - offset), stop + (phase - offset))
    report = before["d_capture"]
    return {
        "period_ps": period,
        "high_ps": s["high_ps"],
        "max_wire_ff": limit,
        "changed_rails": int(exceeded.sum()),
        "phase_ps": phase,
        "launch_ps": round(margin, 3),
        "setup_ps": report["setup_ps"],
        "hold_ps": report["hold_ps"],
        "nonpositive_width": before["warnings"]["width"],
        "min_width_ps": before["min_width_ps"],
        "min_gap_ps": before["min_gap_ps"],
        "min_join_ps": before["input_overlap"]["ps"],
        "weak_resets": before["warnings"]["joint_reset"],
        "max_reset_fraction": before["worst_reset"]["fraction_of_supply"],
        "next_setup_period_ps": ceil(period - report["setup_ps"] / s["cycles"]),
        "last_hold_period_ps": floor(period + report["hold_ps"] / (s["cycles"] - 1)),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("graph", "calibration", "route", "target", "out"):
        p.add_argument(name, type=Path)
    p.add_argument("--periods", nargs="+", type=int, required=True)
    p.add_argument("--ceilings", nargs="+", type=float)
    a = p.parse_args()
    torch.set_num_threads(1)
    meta = load(a.target / "meta.json")
    g = load(a.graph)
    copper = annotate(a.graph, load(a.calibration), a.route, meta)
    rows = [
        screen(g, copper, meta, period, limit)
        for period in a.periods
        for limit in [None, *(a.ceilings or [])]
    ]
    a.out.write_bytes(
        encode({"spef_sha256": meta["annotation"]["spef_sha256"], "cases": rows})
        + b"\n"
    )


if __name__ == "__main__":
    main()
