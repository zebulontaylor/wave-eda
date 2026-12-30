"""Choose short data chains for a proposed change to launch clock insertion."""

import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
import json
import math
from pathlib import Path

from timing.window import integer, solve
from .__main__ import check_plan, delay
from .graph import EDGES
from .mixed import SITES, branches, delay_area, pulse_bound
from .physical import CORNERS, PREFIX, load


# The tile model includes a wire allowance for the fine adjustment cell.
def stage(cell, corner):
    if cell == "buf_1":
        return dict(zip(EDGES, ((79, 77), (51, 50), (287, 276))[CORNERS.index(corner)]))
    return delay(cell, corner)


@dataclass(frozen=True)
class Chain:
    segments: tuple
    sites: int
    total: dict
    separation: dict


def chain(segments, corner, guard):
    """Compute the worst next-input and next-output limits at every added cell."""
    total = dict.fromkeys(EDGES, 0)
    separation = dict.fromkeys(EDGES, guard)
    sites = 0
    for cell, count in segments:
        sites += SITES[cell] * count
        dt = stage(cell, corner)
        for _ in range(count):
            for early, late in (EDGES, reversed(EDGES)):
                spread = total[late] - total[early] + dt[late]
                # The next input can cancel a pending output. The next output
                # must also leave the original guard after the current one.
                separation[late] = max(separation[late], spread, spread + guard - dt[early])
            for edge in EDGES:
                total[edge] += dt[edge]
    return Chain(segments, sites, total, separation)


def choices(corner, guard):
    yield chain((), corner, guard)
    for cell in ("dlygate4sd3_1", "clkdlybuf4s25_1", "clkdlybuf4s50_1",
                 "clkdlybuf4s15_1", "buf_1", "clkdlybuf4s50_2"):
        for count in range(1, 11):
            prefix = ((cell, count),)
            yield chain(prefix, corner, guard)
            if cell in ("dlygate4sd3_1", "clkdlybuf4s50_2"):
                for other in ("buf_1", "clkdlybuf4s25_1", "clkdlybuf4s50_1"):
                    for tail in (1, 2):
                        yield chain((*prefix, (other, tail)), corner, guard)


def ordered_loads(graph):
    paths = branches(graph)
    predecessors = defaultdict(set)
    for (pin, _), arcs in graph.inputs.items():
        predecessors[pin].update(a.source[0] for a in arcs)
    order = TopologicalSorter({p: sorted(v) for p, v in sorted(predecessors.items())})
    rank = {pin: k for k, pin in enumerate(order.static_order())}
    # A cell input feeding several outputs must see all downstream constraints.
    def key(sink):
        return -min(rank[v[0]] for v, _ in paths[sink]), sink

    for sink in sorted(paths, key=key):
        yield sink, paths[sink]


def plan_data(graph, period, skew, setup_margin, hold_margin, pulse_margin, upstream):
    """Trade cell sites against hold or pulse deficits propagated to the driver."""
    times = graph.arrivals([])
    lower, upper = defaultdict(lambda: -math.inf), defaultdict(lambda: math.inf)
    for node, (latency, setup, hold) in graph.endpoints.items():
        lower[node] = period + latency + hold + hold_margin + graph.uncertainty - skew
        upper[node] = 2 * period + latency - setup - setup_margin - graph.uncertainty - skew
    guard = max(graph.guard.values())
    options = list(choices(graph.name, guard))
    # The standard long delay provides 1920 ps over eight sites at SS.
    ps_per_site = min(stage("dlygate4sd3_1", graph.name).values()) / SITES["dlygate4sd3_1"]
    edits = []
    for sink, paths in ordered_loads(graph):
        src = paths[0][1].source[0]
        need = dict.fromkeys(EDGES, -math.inf)
        budget = dict.fromkeys(EDGES, math.inf)
        consumer = 0
        for v, arc in paths:
            edge = arc.source[1]
            early, late = times[arc.source]
            need[edge] = max(need[edge], lower[v] - arc.early - early)
            budget[edge] = min(budget[edge], upper[v] - arc.late - late)
            if v not in graph.endpoints:
                consumer = max(consumer, arc.late)

        best = math.inf
        candidates = options if max(need.values()) > 0 else options[:1]
        for option in candidates:
            dt = option.total
            if option.sites and any(dt[e] > budget[e] for e in EDGES):
                continue
            residual = 0
            limits = {}
            for e in EDGES:
                limit = -math.inf
                for l in EDGES:
                    gap = max(consumer + dt[l] - dt[e], option.separation[l] if l != e else guard)
                    limit = max(limit, times[src, l][1] + gap - period + pulse_margin + graph.uncertainty)
                limits[e] = limit
                residual = max(residual, limit - times[src, e][0], need[e] - dt[e])
            score = option.sites * ps_per_site + upstream * residual
            if score < best:
                best, chosen, required = score, option, limits

        for cell, count in chosen.segments:
            edits.append(dict(sink=sink, cell=PREFIX + cell, count=count))
        for e in EDGES:
            lower[src, e] = max(lower[src, e], required[e])
        for v, arc in paths:
            extra = chosen.total[arc.source[1]]
            lower[arc.source] = max(lower[arc.source], lower[v] - arc.early - extra)
            upper[arc.source] = min(upper[arc.source], upper[v] - arc.late - extra)
    return edits


