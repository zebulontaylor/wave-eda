"""Retune K-wave delay chains against several extracted TT timing graphs."""

import argparse
import ctypes
import gzip
from graphlib import TopologicalSorter
from itertools import product
import json
import math
from pathlib import Path
import subprocess
import tempfile

from balance.graph import EDGES
from balance.mixed import delay_area, pulse_bound
from balance.physical import CORNERS, PREFIX, read
from timing.window import solve
from .optimize import CELLS, edits
from .snapshot import decode

HERE = Path(__file__).parent
TT = CORNERS[0]
# Rise and fall delay in ps. A stage driven by arithmetic has a slower input
# slew than the remaining stages on the branch.
STEADY = ((534, 546), (244, 239), (173, 176), (82, 82))
EXTRA = ((22, 17), (37, 20), (45, 30), (36, 29))


def stages(counts):
    first = True
    for n, (r, f), (dr, df) in zip(counts, STEADY, EXTRA, strict=True):
        for _ in range(n):
            yield (r + dr, f + df) if first else (r, f)
            first = False


def chain(counts):
    """Return cumulative delays and the two worst pending-edge delays in ps."""
    rise = fall = 0
    high = low = -math.inf
    for dr, df in stages(counts):
        high = max(high, rise - fall + dr)
        low = max(low, fall - rise + df)
        rise += dr
        fall += df
    return rise, fall, high, low


def library():
    # Retain a low pulse cost option in each bin of mean delay and asymmetry.
    bins = {}
    for x in product(range(10), range(13), range(6), range(22)):
        r, f, high, low = chain(x)
        if max(r, f) > 5200:
            continue
        key = round((r + f) / 42), round((r - f) / 20)
        cost = max(high, low, 0) + 4 * sum(x)
        if key not in bins or cost < bins[key][0]:
            bins[key] = cost, x
    return sorted(x for _, x in bins.values())


def counts_for(plan, pins, prefixes):
    """Reject shared chains or a different cell order instead of reordering them."""
    paths = {}
    for entry in plan["edits"]:
        if "resize" in entry:
            continue
        cell = entry["cell"].removeprefix(PREFIX)
        counts = paths.setdefault(entry["sink"], [0] * len(CELLS))
        idx = CELLS.index(cell)
        if (entry.get("also") or any(counts[idx:]) or type(entry["count"]) is not int
                or entry["count"] <= 0):
            raise ValueError("expected ordered, private delay chains")
        counts[idx] = entry["count"]
    current = [tuple(paths.get(prefixes[0] + pin, [0] * len(CELLS))) for pin in pins]
    if paths != {q + s: list(x) for q in prefixes for s, x in zip(pins, current) if any(x)}:
        raise ValueError("expected identical edits on each replica")
    return current


def prepare(graph, pins, prefixes):
    """Flatten the DAG for score.cpp. Each output's rising node comes first."""
    import numpy as np

    deps = {}
    for (pin, _), paths in graph.inputs.items():
        deps.setdefault(pin, set()).update(a.source[0] for a in paths)
    order = list(TopologicalSorter(deps).static_order())
    indices = {p: 2 * i for i, p in enumerate(order)}
    sinks = {q + s: i for i, (q, s) in enumerate(product(prefixes, pins))}
    nodes, arcs, lower, upper, loads = [], [], [], [], {}
    for pin in order:
        for edge in EDGES:
            v = pin, edge
            lo, hi = graph.launch.get(v, (0., 0.))
            lower.append(lo)
            upper.append(hi)
            start = len(arcs)
            for a in graph.inputs.get(v, []):
                idx = sinks[a.sink]
                cost = 0 if v in graph.endpoints else a.late
                src = indices[a.source[0]]
                if idx in loads and loads[idx][0] != src:
                    raise ValueError(f"inconsistent driver at {a.sink}")
                loads[idx] = src, max(loads.get(idx, (src, 0))[1], cost)
                arcs.append((src + EDGES.index(a.source[1]), idx, a.early, a.late))
            if start == len(arcs) and v not in graph.launch:
                raise ValueError(f"missing arrival at {v}")
            lat, setup, hold = graph.endpoints.get(v, (0, -math.inf, -math.inf))
            nodes.append((start, len(arcs), setup + graph.uncertainty - lat,
                          hold + graph.uncertainty + lat))
    if len(loads) != len(prefixes) * len(pins):
        raise ValueError("incomplete replica inputs")
    return (np.array(nodes, dtype="i4,i4,f8,f8"), np.array(arcs, dtype="i4,i4,f8,f8"),
            np.array([loads[i] for i in range(len(sinks))],
                     np.dtype([("source", "i4"), ("cost", "f8")], align=True)),
            np.array(lower, dtype="f8"), np.array(upper, dtype="f8"))


