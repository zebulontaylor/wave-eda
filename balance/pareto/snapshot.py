"""Archive routed rise/fall arcs for repeatable branch-delay experiments."""

import argparse
from dataclasses import replace
import gzip
import json
from pathlib import Path

from balance.__main__ import check_plan, verify_trial
from balance.graph import Arc, Graph
from balance.physical import CORNERS, digest, load, read


def strip(graph, plan):
    """Bypass the seed plan's delay outputs while keeping the measured gate arcs."""
    removed = {f"wp_delay_{i}_{stage}/X" for i, e in enumerate(plan["edits"])
               for stage in range(e.get("count", 0))}
    if not removed <= graph.guard.keys():
        raise ValueError("missing seed delay output")

    def bypass(arc):
        source = arc.source
        while source[0] in removed:
            prev, = graph.inputs[source]
            if prev.source[1] != source[1]:
                raise ValueError("delay cell reversed polarity")
            source = prev.source
        return replace(arc, source=source)

    inputs = {key: [bypass(a) for a in arcs] for key, arcs in graph.inputs.items()
              if key[0] not in removed}
    guard = {pin: value for pin, value in graph.guard.items() if pin not in removed}
    return replace(graph, inputs=inputs, guard=guard)


def encode(graph, pulse):
    return dict(uncertainty_ps=graph.uncertainty, clock_floor_ps=pulse,
                launch=list(graph.launch.items()), endpoints=list(graph.endpoints.items()),
                guard=graph.guard, inputs=[[v, [[a.source, a.sink, a.early, a.late] for a in arcs]]
                                          for v, arcs in graph.inputs.items()])


def decode(name, data):
    def pairs(key):
        return {tuple(v): tuple(values) for v, values in data[key]}

    inputs = {tuple(v): [Arc(tuple(src), sink, lo, hi) for src, sink, lo, hi in arcs]
              for v, arcs in data["inputs"]}
    return Graph(name, pairs("launch"), inputs, data["guard"], pairs("endpoints"),
                 data["uncertainty_ps"])


def save(path, snapshot):
    raw = json.dumps(snapshot, allow_nan=False, separators=(",", ":")).encode()
    with path.open("xb") as out:
        out.write(gzip.compress(raw, mtime=0))


def capture(base, seed, top):
    route = seed / "route" / top
    if read(route / "trial.json")["launch_clock_stages"]:
        raise ValueError("expected a seed without launch clock delay stages")
    if base.resolve() == seed.resolve() and not (seed / top / "plan.json").exists():
        graphs, _, info = load(seed, top)
        corners = {n: encode(g, info["corners"][n]["pulse"]["min_period_ps"])
                   for n, g in graphs.items()}
        return dict(top=top, mapped_sha256=info["sha256"]["mapped.v"],
                    seed_sha256=digest(route / "trial.json"), corners=corners, resizes=[])
    plan = read(seed / top / "plan.json")
    original, _, base_info = load(base, top)
    check_plan(plan, base_info, original[CORNERS[0]], routed=True)
    verify_trial(base, seed, top, plan)
    graphs, _, info = load(seed, top)
    corners = {}
    for name, graph in graphs.items():
        unpadded = strip(graph, plan)
        baseline = original[name]
        if (unpadded.guard != baseline.guard or unpadded.launch.keys() != baseline.launch.keys()
                or unpadded.endpoints.keys() != baseline.endpoints.keys()):
            raise ValueError("seed and original mapping disagree")
        corners[name] = encode(unpadded, info["corners"][name]["pulse"]["min_period_ps"])
    return dict(top=top, mapped_sha256=plan["mapped_sha256"],
                seed_sha256=digest(route / "trial.json"), corners=corners,
                resizes=[e for e in plan["edits"] if "resize" in e])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "seed", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--top", required=True)
    args = parser.parse_args()
    save(args.out, capture(args.base, args.seed, args.top))