def estimate(graph, edits, skew, clock_floor):
    """Recompute extrema, including all siblings and every added delay output."""
    launch = {v: (lo + skew, hi + skew) for v, (lo, hi) in graph.launch.items()}
    changed = replace(graph, launch=launch).edited([
        (e["sink"], e["count"], stage(e["cell"].removeprefix(PREFIX), graph.name))
        for e in edits])
    data = dict(uncertainty_ps=graph.uncertainty, corners=[changed.estimate([])])
    result = solve(data, 2)
    pulse = pulse_bound(changed)
    return dict(launch_shift_ps=skew, data_min_ps=result["min_period_ps"],
                min_period_ps=max(result["min_period_ps"], pulse["min_period_ps"], clock_floor),
                max_period_ps=result["max_period_ps"], pulse=pulse)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--build", type=Path, required=True, help="unmodified trial root")
    parser.add_argument("--top", required=True)
    parser.add_argument("--ss", type=int, required=True, help="slow corner target in ps")
    parser.add_argument("--skew-ps", nargs=3, type=int, default=(0, 0, 0), metavar=("TT", "FF", "SS"),
                        help="estimated increase in launch latency relative to the receiver")
    parser.add_argument("--setup-margin", type=int, default=650)
    parser.add_argument("--hold-margin", type=int, default=650)
    parser.add_argument("--pulse-margin", type=int, default=650)
    parser.add_argument("--upstream", type=int, default=8, help="weight of remaining upstream delay")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        integer(args.ss, "period", 1)
        integer(args.upstream, "upstream weight", 1)
        margins = args.setup_margin, args.hold_margin, args.pulse_margin
        for value in (*margins, *args.skew_ps):
            integer(value, "margin or skew", 0)
        if (not args.top.isidentifier() or not args.top.endswith("_wave")
                or (args.build / args.top / "plan.json").exists()):
            raise ValueError("expected an unmodified wave trial")
        graphs, _, summary = load(args.build, args.top)
        edits = plan_data(graphs[CORNERS[-1]], args.ss, args.skew_ps[-1], *margins, args.upstream)
        plan = dict(top=args.top, mapped_sha256=summary["sha256"]["mapped.v"], edits=edits)
        check_plan(plan, summary, graphs[CORNERS[0]])
        corners = {n: estimate(graphs[n], edits, skew, summary["corners"][n]["pulse"]["min_period_ps"])
                   for n, skew in zip(CORNERS, args.skew_ps)}
        print(json.dumps(dict(stage="estimate", corners=corners,
                              data_delay_area_um2=delay_area(plan)), indent=2))
        if any(row["min_period_ps"] > row["max_period_ps"] for row in corners.values()):
            return 1
        with args.out.open("x") as stream:
            json.dump(plan, stream, indent=2)
            stream.write("\n")
        return 0
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
