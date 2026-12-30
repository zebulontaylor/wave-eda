"""Minimize inserted SKY130 HD area across several discrete clock settings."""

from collections import defaultdict
import math

from .graph import EDGES, distances
from .physical import PREFIX

# SKY130 HD Liberty areas are integer multiples of one 0.46 × 2.72 µm site.
SITE_UM2 = 1.2512
SITES = {
    "buf_1": 3,
    "dlygate4sd3_1": 8,
    "clkdlybuf4s15_1": 8,
    "clkdlybuf4s25_1": 8,
    "clkdlybuf4s50_1": 8,
    "clkdlybuf4s50_2": 9,
}
DEFAULT_CELLS = ("dlygate4sd3_1", "clkdlybuf4s25_1", "buf_1")


def delay_area(plan):
    sites = sum(SITES[e["cell"].removeprefix(PREFIX)] * e["count"]
                for e in plan["edits"] if "resize" not in e)
    return round(sites * SITE_UM2, 4)


def branches(graph):
    """Group each sink's arcs, including both directions at a non-unate gate."""
    paths = defaultdict(list)
    for node, arcs in graph.inputs.items():
        for arc in arcs:
            paths[arc.sink].append((node, arc))
    return paths


def pulse_bound(graph):
    """Conservative full-graph check for pending events at each consumer."""
    times = graph.arrivals([])
    thresholds = []
    for sink, rows in branches(graph).items():
        if rows[0][0] in graph.endpoints:
            continue
        source = rows[0][1].source[0]
        if sink.startswith("wp_delay_"):
            # A noninverting stage can lose its pending output on the
            # next opposite edge. Use that edge's specific delay.
            for _, arc in rows:
                other = "fall" if arc.source[1] == "rise" else "rise"
                pending = times[arc.source][1] + arc.late
                thresholds.append((pending - times[source, other][0], sink))
        else:
            early = min(times[source, e][0] for e in EDGES)
            late = max(times[source, e][1] for e in EDGES)
            thresholds.append((late - early + max(a.late for _, a in rows), sink))
    maximum, sink = max(thresholds)
    return dict(min_period_ps=math.floor(maximum) + graph.uncertainty + 1, sink=sink)


def _corner(model, graph, target, delays, counts, active, sinks):
    """Constrain each corner independently with the same physical cell counts."""
    period, slack = target
    guard = max(graph.guard.values())
    margin = graph.uncertainty + slack
    # Load and slew changes affect the pulse width as well as the next cell's
    # delay. Reserve the planning slack on both sides of this comparison.
    pulse_limit = period - graph.uncertainty - max(1, 2 * slack)
    early, late = {}, {}
    paths = branches(graph)
    cells = list(delays)
    for v, (lo, hi) in sorted(graph.arrivals([]).items()):
        if v in graph.launch:
            early[v], late[v] = math.floor(lo), math.ceil(hi)
            continue
        early[v] = model.new_int_var(0, 3 * period, "")
        late[v] = model.new_int_var(math.ceil(hi), 3 * period, "")
        if v in graph.endpoints:
            latency, setup, hold = graph.endpoints[v]
            model.add(early[v] >= math.ceil(period + latency + hold + margin))
            model.add(late[v] <= math.floor(2 * period + latency - setup - margin))
    for pin, minimum in sorted(graph.guard.items()):
        for e in EDGES:
            for l in EDGES:
                model.add(late[pin, l] - early[pin, e] <= period - margin - minimum)

    for sink, rows in sorted(paths.items()):
        pin = rows[0][1].source[0]
        cumulative = dict.fromkeys(EDGES, 0)
        if sink in sinks:
            for cell in cells:
                dt = delays[cell]
                count = counts[sink, cell]
                # At a repeated segment, the worst late-output to next-input
                # interval occurs at its first or last stage.
                for e, l in (EDGES, reversed(EDGES)):
                    spread = late[pin, l] + cumulative[l] - early[pin, e] - cumulative[e]
                    extra = dt[l] + (count - 1) * max(0, dt[l] - dt[e])
                    model.add(spread + extra <= pulse_limit - guard).only_enforce_if(active[sink, cell])
                for e in EDGES:
                    cumulative[e] += dt[e] * count
                for e in EDGES:
                    for l in EDGES:
                        spread = late[pin, l] + cumulative[l] - early[pin, e] - cumulative[e]
                        model.add(spread <= period - margin - guard)
        for v, arc in rows:
            step = cumulative[arc.source[1]]
            model.add(early[v] <= early[arc.source] + math.floor(arc.early) + step)
            model.add(late[v] >= late[arc.source] + math.ceil(arc.late) + step)
        if rows[0][0] not in graph.endpoints:
            cost = max(math.ceil(a.late) for _, a in rows)
            for e in EDGES:
                for l in EDGES:
                    spread = late[pin, l] + cumulative[l] - early[pin, e] - cumulative[e]
                    model.add(spread + cost <= pulse_limit)


def mixed(graphs, targets, delays, depth=None, candidates=None, area_limit=None, time_limit=20):
    """Find a joint CP-SAT solution with ordered delay segments at each load."""
    from ortools.sat.python import cp_model

    if area_limit is not None and (not math.isfinite(area_limit) or area_limit <= 0):
        raise ValueError("expected a finite, positive delay-cell area limit")
    model = cp_model.CpModel()
    distance = distances(graphs[next(iter(targets))])
    sinks = {s for s, d in distance.items() if (depth is None or d <= depth)
             and (candidates is None or s in candidates)}
    if not sinks:
        raise ValueError("no editable loads in candidate set")
    counts, active = {}, {}
    for cell in delays:
        for sink in sorted(sinks):
            key = sink, cell
            counts[key] = model.new_int_var(0, 5 if cell == "buf_1" else 12, "")
            active[key] = model.new_bool_var("")
            model.add(counts[key] >= 1).only_enforce_if(active[key])
            model.add(counts[key] == 0).only_enforce_if(~active[key])
    for name, target in targets.items():
        steps = {cell: table[name] for cell, table in delays.items()}
        _corner(model, graphs[name], target, steps, counts, active, sinks)
    sites = sum(SITES[cell] * count for (_, cell), count in counts.items())
    if area_limit is not None:
        model.add(sites <= math.floor(area_limit / SITE_UM2 + 1e-9))
    model.minimize(sites)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 4
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.relative_gap_limit = 0.015
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError(f"no mixed repair found: {solver.status_name(status)}")
    edits = [dict(sink=s, count=solver.value(counts[s, cell]), cell=PREFIX + cell)
             for s in sorted(sinks) for cell in delays if solver.value(counts[s, cell])]
    return edits
