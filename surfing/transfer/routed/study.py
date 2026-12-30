"""Score routed driver predictions against full SPICE and retain failed electrical checks."""

import json
from argparse import ArgumentParser

import numpy as np
import torch

from ..metrics import COLUMNS, confusion, errors
from ..predict import guarded, load
from .forecast import HERE, anchored, forecast, full_folder, observed_q
from .model import fit, levels
from .probe import CASES, WORK
from .signals import stamps

ARCHIVE = HERE / "results.json"
CALIBRATION = "dot720_coupled"


def compare(prediction, observed):
    a, b = observed
    reads = np.arange(np.floor(a / 5) * 5 - 100, np.ceil(b / 5) * 5 + 101, 5)
    return confusion(
        *[
            np.array([not guarded(window, r) for r in reads])
            for window in (prediction, observed)
        ]
    )


def score(case, calibration, no_loads):
    d, row, predictions = forecast(case, calibration)
    fixed = HERE / (case + "_forecast.json")
    if fixed.exists():
        ref = load(fixed)
        ref["probe"]["analysis_seconds"] = row["probe"]["analysis_seconds"]
        ref["probe"].setdefault("weak_leaves", row["probe"]["weak_leaves"])
        if ref != row:
            raise ValueError("routed prediction changed for " + case)
    probe = stamps(d, WORK / case, True)
    data, clock, row["without_loads"] = no_loads.predict(d, probe, corrected=True)
    predictions.append((data, clock))
    anchor = HERE / (case + "_anchor.json")
    if anchor.exists():
        ref = load(anchor)
        row["anchored"] = anchored(case, ref["reference"], calibration, d, row)
        if row["anchored"] != ref:
            raise ValueError("anchored Q forecast changed")
    folder = full_folder(case)
    evidence = load(folder / "results.json")
    row["electrical"] = {
        k: evidence[k]
        for k in ("verdict", "errors", "common_q_bands_ps", "samples_sha256")
    }
    row["electrical"]["worst_reset"] = evidence["quality"]["gates"]["max_reset"]
    fast, actual, rx, source = stamps(d, folder, False)
    row["full"] = source
    row["probe"].pop("analysis_seconds")
    row["full"].pop("analysis_seconds")
    window = observed_q(d, rx)
    row["observed_q_ps"] = window
    g = d["graph"]
    for label, (data, clock) in zip(
        ("prior", "routed", "without_loads"), predictions, strict=True
    ):
        result = row[label]
        delta = data - actual
        result.update(
            leaf_ps=errors(clock - fast)[:2],
            gates=errors(delta[len(g["inputs"]) :]),
            outputs=errors(delta[g["outputs"]]),
            stages=[errors(delta[ids]) for ids in levels(g)],
            reads=compare(result["q_ps"], window),
        )
    return row


def study(cases):
    torch.set_num_threads(1)
    calibration = fit()
    no_loads = fit(use_loads=False)
    rows = {}
    for case in cases:
        r = rows[case] = score(case, calibration, no_loads)
        print(
            case,
            r["electrical"]["verdict"],
            r["electrical"]["errors"],
            r["observed_q_ps"],
            [
                (k, r[k]["outputs"][0][1:], r[k]["q_ps"])
                for k in ("prior", "without_loads", "routed")
            ],
            flush=True,
        )
    return {
        "calibration": CALIBRATION,
        "columns_ps": COLUMNS,
        "statistics": ["count", "MAE", "maximum_absolute"],
        "cases": rows,
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--save", action="store_true")
    p.add_argument("--cases", nargs="+", choices=CASES)
    args = p.parse_args()
    if args.save and args.cases:
        p.error("save the full comparison including every case")
    names = args.cases or list(CASES)
    report = study(names)
    if args.save:
        ARCHIVE.write_text(
            json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n"
        )
    elif not args.cases and load(ARCHIVE) != report:
        raise SystemExit("routed scores changed")
