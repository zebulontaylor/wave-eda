"""Test the effect of connected load and early-pin corrections on static variation."""

import argparse
import json
import sys

from . import study


def analyze(corner):
    graph = study.arithmetic().build("tile")
    cells = json.loads((study.PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    chain = study.profiles()
    io = json.loads(study.BOUNDARY.read_bytes())["envelope"][corner]
    inputs = dict(graph=graph, cells=cells, io=io, short=chain["short"][corner],
                  faster=chain["faster"][corner])
    hashes = {k: study.digest(v) for k, v in inputs.items()}
    sample = study.words(study.SHORT)
    variants = {}
    for variant in ("grouped", "grouped_faster"):
        print(f"{corner} fitted {variant}", file=sys.stderr, flush=True)
        key, grouped = study.VARIANTS[variant]
        model = study.Network(graph, cells, inputs[key], io, by_output=grouped)
        runs = {}
        for p in (2, 5):
            for name, mode, percent in study.tests(p):
                if name not in runs:
                    runs[name] = study.summarize(model.run(sample, mode, percent))
        independent = []
        for i in range(study.DIES):
            error = model.run(sample, "independent", study.SIGMA_PCT, i)["first_error"]
            independent.append(error["launch"] if error else None)
        variants[variant] = dict(period_ps=model.period, runs=runs, independent=independent)
    return study.clean(dict(sha256=hashes, variants=variants))


def report(corners):
    return dict(seed=study.SEED, sigma_pct=study.SIGMA_PCT, dies=study.DIES,
                short=study.stimulus(study.SHORT), corners=corners)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    args = parser.parse_args()
    rows = {c: analyze(c) for c in args.corner or study.CORNERS}
    print(json.dumps(report(rows), indent=2, allow_nan=False))
