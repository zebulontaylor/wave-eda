"""Choose common receiver chains at TT, FF and SS under bounded data variation."""

from dataclasses import dataclass, replace
from itertools import groupby, product
import math

from balance.__main__ import loads
from balance.graph import EDGES
from balance.mixed import branches, SITES
from balance.physical import CORNERS, PREFIX
from variation.bounds import available

# Receiver-stage rise/fall estimates in ps include a wire allowance for
# the measured compact-tile receiver loads.
STAGES = {
    "buf_1": ((81, 85), (53, 55), (295, 320)),
    "clkdlybuf4s25_1": ((244, 239), (159, 156), (876, 858)),
    "clkdlybuf4s50_1": ((465, 414), (310, 273), (1715, 1462)),
    "dlygate4sd3_1": ((536, 545), (372, 359), (1940, 2105)),
}
GROUPS = ("d00", "d01", "d10", "d11")
EARLY, LATE = 0.95, 1.05


@dataclass(frozen=True)
class Arrival:
    early: float
    late: float
    capture: float
    setup: int
    hold: int


def chains():
    """All chains through six stages, with up to three stages in a second family."""
    return sorted({(a,) * i + (b,) * j for a, b in product(STAGES, repeat=2)
                   for i in range(7) for j in range(4) if i + j <= 6})


def separate(plan, endpoints):
    """Keep upstream edits and identify only the delay outputs being removed."""
    keep, removed = [], set()
    for index, e in enumerate(plan["edits"]):
        if "resize" in e or not endpoints.intersection(loads(e)):
            keep.append(e)
            continue
        if len(loads(e)) != 1:
            raise ValueError("receiver delays must be private to each capture pin")
        removed.update(f"wp_delay_{index}_{j}/X" for j in range(e["count"]))
    return keep, removed


def clock_floor(path, graph):
    """Use a common time origin just before the earliest clock insertion."""
    clocks = {}
    for line in path.read_text().splitlines()[1:]:
        pin, early, late = line.split()
        value = float(early) * 1000
        if pin in clocks or early != late or not math.isfinite(value) or value <= 0:
            raise ValueError(f"invalid clock delay at {pin}")
        clocks[pin] = value
    if set(clocks) != {p[:-1] + "CLK" for p, edge in graph.launch | graph.endpoints}:
        raise ValueError("clock pins differ from launch and capture registers")
    for (pin, _), (latency, _, _) in graph.endpoints.items():
        if abs(clocks[pin[:-1] + "CLK"] - latency) > 0.05:
            raise ValueError(f"inconsistent capture latency at {pin}")
    return math.floor(min(clocks.values())) - 1


def snapshot(graph, removed, floor, shift):
    """Trace each receiver through its old padding to the last retained output."""
    times = graph.arrivals([])
    visited = set()
    sources = {}
    for (pin, edge), (latency, setup, hold) in graph.endpoints.items():
        src, = graph.inputs[pin, edge]
        while src.source[0] in removed:
            visited.add(src.source[0])
            src, = graph.inputs[src.source]
        if src.source[1] != edge:
            raise ValueError(f"unexpected inversion in receiver chain at {pin}")
        lo, hi = times[src.source]
        sources[pin, edge] = Arrival(lo - floor + shift, hi - floor + shift,
                                     latency - floor, setup, hold)
    if visited != removed:
        raise ValueError("unused receiver delays in the seed plan")
    return sources


def retained(graph, removed, floor, shift, budget):
    """Screen retained stages using the seed's measured arcs and estimated skew."""
    times = graph.arrivals([])
    early = {v: (lo - floor + shift) * EARLY for v, (lo, _) in times.items()}
    late = {v: (hi - floor + shift) * LATE for v, (_, hi) in times.items()}
    separation = budget["internal"] - graph.uncertainty
    quiet = budget["directional"] - graph.uncertainty
    result = {"internal": math.inf, "directional": math.inf}
    for pin, guard in graph.guard.items():
        if pin in removed:
            continue
        spread = max(late[pin, e] for e in EDGES) - min(early[pin, e] for e in EDGES)
        result["internal"] = min(result["internal"], separation - spread - guard)
    for sink, rows in branches(graph).items():
        dst = rows[0][0]
        if dst in graph.endpoints or dst[0] in removed:
            continue
        source = rows[0][1].source[0]
        if source in removed:
            raise ValueError(f"receiver delay drives a retained gate at {sink}")
        if sink.startswith("wp_delay_"):
            bound = max(late[a.source] + LATE * a.late - early[source, edge]
                        for _, a in rows for edge in EDGES if edge != a.source[1])
        else:
            spread = max(late[source, e] for e in EDGES) - min(early[source, e] for e in EDGES)
            bound = spread + LATE * max(a.late for _, a in rows)
        result["directional"] = min(result["directional"], quiet - bound)
    return result


