"""Propagate rise and fall on the mapped graph, including proposed delay cells."""

from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
import math

EDGES = ("rise", "fall")


@dataclass(frozen=True)
class Arc:
    source: tuple[str, str]  # driving output, transition
    sink: str                # the only input pin to be disconnected
    early: float             # existing wire plus cell arc in ps
    late: float


@dataclass
class Graph:
    name: str
    launch: dict
    inputs: dict
    guard: dict
    endpoints: dict
    uncertainty: int

    def edited(self, edits):
        """Split individual loads or a group of loads sharing a chain prefix."""
        drivers = {a.sink: a.source[0] for arcs in self.inputs.values() for a in arcs}
        inputs, guard = {}, dict(self.guard)
        for i, (loads, count, delay) in enumerate(edits):
            sinks = (loads,) if isinstance(loads, str) else loads
            source = drivers[sinks[0]]
            if any(drivers[sink] != source for sink in sinks):
                raise ValueError(f"cannot join unrelated nets at {sinks}")
            for j in range(count):
                inst = f"wp_delay_{i}_{j}"
                pin = inst + "/X"
                if pin in guard:
                    raise ValueError(f"existing delay instance {inst}")
                guard[pin] = max(self.guard.values())
                for e in EDGES:
                    inputs[pin, e] = [Arc((source, e), inst + "/A", delay[e], delay[e])]
                source = pin
            for sink in sinks:
                drivers[sink] = source
        for v, arcs in self.inputs.items():
            inputs[v] = [replace(a, source=(drivers[a.sink], a.source[1])) for a in arcs]
        return replace(self, inputs=inputs, guard=guard)

    def arrivals(self, edits):
        """Recompute extrema after every edit. Different inputs can now dominate."""
        if edits:
            return self.edited(edits).arrivals([])
        order = TopologicalSorter({v: {a.source for a in arcs}
                                   for v, arcs in self.inputs.items()}).static_order()
        times = dict(self.launch)
        for v in order:
            if v in times:
                continue
            values = []
            for a in self.inputs[v]:
                lo, hi = times[a.source]
                values.append((lo + a.early, hi + a.late))
            times[v] = min(t[0] for t in values), max(t[1] for t in values)
        return times

    def estimate(self, edits):
        """Use the solver's signed requirements and conservative ps rounding."""
        if edits:
            return self.edited(edits).estimate([])
        times = self.arrivals([])
        endpoints, internal = [], []
        for (pin, edge), (latency, setup, hold) in self.endpoints.items():
            lo, hi = times[pin, edge]
            endpoints.append(dict(name=f"{pin}:{edge}", early_ps=math.floor(lo - latency),
                                  late_ps=math.ceil(hi - latency), setup_ps=setup, hold_ps=hold))
        for pin, margin in sorted(self.guard.items()):
            rows = [times[pin, edge] for edge in EDGES]
            internal.append(dict(name=pin, early_ps=math.floor(min(lo for lo, _ in rows)),
                                 late_ps=math.ceil(max(hi for _, hi in rows)), guard_ps=margin))
        return dict(name=self.name, endpoints=endpoints, internal=internal)


def distances(graph):
    """Number of gates from each editable load pin to the nearest capture."""
    distance = {}
    active = {pin for pin, _ in graph.endpoints}
    level = 0
    while active:
        next_layer = set()
        for pin in active:
            for edge in EDGES:
                for arc in graph.inputs.get((pin, edge), ()):
                    if arc.sink not in distance:
                        distance[arc.sink] = level
                        next_layer.add(arc.source[0])
        level += 1
        active = next_layer
    return distance


def optimize(graphs, targets, delays, max_count=16, time_limit=20, depth=None):
    """Choose one physical edit set for all requested (period, slack) pairs."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    ref = graphs[next(iter(targets))]
    drivers = {a.sink: a.source[0] for arcs in ref.inputs.values() for a in arcs}
    # Only disconnect inputs within the selected distance of a receiver.
    # Every arc is still timed, including loads that cannot be edited.
    distance = distances(ref)
    sinks = sorted(s for s, d in distance.items() if depth is None or d <= depth)
    variables = {s: i for i, s in enumerate(sinks)}
    bounds = [(0, max_count) for _ in sinks]
    columns, rows, data, rhs = [], [], [], []

    def constrain(terms, limit):
        for key, weight in terms:
            if not isinstance(key, str) or key in variables:
                columns.append(variables[key])
                rows.append(len(rhs))
                data.append(weight)
        rhs.append(limit)

    for name, (period, slack) in targets.items():
        graph = graphs[name]
        delay = delays[name]
        for v in sorted(graph.inputs | graph.launch):
            for k in (0, 1):
                variables[v, k] = len(bounds)
                if v in graph.launch:
                    t = graph.launch[v][k]
                    bounds.append((t, t))
                elif v in graph.endpoints:
                    latency, setup, hold = graph.endpoints[v]
                    low = period + hold + slack + graph.uncertainty + latency
                    high = 2 * period - setup - slack - graph.uncertainty + latency
                    bounds.append((low, high))
                else:
                    bounds.append((0, np.inf))

        for v, arcs in sorted(graph.inputs.items()):
            for a in arcs:
                dt = delay[a.source[1]]
                # Early is no later than any incoming path, late no earlier.
                for k, sign, duration in ((0, 1, a.early), (1, -1, a.late)):
                    constrain([((v, k), sign), ((a.source, k), -sign),
                               (a.sink, -sign * dt)], sign * duration)

        def separation(pin, guard, sink=None):
            for e in EDGES:
                for l in EDGES:
                    terms = [(((pin, l), 1), 1), (((pin, e), 0), -1)]
                    if sink is not None:
                        # With a repeated cell the excess spread is linear in the
                        # stage index. Checking both ends covers every new stage.
                        if delay[l] <= delay[e]:
                            continue
                        terms.append((sink, delay[l] - delay[e]))
                    constrain(terms, period - guard - graph.uncertainty - slack - 2)

        for pin, guard in sorted(graph.guard.items()):
            separation(pin, guard)
        for sink in sinks:
            separation(drivers[sink], max(graph.guard.values()), sink)

    mat = coo_matrix((data, (rows, columns)), shape=(len(rhs), len(bounds))).tocsc()
    obj = np.zeros(len(bounds))
    obj[:len(sinks)] = 1
    result = milp(obj, integrality=obj, bounds=Bounds(*zip(*bounds)),
                  constraints=LinearConstraint(mat, -np.inf, rhs),
                  options=dict(time_limit=time_limit, mip_rel_gap=0.03))
    if result.x is None:
        raise ValueError(f"no repair found: {result.message}")
    counts = {s: round(n) for s, n in zip(sinks, result.x) if round(n)}
    # An incumbent obtained at the time limit is useful only after checking
    # all extrema from the integer counts independently of the LP variables.
    from timing.window import solve
    for name, (period, slack) in targets.items():
        g = graphs[name]
        edits = [(s, n, delays[name]) for s, n in counts.items()]
        bounds = dict(corners=[g.estimate(edits)], uncertainty_ps=g.uncertainty)
        result = solve(bounds, 2, period_ps=period)
        if min(row["slack_ps"] for row in result["checks"].values()) < slack:
            raise ValueError(f"{name}: retiming did not reproduce target slack")
    return counts
