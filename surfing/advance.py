"""Estimate how much earlier late assist edges would have to reach the routed timing pins."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import model, native, operating, proxy
from .directed import patterns_module


def offsets(graph, timing, ps):
    """Shorten hops after level two unless a local timing edge would reverse."""
    minimum = [float("inf")] * (graph["depth"] + 1)
    for pulse in timing["pulses"]:
        rise = pulse["rise_ps"]
        for gate in graph["nodes"]:
            gap = rise[gate["id"]] - max(rise[i] for i in gate["args"])
            level = gate["level"]
            minimum[level] = min(gap, minimum[level])
    held = [j for j in range(1, len(minimum)) if j <= 2 or minimum[j] <= ps]
    shift = [0]
    for j in range(1, len(minimum)):
        shift.append(shift[-1] - (0 if j in held else ps))
    return [0] * len(graph["inputs"]) + [shift[n["level"]] for n in graph["nodes"]], held


def check(graph, cells, timing, inputs, receiver, shift):
    result = native.replay(graph, cells, timing, inputs, receiver=receiver, skew=shift)
    return dict(passed=result["passed"], good=result["good"], bits=result["bit_checks"],
                outside_table=result["outside_table"], first_failure=result["first_failure"],
                errors={k: v for k, v in result["errors"].items() if v},
                margins_ps={k: round(v, 4) for k, v in result["margins_ps"].items()})


def unshifted(path):
    """Cross-check a measured repair without altering the timing edges."""
    result = proxy.project(path, directed=True)
    if result["replay"] is None:
        return result
    raw = json.loads(path.read_bytes())
    graph = model.arithmetic().build("tile")
    _, timing = proxy.audit(graph, raw)
    io = json.loads(operating.BOUNDARY.read_bytes())["envelope"]["tt"]
    rx = dict(io, capture_ps=raw["roots_ps"][0] + 2 * raw["period_ps"])
    words = native.words(graph, 10240)
    inputs = proxy.launch(graph, timing, io, words)
    result.update(seed=native.SEED, burst_words=len(words), burst_sha256=native.digest(words),
                  negative_hops=raw["negative_hops"], min_hop=raw["min_hop"], burst={})
    for label in ("cells", "fitted"):
        cells = json.loads((model.PHYSICAL / label / "tt.json").read_bytes())
        result["burst"][label] = check(graph, cells, timing, inputs, rx, None)
    return result


def study():
    path = model.PHYSICAL / "tree/spines_boost65.json"
    data = json.loads(path.read_bytes())
    graph = model.arithmetic().build("tile")
    _, timing = proxy.audit(graph, data)
    if timing is None:
        raise ValueError("unusable timing source")
    io = json.loads(operating.BOUNDARY.read_bytes())["envelope"]["tt"]
    rx = dict(io, capture_ps=data["roots_ps"][0] + 2 * data["period_ps"])
    files = [path, model.ARRAY, operating.BOUNDARY]
    tables = {}
    for name in ("cells", "fitted"):
        table = model.PHYSICAL / name / "tt.json"
        files.append(table)
        tables[name] = json.loads(table.read_bytes())

    directed = patterns_module().directed("tile")
    burst = native.words(graph, 10240)
    inputs = proxy.launch(graph, timing, io, directed)
    long_inputs = proxy.launch(graph, timing, io, burst)
    cases = []
    for step in range(0, 25, 2):
        skew, held = offsets(graph, timing, step)
        hop = min(row["rise_ps"][gate["id"]] + skew[gate["id"]] - row["rise_ps"][i] - skew[i]
                  for row in timing["pulses"] for gate in graph["nodes"] for i in gate["args"])
        if hop <= 0:
            raise ValueError("timing order reversed along a data edge")
        row = dict(advance_per_hop_ps=step, preserved_hops=held, minimum_hop_ps=round(hop, 3),
                   final_advance_ps=-skew[-1], directed={})
        for name, cells in tables.items():
            row["directed"][name] = check(graph, cells, timing, inputs, rx, skew)
        if step in (0, 14, 16, 20, 24):
            row["burst"] = {k: check(graph, c, timing, long_inputs, rx, skew)
                            for k, c in tables.items()}
        cases.append(row)
    return dict(sha256={str(p.relative_to(model.ROOT)): sha256(p.read_bytes()).hexdigest()
                        for p in files},
                seed=native.SEED, burst_words=len(burst), burst_sha256=native.digest(burst),
                directed_words=directed, capture_ps=rx["capture_ps"], period_ps=timing["period_ps"],
                hypothetical=True, cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unshifted", type=Path, help="use an actual pin trace without any advances")
    args = parser.parse_args()
    print(json.dumps(unshifted(args.unshifted) if args.unshifted else study(),
                     allow_nan=False, indent=2))
