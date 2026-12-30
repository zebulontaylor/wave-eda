"""Generate forecasts using the reduced probe with no target arithmetic or receiver data."""

import json
from argparse import ArgumentParser
from pathlib import Path

import torch

from .model import fit
from .probe import CASES, DOT, WORK, design
from .signals import stamps

HERE = Path(__file__).resolve().parent


def forecast(case, calibrated):
    d = design(case)
    probe = stamps(d, WORK / case, True)
    row = {
        "probe": probe[-1],
        "route": d["annotation"]["route"],
        "spef_sha256": d["annotation"]["spef_sha256"],
    }
    predictions = []
    for name, corrected in (("prior", False), ("routed", True)):
        data, clock, summary = calibrated.predict(d, probe, corrected=corrected)
        predictions.append((data, clock))
        row[name] = summary
    return d, row, predictions


def full_folder(case):
    return (
        DOT.parents[1]
        / ("compact_wire" if case.startswith(("split", "heavy")) else "compact_rc")
        / case
    )


def observed_q(d, rx):
    period = d["source"]["period_ps"]
    return [
        round(float(max(b for _, _, _, b in rx)), 3),
        round(float(period + min(a for _, j, a, _ in rx if j)), 3),
    ]


def anchored(case, reference, calibration, d, report):
    """Shift each endpoint by the residual from a different period on this route."""
    if case == reference:
        raise ValueError("anchor must be a different period")
    prior, base, _ = forecast(reference, calibration)
    if (
        d["corner"] != prior["corner"]
        or report["spef_sha256"] != base["spef_sha256"]
        or d["source"]["words"] != prior["source"]["words"]
        or d["annotation"]["ladder"] != prior["annotation"]["ladder"]
        or d["source"]["period_ps"] == prior["source"]["period_ps"]
    ):
        raise ValueError("anchor must use the same corner, route, ladder and words")
    _, _, rx, source = stamps(prior, full_folder(reference), False)
    q = observed_q(prior, rx)
    return {
        "case": case,
        "reference": reference,
        "reference_sha256": source["samples_sha256"],
        "q_ps": [
            round(a + b - c, 3)
            for a, b, c in zip(
                report["routed"]["q_ps"], q, base["routed"]["q_ps"], strict=True
            )
        ],
    }


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("cases", nargs="+", choices=CASES)
    p.add_argument("--freeze", action="store_true")
    p.add_argument("--anchor", choices=CASES)
    args = p.parse_args()
    torch.set_num_threads(1)
    calibration = fit()
    for case in args.cases:
        d, report, _ = forecast(case, calibration)
        if args.anchor:
            report["anchored"] = anchored(case, args.anchor, calibration, d, report)
        if args.freeze:
            suffix = "_anchor.json" if args.anchor else "_forecast.json"
            with (HERE / (case + suffix)).open("x") as f:
                json.dump(
                    report["anchored"] if args.anchor else report,
                    f,
                    indent=2,
                    allow_nan=False,
                )
                f.write("\n")
        print(case, report, flush=True)


if __name__ == "__main__":
    main()
