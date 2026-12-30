"""Check a merged XOR3/majority stage with measured keeper timing curves."""

import argparse
import json
from pathlib import Path

from .. import model
from ..operating import PHYSICAL, schedule
from . import digest, words
from .__main__ import Experiment, save
from .archive import CORNERS
from .fanout import optimized
from .fitted import screen
from .transitions import supplemental, transition
from .widths import TX

CHAIN = PHYSICAL / "pulses/fused.json"


def configure(name, corner, *, timing=CHAIN, tx=TX, profile="tapered"):
    fitted = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    parity = json.loads((PHYSICAL / "fused/keeper" / f"{corner}.json").read_bytes())
    if (parity.get("circuit") != "keeper" or any(p["op"] != "sxor3" for p in parity["cells"])
            or any(fitted[key] != parity[key] for key in ("corner", "supply_v", "temperature_c"))):
        raise ValueError("keeper and arithmetic curves are incompatible")
    cells = dict(fitted, cells=fitted["cells"] + parity["cells"])
    case = Experiment(optimized(name, "fused"), cells, timing, tx=tx, profile=profile)
    case.source.update(keeper_sha256=digest(parity), fitted_sha256=digest(fitted))
    return case


def limiting_pair(case, stream, run):
    """Recover the operand schedule for the least overlap and the previous word."""
    graph = case.graph
    limit = run["limiting"]["overlap"]
    node, launch = limit["node"], limit["launch"]
    gate = graph["nodes"][node - len(graph["inputs"])]
    fanout = sum(g["args"].count(node) for g in graph["nodes"])
    timing, inputs, _ = schedule(graph, case.chain, case.io, stream[:launch+1])
    pulses = timing["pulses"]
    window, rows = [], []
    start = max(0, launch - 1)
    for i in range(start, launch+1):
        j = min(i, len(pulses)-1)
        offset = (i-j)*timing["period_ps"]
        window.append(dict(rise_ps=[t+offset for t in pulses[j]["rise_ps"]],
                           width_ps=pulses[j]["width_ps"]))
    trace = model.replay(graph, case.cells, dict(timing, pulses=window),
                         inputs[start:], trace=True)["trace"]
    for j, (events, pulse) in enumerate(zip(trace, window, strict=True), start=start):
        waveform = case.chain["leaves"][min(j, len(pulses)-1)]
        level = gate["level"]
        origin = pulse["rise_ps"][level-1]
        args = [events[p] for p in gate["args"]]
        pins = [model.Pulse(**p) for p in args]
        _, _, overlap, _ = model.enable(gate["op"], pins)
        pattern = "".join(str(p.bit) for p in pins)
        cell, = [r for r in case.cells["cells"] if (r["op"], r["pattern"], r["fanout"]) ==
                 (gate["op"], pattern, max(1, fanout))]
        rows.append(dict(launch=j, word=stream[j], pattern=pattern,
                         fast_rise_ps=origin, fast_width_ps=pulse["width_ps"][level-1],
                         fast_slew_ps=waveform["slew_ps"][level],
                         rise_minus_fast_ps=[p.rise_ps - origin for p in pins],
                         width_ps=[p.width_ps for p in pins], overlap_ps=overlap,
                         required_overlap_ps=cell["min_overlap_ps"]))
    if abs(overlap - cell["min_overlap_ps"] - run["margins_ps"]["overlap"]) > 1e-8:
        raise ValueError("input pair does not reproduce the minimum overlap")
    return dict(corner=case.cells["corner"], name=graph["name"], launches=len(stream),
                gate=gate, fanout=max(1, fanout), rows=rows)


def generate(corners, *, timing=CHAIN, tx=TX, profile="tapered"):
    cases, pairs, limits = [], [], []
    for corner in corners:
        for name in ("dot4", "tile"):
            case = configure(name, corner, timing=timing, tx=tx, profile=profile)
            cases.append(screen(case))
            pairs.append(supplemental(case, "keeper"))
            limits.append(limiting_pair(case, words(case.graph), cases[-1]))
            limits.append(limiting_pair(case, transition().burst(name), pairs[-1]))
    return dict(cases=cases, transitions=pairs, limits=limits)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--timing", type=Path, default=CHAIN)
    parser.add_argument("--tx", type=Path, default=TX)
    parser.add_argument("--profile", default="tapered")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate(args.corners, timing=args.timing, tx=args.tx, profile=args.profile))