def margins(chain, corner, pair, budget, guard, uncertainty):
    """Return guarded ps slacks for one candidate, one receiver and one corner."""
    separation = budget["internal"] - uncertainty
    quiet = budget["directional"] - uncertainty
    pulse = internal = math.inf
    for cell in chain:
        dt = STAGES[cell][corner]
        # The earliest opposite input can cancel the pending output. Check
        # against the input before carrying the chain forward to the next stage.
        for i in (0, 1):
            pending = (pair[i].late + dt[i]) * LATE
            pulse = min(pulse, quiet - pending + pair[1 - i].early * EARLY)
        pair = tuple(replace(v, early=v.early + d, late=v.late + d) for v, d in zip(pair, dt))
        spread = max(v.late for v in pair) * LATE - min(v.early for v in pair) * EARLY
        internal = min(internal, separation - spread - guard)
    setup = min(budget["setup"] - uncertainty + v.capture - v.late * LATE - v.setup for v in pair)
    hold = min(budget["hold"] - uncertainty + v.early * EARLY - v.capture - v.hold for v in pair)
    return dict(setup=setup, hold=hold, internal=internal, directional=pulse)


def choose(periods, reserve, options):
    """Prefer low area after meeting the requested reserve in every replica."""
    def key(option):
        cells, rows = option
        # Normalize to the SS period and discount the slack on pulse
        # checks, which depend on the exact slew and wire delay after routing.
        worst = min(slack * periods[-1] / period * (.82 if kind == "directional" else 1)
                    for row, period in zip(rows, periods) for kind, slack in row.items())
        return -min(worst, reserve), sum(SITES[c] for c in cells), -worst
    return min(options, key=key)


def plan_chains(seed, graphs, floors, pulse_floors, periods, shifts, reserve):
    endpoints = {p for p, edge in graphs[CORNERS[0]].endpoints}
    if any(p[:3] not in GROUPS for p in endpoints):
        raise ValueError("expected d00, d01, d10 and d11 tile receivers")
    edits, removed = separate(seed, endpoints)
    starts, budgets, score = [], [], []
    for name, period, shift in zip(CORNERS, periods, shifts):
        g = graphs[name]
        if endpoints != {p for p, edge in g.endpoints}:
            raise ValueError(f"receiver set changed at {name}")
        budget = {k: v / 1000 for k, v in available(period, 2).items()}
        starts.append(snapshot(g, removed, floors[name], shift))
        budgets.append(budget)
        current = retained(g, removed, floors[name], shift, budget)
        current["pulse"] = budget["pulse"] - pulse_floors[name]
        score.append(current)

    guards = {n: max(graphs[n].guard.values()) for n in CORNERS}

    def evaluate(chain, copies):
        rows = []
        for i, name in enumerate(CORNERS):
            g = graphs[name]
            checks = [margins(chain, i, tuple(starts[i][pin, edge] for edge in EDGES),
                              budgets[i], guards[name], g.uncertainty) for pin in copies]
            rows.append({k: min(row[k] for row in checks) for k in checks[0]})
        return chain, rows

    candidates = chains()
    for suffix in sorted({pin[3:] for pin in endpoints}):
        copies = [prefix + suffix for prefix in GROUPS]
        if not endpoints.issuperset(copies):
            raise ValueError(f"missing replica for {suffix}")
        chain, rows = choose(periods, reserve, (evaluate(c, copies) for c in candidates))
        for result, new in zip(score, rows):
            for kind, slack in new.items():
                result[kind] = min(slack, result.get(kind, math.inf))
        for pin in copies:
            for cell, segment in groupby(chain):
                edits.append(dict(sink=pin, cell=PREFIX + cell, count=len(list(segment))))
    return dict(seed, edits=edits), score
