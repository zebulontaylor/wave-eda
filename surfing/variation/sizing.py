"""Compare fixed timing inverter choices on regular and TX4 tiles."""

import argparse
from functools import cache
import importlib
import json
import sys

from surfing.native.fanout import Experiment, optimized
from surfing.model import ARRAY

from . import study

WIDTHS = ("0.95", "0.99", "1.05", "1.15")
GRAPHS = ("regular", "fanout")
TX = study.PHYSICAL / "io/tapered.json"
SIZING = study.PHYSICAL / "pulses/widths.json"


@cache
def pairs():
    sys.path.insert(0, str(ARRAY.parent))
    try:
        return importlib.import_module("transition").burst("tile")
    finally:
        sys.path.pop(0)


def experiment(network, corner):
    cells = json.loads((study.PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    if network == "regular":
        graph = study.arithmetic().build("tile")
        return Experiment(graph, cells, study.CHAIN.with_name("sizing.json"), profile="tapered")
    case = Experiment(optimized("tile"), cells, study.CHAIN.with_name("fanout.json"),
                      profile="tapered", tx=TX)
    if case.source["tx_period_ps"] != case.chain["period_ps"]:
        raise ValueError("TX4 timing needs the same measured launch period as the assist network")
    return case


def compact(result):
    first = result["first_error"]
    margins = result["margins_ps"]
    return dict(good=result["good"], first=first and [first["launch"], first["kind"]],
                overlap_ps=margins["overlap"], width_ps=margins["rx_width"],
                setup_ps=margins["setup"], hold_ps=margins["hold"])


def analyze(network, corner, widths):
    case = experiment(network, corner)
    rows = {}
    sample = study.words(study.SHORT)
    for width in WIDTHS:
        chain = case.chain if width == "0.95" else widths[network][width][corner]
        model = study.Network(case.graph, case.cells, chain, case.io, by_output=True)
        if model.period != case.chain["period_ps"]:
            raise ValueError("unexpected pulse cadence")
        runs = {}
        for p in (2, 5):
            for label, field, stress in study.tests(p):
                if label not in runs:
                    runs[label] = compact(model.run(sample, field, stress))
        transitions = {name: compact(model.run(pairs(), field, stress))
                       for name, field, stress in study.tests(5)}
        independent = []
        for i in range(study.DIES):
            error = model.run(sample, "independent", study.SIGMA_PCT, i)["first_error"]
            independent.append(error and [error["launch"], error["kind"]])
        rows[width] = dict(chain_sha256=study.digest(chain), runs=runs, transitions=transitions,
                           independent=independent)
        n = sum(not r["first"] for r in runs.values())
        print(f"{network} {corner} {width} um: {n}/{len(runs)} signed and nominal, "
              f"{independent.count(None)}/{study.DIES} independent", file=sys.stderr, flush=True)
    return study.clean(dict(period_ps=case.chain["period_ps"], source=case.source, widths=rows))


def report(layouts):
    return dict(seed=study.SEED, sigma_pct=study.SIGMA_PCT, dies=study.DIES,
                short=study.stimulus(study.SHORT),
                transitions=dict(count=len(pairs()), sha256=study.digest(pairs())), layouts=layouts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    parser.add_argument("--network", choices=GRAPHS, action="append")
    args = parser.parse_args()
    widths = json.loads(SIZING.read_bytes())
    layouts = {n: {c: analyze(n, c, widths) for c in args.corner or study.CORNERS}
               for n in args.network or GRAPHS}
    print(json.dumps(report(layouts), indent=2, allow_nan=False))
