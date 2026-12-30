"""Predict a registered FEC burst from its estimated-load calibration and extracted wires."""

from argparse import ArgumentParser
from pathlib import Path

import torch

from ..backannotate.replay import predict, score
from ..backannotate.route import annotate, retime
from ..compiled.samples import emit
from ..predict import load
from . import save
from .coupled import bench, transient


def projection(root, fit, route, setting, *, holdout):
    g = load(root / "graph.json")
    rows = emit.vectors(root / ("holdout.hex" if holdout else "train.hex"))
    if holdout and {w for w, _ in emit.vectors(root / "train.hex")} & {
        w for w, _ in rows
    }:
        raise ValueError("holdout uses training words")
    d = bench.design(
        g,
        rows,
        "tt",
        period=setting["period_ps"],
        capture=setting["cycles"],
        read_ps=setting["read_delay_ps"],
        phase_ps=setting["phase_ps"],
        route=route,
        weak=True,
    )
    meta = {**emit.metadata(d), "cycles": d["cycles"]}
    base = retime(fit, meta)
    routed = annotate(root / "graph.json", base, route, meta)
    stream = [
        (x, y, i < len(rows))
        for i, (x, y) in enumerate(
            zip(d["source"]["words"], d["expected"], strict=True)
        )
    ]
    return (
        {
            "deck_sha256": meta["deck_sha256"],
            "spef_sha256": meta["annotation"]["spef_sha256"],
            "projected": predict(g, routed, stream)[0],
            "without_wire_shift": predict(g, base, stream)[0],
        },
        routed,
        rows,
    )


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("forecast", "score"))
    p.add_argument("fixture", type=Path)
    p.add_argument("fit", type=Path)
    p.add_argument("route", type=Path)
    p.add_argument("runs", type=Path)
    p.add_argument("--holdout", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(1)
    case = "holdout" if args.holdout else "trial-0"
    setting = (
        load(args.runs / "frozen.json")["schedule"]
        if args.holdout
        else {"period_ps": 720, "phase_ps": -144, "cycles": 2, "read_delay_ps": 900}
    )
    proposal, cal, rows = projection(
        args.fixture, load(args.fit), args.route, setting, holdout=args.holdout
    )
    prediction = args.out / f"{case}_forecast.json"
    if args.action == "forecast":
        save(prediction, proposal)
    else:
        if proposal != load(prediction):
            raise ValueError("different route, schedule or forecast")
        row = transient(
            load(args.fixture / "graph.json"), rows, args.runs / case, args.route
        )
        save(args.out / f"{case}_observed.json", score(row, cal, proposal["projected"]))