def compile_score(scratch):
    path = Path(scratch) / "score.so"
    subprocess.run(["c++", "-std=c++17", "-O3", "-shared", "-fPIC",
                    str(HERE / "score.cpp"), "-o", str(path)], check=True)
    function = ctypes.CDLL(str(path)).score
    i, d, ptr = ctypes.c_int, ctypes.c_double, ctypes.c_void_p
    function.argtypes = [i, i, i] + [ptr] * 6 + [i] + [ptr] * 3 + [i, d, d, d]
    function.restype = None
    return function


def improve(graphs, pins, prefixes, initial, cycles, period, iterations=63):
    """Change one kernel input at a time, scoring all copies and seeds at once."""
    import numpy as np

    if (not graphs or not pins or len(initial) != len(pins) or not prefixes
            or type(cycles) is not int or cycles < 2 or period <= 0 or iterations < 1):
        raise ValueError("expected one initial chain per pin and a positive K-wave search")
    views = [prepare(g, pins, prefixes) for g in graphs]
    options = library()
    events = np.array([chain(x) for x in options], dtype="f8")
    centers = events[:, :2].mean(axis=1)
    steps = list(initial)
    with tempfile.TemporaryDirectory() as scratch:
        score = compile_score(scratch)
        for step in range(iterations):
            current = np.array([chain(x) for x in steps], dtype="f8")
            keys, paths, values = [0], [steps[0]], [current[0]]
            for i, x in enumerate(steps):
                center = current[i, :2].mean()
                near = (np.abs(centers - center) < 154) & (np.abs(events[:, 0] - events[:, 1]) <= 45)
                for j in np.flatnonzero(near):
                    if options[j] != x:
                        keys.append(i)
                        paths.append(options[j])
                        values.append(events[j])
            which = np.array(keys, dtype="i4")
            proposals = np.array(values, dtype="f8")
            changes = np.tile(current, (len(prefixes), 1))
            costs = np.zeros(len(keys))
            # Increasing emphasis on the worst deficit prevents one tight
            # branch from dominating the entire early search.
            temperature = 27 if step < 24 else 16 if step < 46 else 9
            for graph, arrays in zip(graphs, views):
                pointers = [a.ctypes.data for a in (*arrays, changes)]
                score(len(arrays[0]), len(pins), len(prefixes), *pointers,
                      len(keys), which.ctypes.data, proposals.ctypes.data, costs.ctypes.data,
                      cycles, period, graph.uncertainty, temperature)
            idx = np.argmin(costs)
            if idx == 0 or costs[0] - costs[idx] < 1e-6:
                if step >= 46:
                    break
            else:
                steps[keys[idx]] = paths[idx]
    return dict(zip(pins, steps))


def tt_snapshot(path):
    with gzip.open(path, "rt") as f:
        data = json.load(f)
    return data, decode(TT, data["corners"][TT])


