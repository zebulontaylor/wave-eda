"""Check every per-cell input tuple on the same dot and tile launches with fast on and off."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from . import model, operating


def summarize(run, graph):
    events = run.pop("trace")
    run.pop("outputs")
    sampled = run.pop("sampled_ids")
    run["sampled_bits"] = sum(map(len, sampled))
    run["wrong_indices"] = sum(i != j for i, row in enumerate(sampled) for j in row)
    run["cell_patterns"] = 0
    for gate in graph["nodes"]:
        hits = {tuple(row[k]["bit"] for k in gate["args"]) for row in events}
        if len(hits) != 2 ** len(gate["args"]):
            raise ValueError(f"cell {gate['id']} missed an input tuple")
        run["cell_patterns"] += len(hits)
    return run


def patterns_module():
    # The pattern generator imports its sibling graph.py by name.
    sys.path.insert(0, str(model.ARRAY.parent))
    try:
        import patterns
    finally:
        sys.path.pop(0)
    return patterns


def experiment(labels, profiles=("short",)):
    patterns = patterns_module()
    files = [operating.CHAIN, operating.BOUNDARY, model.ARRAY, Path(patterns.__file__)]
    if "tapered" in profiles:
        files.append(operating.SIZING)
    result = {}
    for name in ("dot4", "tile"):
        graph = model.arithmetic().build(name)
        stream = patterns.directed(name)
        result[name] = dict(words=stream)
        for corner in ("tt", "ff", "ss"):
            tables = {}
            for label in labels:
                path = model.PHYSICAL / label / f"{corner}.json"
                if path not in files:
                    files.append(path)
                cells = json.loads(path.read_bytes())
                for profile in profiles:
                    timing, inputs, receiver = operating.nominal(graph, corner, stream, profile=profile)
                    cases = {}
                    for mode in ("assisted", "off"):
                        run = model.replay(graph, cells, timing, inputs, assist=mode == "assisted",
                                           receiver=receiver, trace=True)
                        cases[mode] = summarize(run, graph)
                    tables[label if profile == "short" else label + "_" + profile] = cases
            result[name][corner] = tables
    return dict(sha256={str(path.relative_to(model.ROOT)): sha256(path.read_bytes()).hexdigest()
                        for path in files}, cases=result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", choices=("cells", "fitted"), action="append")
    parser.add_argument("--profile", choices=("short", "tapered"), action="append")
    args = parser.parse_args()
    print(json.dumps(experiment(args.tables or ["cells"], args.profile or ["short"]),
                     indent=2, allow_nan=False))
