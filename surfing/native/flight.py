"""Locate adjacent waves in the datapath independently of the sample clock."""

import argparse
import json
from pathlib import Path

from ..model import PHYSICAL
from .__main__ import Experiment, save
from .archive import CORNERS
from .fanout import optimized
from .keeper import configure
from .widths import TX


def measure(inputs, outputs):
    """Compare the final new TX rise with the old output edge envelope."""
    if len(inputs) != len(outputs) or len(inputs) < 2:
        raise ValueError("expected two or more launches and one output row per launch")
    result = dict(boundaries=len(inputs)-1, all_rises_pending=0, some_rises_pending=0,
                  only_falls_pending=0, cleared=0)
    spans = {key: [] for key in ("first_rise", "last_rise", "last_fall")}
    for launch, (new, old) in enumerate(zip(inputs[1:], outputs[:-1], strict=True), 1):
        start = new["rise_ps"]
        if isinstance(start, list):
            start = max(start)
        rises = old["rise_ps"]
        falls = [a+w for a, w in zip(rises, old["width_ps"], strict=True)]
        earliest, latest, last = min(rises), max(rises), max(falls)
        spans["first_rise"].append((earliest-start, launch, rises.index(earliest)))
        spans["last_rise"].append((latest-start, launch, rises.index(latest)))
        spans["last_fall"].append((last-start, launch, falls.index(last)))
        if earliest > start:
            result["all_rises_pending"] += 1
        elif latest > start:
            result["some_rises_pending"] += 1
        elif last > start:
            result["only_falls_pending"] += 1
        else:
            result["cleared"] += 1
    for edge, samples in spans.items():
        minimum, launch, bit = min(samples)
        result[edge] = dict(min_ps=minimum, max_ps=max(samples)[0], new_launch=launch, old_bit=bit)
    return result


def check(case, label):
    run = case.run(10240, trace=True)
    summary = {k: run[k] for k in ("name", "corner", "launches", "period_ps", "words_sha256",
                                   "observed_sha256", "passed", "first_error")}
    summary.update(case.source, configuration=label)
    if run["passed"]:
        summary["overlap"] = measure(run["inputs"], run["outputs"])
    return summary


ACCEL_TX = PHYSICAL / "io/accelerated.json"
SS_TX = PHYSICAL / "io/ss2450.json"
SS_CHAIN = PHYSICAL / "pulses/fanout_ss_2450_1_15.json"
SHORT_CHAIN = PHYSICAL / "pulses/cadence.json"
KEEPER_CHAIN = PHYSICAL / "pulses/keeper.json"


def configurations(name, corner, matched):
    cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    graph = optimized(name)
    if matched:
        yield "accelerated", Experiment(graph, cells, SHORT_CHAIN, profile="fanout/1.15", tx=ACCEL_TX)
        if corner == "ss":
            yield "ss2450", Experiment(graph, cells, SS_CHAIN, profile="fanout/1.15", tx=SS_TX)
        yield "keeper115", configure(name, corner, timing=KEEPER_CHAIN, tx=ACCEL_TX)
    else:
        yield "fanout", Experiment(graph, cells, PHYSICAL / "pulses/fanout.json", profile="tapered", tx=TX)
        yield "cadence", Experiment(graph, cells, SHORT_CHAIN, profile="fanout/1.15", tx=TX)
        yield "keeper", configure(name, corner)


def generate(corners):
    results = []
    for matched in (False, True):
        for corner in corners:
            for name in ("dot4", "tile"):
                for label, case in configurations(name, corner, matched):
                    results.append(check(case, label))
                print(name, corner, flush=True)
    return dict(cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate(args.corners))