def search(case, directory, kernel, prefixes):
    from .optimize import continuous, quantize
    from .replicas import average

    graphs = []
    for label in case["seeds"]:
        seed, graph = tt_snapshot(directory / f"{label}.json.gz")
        if not graphs:
            base = seed
        elif any(seed[k] != base[k] for k in ("top", "mapped_sha256", "resizes")):
            raise ValueError("different seed mappings or drive strengths")
        graphs.append(graph)
    if not graphs:
        raise ValueError("no timing models")
    cycles, period = case["cycles"], case["period"]
    fit = average(graphs, kernel, prefixes)
    if "initial" in case:
        initial = read(directory / "plans" / (case["initial"] + ".json"))
        if (initial["top"] != base["top"] or initial["mapped_sha256"] != base["mapped_sha256"]
                or [e for e in initial["edits"] if "resize" in e] != base["resizes"]):
            raise ValueError("initial plan and seed mapping differ")
        pins = sorted({a.sink for paths in kernel.inputs.values() for a in paths})
        before = counts_for(initial, pins, prefixes)
        counts = improve(graphs, pins, prefixes, before, cycles, period, case["iterations"])
        local = edits(counts)
    else:
        if "margin" in case:
            m = case["margin"]
            _, ds = continuous(fit, cycles, period, stage=230, margin=m, pulse_margin=m)
            reserve = case["reserve"]
        else:
            m, ds = continuous(fit, cycles, period, stage=175, maximize_margin=True)
            reserve = m + case["reserve_delta"]
        local = quantize(fit, ds, period, reserve, calibrated=True)
    changes = [dict(e, sink=q + e["sink"]) for q in prefixes for e in local]
    plan = dict(top=base["top"], mapped_sha256=base["mapped_sha256"], edits=base["resizes"] + changes)
    return plan, dict(zip(case["seeds"], graphs))


def recheck(graph, plan, cycles):
    """Recompute all early and late arrivals, including every new internal output."""
    changes = [e for e in plan["edits"] if "resize" not in e]
    seen = set()
    terms = []
    for edit in changes:
        sink = edit["sink"]
        idx = CELLS.index(edit["cell"].removeprefix(PREFIX))
        r, f = STEADY[idx]
        count = edit["count"]
        if sink not in seen:
            seen.add(sink)
            dr, df = EXTRA[idx]
            terms.append((sink, 1, dict(rise=r + dr, fall=f + df)))
            count -= 1
        if count:
            terms.append((sink, count, dict(rise=r, fall=f)))
    data = graph.edited(terms)
    window = solve(dict(corners=[data.estimate([])], uncertainty_ps=graph.uncertainty), cycles)
    pulse = pulse_bound(data)["min_period_ps"]
    t = window["min_period_ps"]
    return dict(setup_ps=math.ceil(t - window["checks"]["setup"]["slack_ps"] / cycles),
                hold_ps=window["max_period_ps"], directional_ps=pulse,
                internal_ps=t - window["checks"]["internal"]["slack_ps"],
                data_window_ps=[max(pulse, t), window["max_period_ps"]])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", help="search name from the experiment file")
    cli.add_argument("--spec", type=Path, default=HERE / "searches.json")
    cli.add_argument("--out", type=Path, help="save the experimental plan to a new file")
    cli.add_argument("--verify", action="store_true", help="require the exact archived edits")
    args = cli.parse_args()
    try:
        spec = read(args.spec)
        folder = args.spec.parent
        case = spec["cases"][args.case]
        _, kernel = tt_snapshot(folder / (spec["kernel"] + ".json.gz"))
        plan, graphs = search(case, folder, kernel, spec["replicas"])
        if args.verify and plan != read(folder / "plans" / (args.case + ".json")):
            raise ValueError("new proposal differs from the archived plan")
        rows = {}
        for label, graph in graphs.items():
            model, _ = tt_snapshot(folder / (label + ".json.gz"))
            rows[label] = recheck(graph, plan, case["cycles"])
            rows[label]["seed_clock_floor_ps"] = model["corners"][TT]["clock_floor_ps"]
        report = dict(stage="TT data estimate", cycles=case["cycles"], target_ps=case["period"],
                      delay_cells=sum(e.get("count", 0) for e in plan["edits"]),
                      delay_area_um2=delay_area(plan), checks=rows)
        print(json.dumps(report, indent=2))
        if args.out:
            with args.out.open("x") as out:
                json.dump(plan, out, indent=2)
                out.write("\n")
    except (OSError, TypeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
