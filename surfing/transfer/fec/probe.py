"""Rank alternate k2 and k3 tests after a rejected TT720 launch and capture trial."""

from argparse import ArgumentParser
from pathlib import Path

import torch

from ..backannotate.fit import fit
from ..backannotate.replay import predict
from ..backannotate.route import annotate
from ..compiled.samples import emit
from ..predict import load
from . import save
from .coupled import bench, transient
from .stream import replay


def probe(fixture, run, route):
    graph_path = fixture / "graph.json"
    graph = load(graph_path)
    train = emit.vectors(fixture / "train.hex")
    row = transient(graph, train, run, None)
    measured = row["meta"]
    if (
        measured["verdict"] != "fail"
        or measured["source"]["period_ps"] != 720
        or measured["high_ps"] != 360
        or measured["data_offset_ps"] != -144
    ):
        raise ValueError("expected the failed TT720 training trial")
    # The observed D transition misses edge two. Fit the pulse shapes using
    # edge three as the candidate event latency, preserving the failure.
    model = fit({**row, "meta": {**measured, "cycles": 3}}, pooled=True)
    d = bench.design(
        graph, train, "tt", period=720, capture=3, phase_ps=-144, route=route, weak=True
    )
    wire = annotate(graph_path, model, route, {**emit.metadata(d), "cycles": 3})
    stream = [(x, y, True) for x, y in train] + [(*train[-1], False)] * 3
    report = {
        "training": {
            k: measured[k]
            for k in ("deck_sha256", "samples_sha256", "errors", "cycles", "verdict")
        },
        "graph_sha256": model["settings"]["graph_sha256"],
        "spef_sha256": d["annotation"]["spef_sha256"],
        "d_range_ps": [
            round(min(r[3] for r in row["rx"]), 3),
            round(max(r[4] for r in row["rx"]), 3),
        ],
        "pulse_template_high_ps": 360,
        "input_phase_ps": -255,
        "wires": {},
    }
    for name, base in (("estimated", model), ("extracted", wire)):
        results = []
        for period in (660, 670, 685, 700, 720, 735, 750, 900, 950, 1000, 1050):
            cal = {
                **base,
                "settings": {**base["settings"], "period_ps": period},
                "min_tx_ps": [
                    [pre, post + period - 720] for pre, post in base["min_tx_ps"]
                ],
            }
            trial, _ = replay(graph, cal, stream)
            data, _ = predict(graph, cal, stream, phase=-255)
            result = {
                "period_ps": period,
                "min_tx_ps": round(
                    min(
                        v
                        for entry in data["tx_by_new_bit"].values()
                        for v in entry["slack_ps"]
                    ),
                    3,
                ),
            }
            phase = -(period // 5)
            extra_high = max(0, period // 2 - 360)
            delta = phase + 144
            result["automatic_start"] = {
                "phase_ps": phase,
                "high_ps": period // 2,
                "tx_lead_ps": round(
                    min(pair[0] for pair in base["min_tx_ps"])
                    - delta
                    - base["launch"]["budget_ps"]["tx_pre"],
                    3,
                ),
                "tx_trail_ps": round(
                    min(pair[1] for pair in base["min_tx_ps"])
                    + delta
                    + period
                    - 720
                    - extra_high
                    - base["launch"]["budget_ps"]["tx_post"],
                    3,
                ),
            }
            for stress, values in trial["stress"].items():
                result[stress] = {
                    "k" + key: [v["setup_ps"], v["hold_ps"]]
                    for key, v in values["capture"].items()
                    if key in ("2", "3")
                }
                result[stress]["min_internal_ps"] = round(
                    min(v[0] for v in values["minimum_ps_pair_launch"].values()), 3
                )
                which, witness = min(
                    values["minimum_ps_pair_launch"].items(), key=lambda x: x[1][0]
                )
                result[stress]["limiting"] = [which, *witness[1:]]
                result[stress]["reset_ps"] = round(
                    values["minimum_ps_pair_launch"]["reset"][0], 3
                )
                result[stress]["reset_if_high_extends_fall_ps"] = round(
                    values["minimum_ps_pair_launch"]["reset"][0]
                    - extra_high * (1 + float(stress)),
                    3,
                )
            results.append(result)
        report["wires"][name] = results
    return report


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("fixture", type=Path)
    p.add_argument("training", type=Path)
    p.add_argument("route", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(1)
    save(args.out, probe(args.fixture, args.training, args.route))
