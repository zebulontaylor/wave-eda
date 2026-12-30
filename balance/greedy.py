"""Propagate two-cycle arrival requirements backward through one cell corner."""

from collections import defaultdict
from graphlib import TopologicalSorter
import math

from timing.window import solve
from .graph import EDGES, distances


def _chain_span(delay, count, early, late):
    # At stage j, compare this wave's latest output with the next wave's
    # earliest input. The excess grows linearly if the late edge is slower.
    return delay[late] + (count - 1) * max(0, delay[late] - delay[early])


def greedy(graphs, targets, delays, depth=None):
    """Spend available setup slack at each load, passing unmet hold needs upstream.

    Each choice uses the original routed arrivals. Later edits to shared paths
    can change those extrema, so retime the finished plan before accepting it.
    """
    if len(targets) != 1:
        raise ValueError("greedy planning needs exactly one target corner")
    name, (period, slack) = next(iter(targets.items()))
    graph, delay = graphs[name], delays[name]
    distance = distances(graph)
    arrivals = graph.arrivals([])
    margin = graph.uncertainty + slack
    guard = max(graph.guard.values())
    lower = defaultdict(lambda: -math.inf)
    upper = defaultdict(lambda: math.inf)
    for node, (latency, setup, hold) in graph.endpoints.items():
        lower[node] = latency + period + hold + margin
        upper[node] = latency + 2 * period - setup - margin

    predecessors = defaultdict(set)
    drivers = {}
    loads = defaultdict(list)
    for (pin, edge), arcs in graph.inputs.items():
        for arc in arcs:
            predecessors[pin].add(arc.source[0])
            drivers[arc.sink] = arc.source[0]
            loads[arc.sink].append(((pin, edge), arc))
    order = list(TopologicalSorter({p: sorted(predecessors[p])
                                    for p in sorted(predecessors)}).static_order())
    # A single physical input can feed multiple outputs. Wait for the last
    # downstream requirement before choosing one count for all its arcs.
    position = {pin: i for i, pin in enumerate(order)}
    pending = defaultdict(list)
    for sink, paths in sorted(loads.items()):
        last_pin = min((node[0] for node, _ in paths), key=position.get)
        pending[last_pin].append(sink)

    counts = {}
    for pin in reversed(order):
        if pin in graph.guard:
            latest = max(arrivals[pin, e][1] for e in EDGES)
            # Round early down and late up in the integer-ps timing check.
            limit = latest + graph.guard[pin] + margin + 2 - period
            for e in EDGES:
                lower[pin, e] = max(lower[pin, e], limit)
        for sink in pending[pin]:
            need, budget = 0, math.inf
            for node, arc in loads[sink]:
                lo, hi = arrivals[arc.source]
                step = delay[arc.source[1]]
                need = max(need, (lower[node] - arc.early - lo) / step)
                budget = min(budget, (upper[node] - arc.late - hi) / step)
            count = 0
            if sink in distance and (depth is None or distance[sink] <= depth):
                count = max(0, math.floor(min(math.ceil(need), budget)))
            if count:
                counts[sink] = count
                src = drivers[sink]
                for e in EDGES:
                    for l in EDGES:
                        last = arrivals[src, l][1] + _chain_span(delay, count, e, l)
                        limit = last + guard + margin + 2 - period
                        lower[src, e] = max(lower[src, e], limit)
            for node, arc in loads[sink]:
                dt = count * delay[arc.source[1]]
                lower[arc.source] = max(lower[arc.source], lower[node] - arc.early - dt)
                upper[arc.source] = min(upper[arc.source], upper[node] - arc.late - dt)

    edits = [(s, n, delay) for s, n in counts.items()]
    bounds = dict(corners=[graph.estimate(edits)], uncertainty_ps=graph.uncertainty)
    result = solve(bounds, 2, period_ps=period)
    for check, row in result["checks"].items():
        if row["slack_ps"] < slack:
            raise ValueError(f"{name}: greedy repair misses {check} at {row['node']}")

    # The regular internal check compares successive outputs. Also require
    # each added cell to settle before the next input can cancel its event.
    final = graph.arrivals(edits)
    for sink, count in counts.items():
        src = drivers[sink]
        for e in EDGES:
            for l in EDGES:
                last = final[src, l][1] + _chain_span(delay, count, e, l)
                next_input = period + math.floor(final[src, e][0])
                if math.ceil(last) + guard + graph.uncertainty > next_input:
                    raise ValueError(f"{name}: greedy delay chain can lose a pulse at {sink}")
    return counts
