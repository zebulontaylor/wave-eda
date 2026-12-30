"""Plan a TT zero-phase K-wave repair and report estimates on every seed."""

import argparse
import gzip
import json
import math
from pathlib import Path

from balance.__main__ import delay
from balance.mixed import delay_area, pulse_bound
from balance.physical import CORNERS
from timing.window import solve, unique_keys
from .optimize import CELLS, LOADED, continuous, nearest, quantize
from .replicas import average
from .snapshot import decode

HERE = Path(__file__).parent
TT = CORNERS[0]


def load_snapshot(path):
    with gzip.open(path, "rt") as f:
        data = json.load(f, object_pairs_hook=unique_keys)
    if set(data["corners"]) != set(CORNERS):
        raise ValueError("expected all three timing corners")
    return data


def predict(graph, cycles, edits, clock, *, loaded=True, resizes=0):
    def rate(cell):
        if loaded and graph.name == TT:
            tr, tf = LOADED[CELLS.index(cell.split("__")[-1])]
            return dict(rise=tr, fall=tf)
        return delay(cell, graph.name)

    # Instance names in the physical plan include the leading size changes.
    placeholders = [(edits[0]["sink"], 0, {})] * resizes if edits else []
    edited = graph.edited(placeholders + [(e["sink"], e["count"], rate(e["cell"])) for e in edits])
    bounds = dict(uncertainty_ps=graph.uncertainty, corners=[edited.estimate([])])
    w = solve(bounds, cycles)
    pulse = pulse_bound(edited)
    low = max(w["min_period_ps"], pulse["min_period_ps"], clock)
    high = w["max_period_ps"]
    checks = solve(bounds, cycles, period_ps=low)["checks"]
    return dict(min_ps=low, max_ps=high, feasible=low <= high, clock_floor_ps=clock,
                directional_floor_ps=pulse["min_period_ps"], directional_sink=pulse["sink"],
                internal_floor_ps=low - checks["internal"]["slack_ps"],
                setup_span_ps=cycles * low - checks["setup"]["slack_ps"],
                hold_span_ps=(cycles - 1) * low + checks["hold"]["slack_ps"],
                checks_at_min=checks)


def propose(seeds, cycles, target, margin, *, kernel=None, prefixes=()):
    """Use a common plan for replicas, scoring the final edits on the full graphs."""
    base = seeds[0]
    if any(s[k] != base[k] for s in seeds for k in ("top", "mapped_sha256", "resizes")):
        raise ValueError("inconsistent base mapping or retained drive strengths")
    graphs = [decode(TT, s["corners"][TT]) for s in seeds]
    if kernel:
        model = average(graphs, decode(TT, kernel["corners"][TT]), prefixes)
        _, ds = continuous(model, cycles, target, margin=margin, stage=300,
                           pulse_margin=max(0, margin - 50))
        local = quantize(model, ds, target, max(0, margin - 85))
        changes = [dict(e, sink=p + e["sink"]) for p in prefixes for e in local]
    else:
        if prefixes or len(seeds) != 1:
            raise ValueError("multiple routes or replicas require a kernel")
        _, ds = continuous(graphs[0], cycles, target, margin=margin, stage=540,
                           pulse_margin=max(0, margin - 55))
        changes = nearest(ds)
    plan = dict(top=base["top"], mapped_sha256=base["mapped_sha256"],
                edits=base["resizes"] + changes)
    checks = []
    for seed in seeds:
        corners = {}
        for name, data in seed["corners"].items():
            corners[name] = predict(decode(name, data), cycles, changes,
                                    data["clock_floor_ps"], loaded=bool(kernel),
                                    resizes=len(base["resizes"]))
        checks.append(dict(seed_sha256=seed["seed_sha256"], corners=corners))
    low = max(row["corners"][TT]["min_ps"] for row in checks)
    high = min(row["corners"][TT]["max_ps"] for row in checks)
    summary = dict(stage="estimate", cycles=cycles, target_ps=target, margin_ps=margin,
                   delay_cells=sum(e["count"] for e in changes), delay_um2=delay_area(plan),
                   tt_min_ps=low, tt_max_ps=high, tt_target_met=low <= target <= high,
                   checks=checks)
    return plan, summary


def floors(seed, maximum):
    """The minimum continuous model period, with all branch delays free."""
    if maximum < 2:
        raise ValueError("expected a sweep through K >= 2")
    data = seed["corners"][TT]
    graph = decode(TT, data)
    rows = []
    for k in range(2, maximum + 1):
        t, _ = continuous(graph, k)
        rows.append(dict(cycles=k, model_ps=round(t, 6),
                         including_seed_clock_ps=max(data["clock_floor_ps"], math.ceil(t))))
    return dict(stage="continuous TT relaxation", seed_sha256=seed["seed_sha256"], rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--seed", type=Path, default=HERE / "arcs.json.gz")
    parser.add_argument("--feedback", type=Path, action="append", default=[])
    parser.add_argument("--kernel", type=Path)
    parser.add_argument("--replicas", nargs="+", default=[])
    parser.add_argument("--cycles", type=int)
    parser.add_argument("--target-ps", type=int)
    parser.add_argument("--margin-ps", type=int)
    parser.add_argument("--floors-through", type=int)
    parser.add_argument("--out", type=Path, help="new plan path, written only if TT target fits")
    args = parser.parse_args()
    try:
        seed = load_snapshot(args.seed)
        if args.floors_through is not None:
            if any((args.feedback, args.kernel, args.replicas, args.out, args.cycles,
                    args.target_ps, args.margin_ps)):
                parser.error("the floor sweep takes one seed and no plan options")
            print(json.dumps(floors(seed, args.floors_through), indent=2))
            return 0
        if None in (args.cycles, args.target_ps, args.margin_ps):
            parser.error("supply --cycles, --target-ps and --margin-ps for planning")
        seeds = [seed] + [load_snapshot(path) for path in args.feedback]
        kernel = load_snapshot(args.kernel) if args.kernel else None
        plan, report = propose(seeds, args.cycles, args.target_ps, args.margin_ps,
                               kernel=kernel, prefixes=args.replicas)
        print(json.dumps(report, indent=2, allow_nan=False))
        if not report["tt_target_met"]:
            return 1
        if args.out:
            with args.out.open("x") as out:
                json.dump(plan, out, indent=2)
                out.write("\n")
        return 0
    except (OSError, KeyError, TypeError, ValueError, IndexError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
