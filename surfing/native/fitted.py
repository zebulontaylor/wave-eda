"""Screen the same packed words with connected-cell transfer tables."""

import argparse
from collections import Counter
import json
from pathlib import Path

from .. import model
from .archive import CORNERS, PHYSICAL, Experiment, save, summarize


def witness(case, which, check, launch, node, margin):
    """Recover the local waveform with the original burst's absolute times."""
    timing, inputs, _ = case.stimuli(launch + 2)
    graph = case.graph
    gate = graph["nodes"][node - len(graph["inputs"])]
    start = max(0, launch - 2)
    rows = timing["pulses"]
    index = min(launch, len(rows)-1)
    dt = (launch - index) * timing["period_ps"]
    single = dict(timing, pulses=[dict(rise_ps=[x + dt for x in rows[index]["rise_ps"]],
                                      width_ps=rows[index]["width_ps"])])
    trace = model.replay(graph, case.cells, single, inputs[launch:launch+1], trace=True)["trace"][0]
    args = [trace[p] for p in gate["args"]]
    pattern = "".join(str(p["bit"]) for p in args)
    fanout = Counter(p for n in graph["nodes"] for p in n["args"])
    key = gate["op"], pattern, max(1, fanout[node])
    profile, = [r for r in case.cells["cells"] if (r["op"], r["pattern"], r["fanout"]) == key]
    _, trigger, overlap, selected = model.enable(gate["op"], [model.Pulse(**p) for p in args])
    if check == "overlap" and abs(overlap - profile["min_overlap_ps"] - margin) > 1e-8:
        raise ValueError("witness does not reproduce the diagnosed overlap")
    return dict(which=which, check=check, launch=launch, node=node, margin_ps=margin,
                first_launch=start, words=[r["word"] for r in inputs[start:launch+2]],
                op=gate["op"], level=gate["level"], pins=gate["args"], pattern=pattern,
                input_pulses=args, output_pulse=trace[node], trigger_ps=trigger,
                active_pins=[gate["args"][j] for j in selected],
                overlap_ps=overlap, required_overlap_ps=profile["min_overlap_ps"])


def screen(case, *, count=10240):
    result = summarize(case.run(count))
    first = result["first_failure"]
    witnesses = []
    if first:
        witnesses.append(witness(case, "first", first["check"], first["launch"], first["node"],
                                 first["margin_ps"]))
        for check, margin in result["margins_ps"].items():
            if margin < 0:
                point = result["limiting"][check]
                witnesses.append(witness(case, "minimum", check, point["launch"], point["node"], margin))
    result["witnesses"] = witnesses
    return result


def generate(corners, profile):
    cases = []
    for corner in corners:
        cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
        for name in ("dot4", "tile"):
            graph = model.arithmetic().build(name)
            source = "sizing.json" if profile == "tapered" else "results.json"
            case = Experiment(graph, cells, PHYSICAL / "pulses" / source, profile=profile)
            cases.append(screen(case))
    return dict(cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--profile", choices=("short", "tapered"), default="short")
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    save(options.output, generate(options.corners, options.profile))
