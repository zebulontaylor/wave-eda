"""Balance K-wave branches with continuous delay, then pick physical chains."""

from graphlib import TopologicalSorter
from itertools import product
import warnings

from balance.graph import EDGES
from balance.mixed import branches, SITES
from balance.physical import PREFIX

CELLS = ("dlygate4sd3_1", "clkdlybuf4s25_1", "clkdlybuf4s15_1", "buf_1")
# Approximate loaded TT stages, in ps. The first proposal used lighter
# receiver loads. Feedback from its route raised the internal buffer cost.
RECEIVER = ((536, 545), (244, 239), (170, 170), (81, 85))
LOADED = ((540, 550), (249, 244), (182, 180), (96, 94))


def continuous(graph, cycles, period=None, *, margin=0, pulse_margin=0, stage=0, maximize_margin=False):
    """Minimize the period, or the sum of per-load delays at a fixed period.

    The same ideal delay shifts both polarities at one sink. Each arc keeps
    its own source polarity and the existing extracted wire and cell delay.
    Return the period or the optimized margin and the load-delay assignment.
    This relaxation has no placement, quantization or new load model.
    """
    from scipy.optimize import linprog, OptimizeWarning
    from scipy.sparse import coo_matrix

    if (type(cycles) is not int or cycles < 2 or min(margin, pulse_margin, stage) < 0
            or (period is not None and period <= 0)):
        raise ValueError("expected K >= 2, positive period and nonnegative margins")
    rows, cols, values, limits, costs, rhs = [], [], [], [], [], []

    def variable(low=0, high=None, cost=0):
        costs.append(cost)
        limits.append((low, high))
        return len(costs) - 1

    def constrain(terms, upper):
        for index, weight in terms:
            rows.append(len(rhs))
            cols.append(index)
            values.append(weight)
        rhs.append(upper)

    if maximize_margin:
        if period is None or margin or pulse_margin:
            raise ValueError("maximizing margin requires one fixed period and no margin overrides")
        t = variable(-1000, 1000, -1)
    else:
        t = variable(period or 0, period, int(period is None))
    early, late = {}, {}
    for v, (lo, hi) in graph.launch.items():
        early[v], late[v] = variable(lo, lo), variable(hi, hi)
    for v in graph.inputs:
        early[v], late[v] = variable(), variable()

    for v, (latency, setup, hold) in graph.endpoints.items():
        reserve = margin + graph.uncertainty
        if maximize_margin:
            constrain([(late[v], 1), (t, 1)], cycles * period + latency - setup - reserve)
            constrain([(early[v], -1), (t, 1)], -(cycles - 1) * period - latency - hold - reserve)
        else:
            constrain([(late[v], 1), (t, -cycles)], latency - setup - reserve)
            constrain([(t, cycles - 1), (early[v], -1)], -latency - hold - reserve)

    launch_floor = 0
    quiet = {pin: max(stage, guard) for pin, guard in graph.guard.items()}
    pins = {}
    for sink, paths in branches(graph).items():
        pin = paths[0][1].source[0]
        if paths[0][0] not in graph.endpoints:
            cost = max(a.late for v, a in paths)
            if pin in quiet:
                quiet[pin] = max(quiet[pin], cost)
            else:
                # Scalar delays cannot narrow a launch output's spread.
                hi = max(graph.launch[pin, e][1] for e in EDGES)
                lo = min(graph.launch[pin, e][0] for e in EDGES)
                launch_floor = max(launch_floor, hi - lo + cost + graph.uncertainty)
        key = pins[sink] = variable(cost=1e-6 if maximize_margin else 0)
        if not maximize_margin:
            # Keep a separate cost column for each load so ties are broken
            # consistently with the original period sweep.
            cost = variable(cost=int(period is not None))
            constrain([(cost, -1), (key, 1)], 0)
        for v, arc in paths:
            constrain([(early[v], 1), (early[arc.source], -1), (key, -1)], arc.early)
            constrain([(late[arc.source], 1), (late[v], -1), (key, 1)], -arc.late)

    for pin, guard in quiet.items():
        first = variable()
        for edge in EDGES:
            constrain([(first, 1), (early[pin, edge], -1)], 0)
            if maximize_margin:
                constrain([(late[pin, edge], 1), (first, -1), (t, 1)],
                          period - guard - graph.uncertainty)
            else:
                constrain([(late[pin, edge], 1), (first, -1), (t, -1)],
                          -guard - pulse_margin - graph.uncertainty)

    if period is None:
        limits[t] = launch_floor, None
    elif launch_floor + pulse_margin > period:
        raise ValueError("launch pulse margin exceeds the target period")

    matrix = coo_matrix((values, (rows, cols)), shape=(len(rhs), len(costs))).tocsr()
    with warnings.catch_warnings():
        # SciPy forwards the thread count to HiGHS.
        warnings.filterwarnings("ignore", "Unrecognized options.*threads", OptimizeWarning)
        res = linprog(costs, A_ub=matrix, b_ub=rhs, bounds=limits, method="highs",
                      options={"threads": 1})
    if not res.success:
        raise ValueError(f"continuous K={cycles} search failed: {res.message}")
    # Launch spread is independent of branch shifts. Apply its fixed cap
    # after fitting internal and receiver margins to avoid a degenerate tie.
    value = min(res.x[t], period - launch_floor) if maximize_margin else res.x[t]
    return value, {s: res.x[i] for s, i in pins.items() if res.x[i] > 1e-4}


