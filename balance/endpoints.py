"""Reduce the area of receiver chains in a single-corner greedy plan."""

import math

from .graph import EDGES
from .greedy import _chain_span
from .mixed import SITES
from .physical import PREFIX


def compact(graphs, targets, plan, delay, quiet_ps):
    """Replace independent capture-D chains when a smaller chain fits.

    The extra quiet time applies to replacements only. Keep the original
    chain if a slower cell could filter the approaching wave.
    """
    name, (period, slack) = next(iter(targets.items()))
    graph = graphs[name]
    endpoints = {p for p, _ in graph.endpoints}
    upstream = [(e["sink"], e["count"], delay(e["cell"], name)) for e in plan["edits"]
                if e["sink"] not in endpoints]
    times = graph.arrivals(upstream)
    margin = graph.uncertainty + slack
    reserve = graph.uncertainty + max(graph.guard.values()) + max(quiet_ps, slack)
    edits = []
    for edit in plan["edits"]:
        pin = edit["sink"]
        if pin not in endpoints:
            edits.append(edit)
            continue

        original = edit["cell"].removeprefix(PREFIX)
        best = (SITES[original] * edit["count"], original, edit["count"])
        driver = graph.inputs[pin, "rise"][0].source[0]
        for cell in ("clkdlybuf4s50_1", "clkdlybuf4s50_2", "dlygate4sd3_1"):
            dt = delay(cell, name)
            count, budget = 1, math.inf
            for edge in EDGES:
                lo, hi = times[pin, edge]
                latency, setup, hold = graph.endpoints[pin, edge]
                earliest = period + latency + hold + margin
                latest = 2 * period + latency - setup - margin
                count = max(count, math.ceil((earliest - lo) / dt[edge]))
                budget = min(budget, math.floor((latest - hi) / dt[edge]))
            if count > budget or SITES[cell] * count >= best[0]:
                continue
            # Receiver arrivals include the existing wire. Pulse propagation
            # starts at the driver and must cover both transition directions.
            required = max(math.ceil(times[driver, l][1] + _chain_span(dt, count, e, l))
                           - math.floor(times[driver, e][0]) for e in EDGES for l in EDGES)
            if required + reserve <= period:
                best = (SITES[cell] * count, cell, count)
        _, cell, count = best
        edits.append(dict(sink=pin, cell=PREFIX + cell, count=count))
    return dict(plan, edits=edits)
