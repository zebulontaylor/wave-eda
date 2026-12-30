"""Replay a separate burst covering every ordered pair of adjacent cell inputs."""

import argparse
from functools import cache
import importlib
import json
from pathlib import Path
import sys

from .. import model
from ..operating import PHYSICAL, schedule
from . import replay
from .__main__ import Experiment, save
from .archive import CORNERS, summarize
from .fanout import optimized
from .widths import TABLE, TX, alternatives


@cache
def transition():
    sys.path.insert(0, str(model.ARRAY.parent))
    try:
        return importlib.import_module("transition")
    finally:
        sys.path.pop(0)


def configurations(corner, name, tx, widths):
    graph = model.arithmetic().build(name)
    raw = json.loads((PHYSICAL / "cells" / f"{corner}.json").read_bytes())
    fitted = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    yield "isolated", Experiment(graph, raw)
    yield "connected", Experiment(graph, fitted)
    yield "tapered", Experiment(graph, fitted, PHYSICAL / "pulses/sizing.json", profile="tapered")
    alt = optimized(name)
    yield "fanout", Experiment(alt, fitted, PHYSICAL / "pulses/fanout.json", profile="tapered", tx=tx)
    yield from alternatives(name, fitted, widths, tx)
    yield "cadence", Experiment(alt, fitted, PHYSICAL / "pulses/cadence.json",
                                profile="fanout/1.15", tx=tx)


def supplemental(case, label):
    """Check one additional timed stream and retain its operand-pair inventory."""
    stream = transition().burst(case.graph["name"])
    coverage = transition().summarize(case.graph, stream)
    if coverage["incomplete_cells"]:
        raise ValueError("missing input pairs in the supplemental burst")
    timing, inputs, rx = schedule(case.graph, case.chain, case.io, stream)
    run = replay(case.graph, case.cells, timing, inputs, receiver=rx)
    run.update(case.source, configuration=label, coverage=coverage)
    print(f"{label} overlap {run['margins_ps']['overlap']:.2f} ps", end="  ")
    return summarize(run)


def generate(corners, tx, widths):
    results = []
    for name in ("dot4", "tile"):
        for corner in corners:
            for label, case in configurations(corner, name, tx, widths):
                results.append(supplemental(case, label))
    return dict(cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--tx", type=Path, default=TX)
    parser.add_argument("--widths", type=Path, default=TABLE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate(args.corners, args.tx, args.widths))