def proposals(rates, limits):
    for counts in product(*(range(limit + 1) for limit in limits)):
        cost = sum(SITES[cell] * n for cell, n in zip(CELLS, counts))
        rise, fall = (sum(n * rate[e] for rate, n in zip(rates, counts)) for e in (0, 1))
        yield rise, fall, cost, counts


def edits(by_sink):
    return [dict(sink=sink, cell=PREFIX + cell, count=int(n))
            for sink, counts in sorted(by_sink.items())
            for cell, n in zip(CELLS, counts) if n]


def nearest(delays):
    """Initial experiment with per-load rounding and a 20 ps area tie band."""
    options = list(proposals(RECEIVER, (13, 3, 2, 3)))

    def choose(target):
        return min(options, key=lambda r: max(20, abs(r[0] - target),
                                              abs(r[1] - target)) + r[2])[3]

    return edits({s: choose(t) for s, t in delays.items()})


def chain_floor(rise_span, fall_span, rates, counts):
    """Worst pending output before the next opposite input, over all stages."""
    import numpy as np

    peaks = []
    for (tr, tf), count in zip(rates, counts):
        # In a repeated segment the spread varies linearly with stage index.
        r = rise_span + tr + max(tr - tf, 0) * (count - 1)
        f = fall_span + tf + max(tf - tr, 0) * (count - 1)
        peaks.append(np.where(count > 0, np.maximum(r, f), 0))
        rise_span = rise_span + count * (tr - tf)
        fall_span = fall_span + count * (tf - tr)
    return np.maximum.reduce(peaks)


def quantize(graph, delays, period, reserve, *, calibrated=False):
    """Round in topological order and carry earlier rounding errors downstream."""
    import numpy as np

    if calibrated:
        from .local import STEADY
        rates, limits = STEADY, (8, 13, 5, 7)
    else:
        rates, limits = LOADED, (12, 21, 4, 3)
    options = np.array([(dr, df, area, *counts) for dr, df, area, counts
                        in proposals(rates, limits) if max(dr, df) <= period * 5])
    dr, df, area, *counts = options.T
    if calibrated:
        # Use a single first-stage surcharge during rounding. Final timing
        # checks use the measured surcharge for the chosen cell family.
        dr[dr > 0] += 30
        df[df > 0] += 23
    actual = dict(graph.launch)
    ideal = dict(graph.launch)
    choices = {}
    added = {}

    def choose(source, target):
        er, lr = actual[source, "rise"]
        ef, lf = actual[source, "fall"]
        lo_r, hi_r = ideal[source, "rise"]
        lo_f, hi_f = ideal[source, "fall"]
        error = np.maximum.reduce([dr - (hi_r + target - lr), df - (hi_f + target - lf),
                                   lo_r + target - er - dr, lo_f + target - ef - df])
        peak = chain_floor(lr - ef, lf - er, rates, counts)
        # Penalize lost quiet time twice as much as arrival error and break
        # near-ties by area. Recheck actual feasibility on every replica.
        miss = np.maximum(peak + reserve + graph.uncertainty - period, 0)
        area_weight, pulse_weight = (0.45, 4) if calibrated else (1.05, 2)
        return np.argmin(np.maximum(error, 12) + area_weight * area + pulse_weight * miss)

    order = TopologicalSorter({v: {a.source for a in arcs}
                               for v, arcs in graph.inputs.items()}).static_order()
    for v in order:
        if v in graph.launch:
            continue
        arcs = graph.inputs[v]
        for a in arcs:
            if a.sink in added:
                continue
            added[a.sink] = dict.fromkeys(EDGES, 0)
            if a.sink in delays:
                idx = choose(a.source[0], delays[a.sink])
                choices[a.sink] = options[idx, 3:]
                added[a.sink] = dict(rise=int(dr[idx]), fall=int(df[idx]))

        def arrivals(times, cost):
            return (min(times[a.source][0] + cost(a) + a.early for a in arcs),
                    max(times[a.source][1] + cost(a) + a.late for a in arcs))

        actual[v] = arrivals(actual, lambda a: added[a.sink][a.source[1]])
        ideal[v] = arrivals(ideal, lambda a: delays.get(a.sink, 0))
    return edits(choices)
