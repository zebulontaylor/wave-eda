"""Rescreen a routed tile with static, spatially correlated cell delays."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from graphlib import TopologicalSorter
from itertools import product
import json
import math
import os
from pathlib import Path
import re
from statistics import median

from balance import physical
from balance.graph import EDGES
from calibration.divider import error

try:
    import numpy as np
except ImportError:
    np = None  # Inspect the results and test the clock choices without NumPy.

GRID = range(100, 25601, 100)
FINE_GRID = range(50, GRID.stop, 50)
JITTER_PS, DRIFT_PPM = 5, 1000
SITES = [(0.5, 0.5), *product((0.25, 0.75), repeat=2)]
LENGTH_UM, MONITOR_STAGES = 50, 21
# Standard deviation of common, regional and independent terms.
CASES = {"common": (.05, 0, 0), "independent": (0, 0, .05),
         "regional": (0, .05, 0), "mixed": (.05, .02, .02)}


def instance(pin):
    return pin.split("/")[0]


def placements(path, top, die_um, cells):
    """Read OpenROAD's lower-left placement coordinates in µm."""
    text = path.read_text()
    scale = re.search(r"UNITS DISTANCE MICRONS (\d+) ;", text)
    if not scale or int(scale[1]) <= 0:
        raise ValueError("missing or invalid DEF distance units")
    units = int(scale[1])
    side = units * die_um
    if f"DESIGN {top} ;" not in text or f"DIEAREA ( 0 0 ) ( {side} {side} ) ;" not in text:
        raise ValueError("DEF and trial describe different dies")
    found = {}
    for name, x, y in re.findall(r"^\s*- (\S+) [^;]*?\+ (?:PLACED|FIXED) \( (\d+) (\d+) \)", text, re.M):
        if name not in cells:
            continue
        if name in found or max(int(x), int(y)) >= side:
            raise ValueError(f"invalid placement for {name}")
        found[name] = int(x) / units, int(y) / units
    if found.keys() != cells:
        raise ValueError(f"missing placements for {cells - found.keys()}")
    return found


def weights(xy, die_um):
    """A common set of Gaussian basis functions with unit variance at every point."""
    axis = np.arange(0, die_um + LENGTH_UM, LENGTH_UM)
    knots = np.array(list(product(axis, repeat=2)))
    distances = xy[:, None, :] - knots
    basis = np.exp(-(distances ** 2).sum(axis=2) / LENGTH_UM ** 2)
    return basis / np.linalg.norm(basis, axis=1, keepdims=True)


def fields(positions, die_um, seed, samples):
    """One row per active instance, then five monitors. Columns are static dies."""
    names = sorted(positions)
    xy = np.array([positions[name] for name in names] + [(x * die_um, y * die_um) for x, y in SITES])
    basis = weights(xy, die_um)
    rng = np.random.default_rng(seed)
    common = rng.standard_normal(samples)
    regional = basis @ rng.standard_normal((basis.shape[1], samples))
    # Co-located monitor stages share the field, but have independent mismatch.
    mismatch = rng.standard_normal((len(xy), samples))
    mismatch[-len(SITES):] /= math.sqrt(MONITOR_STAGES)
    gradient = .05 * (2 * xy / die_um - 1)
    cases = {"nominal": np.zeros((len(xy), 1)),
             "gradient": np.column_stack((gradient, -gradient)),
             "step": np.where(xy[:, 1, None] > die_um / 2, -.05, [0, .05])}
    for name, (g, s, m) in CASES.items():
        cases[name] = g * common + s * regional + m * mismatch
    factors = 1 + np.column_stack(list(cases.values()))
    if not np.isfinite(factors).all() or factors.min() <= 0:
        raise ValueError("invalid cell delay multiplier")
    groups = {}
    start = 0
    for name, group in cases.items():
        groups[name] = range(start, start + group.shape[1])
        start += group.shape[1]
    return dict(zip(names, factors)), factors[len(names):].T, groups


def arc_tables(rows):
    """Recover wire and clock arcs kept implicit in the branch optimizer's graph."""
    wires, buffers, flop = {}, {}, {}
    for row in rows:
        src, dst, kind, e, l, disabled, early, late = row.split("\t")
        edge = {"^": "rise", "v": "fall"}[l]
        lo, hi = 1e12 * float(early), 1e12 * float(late)
        if kind == "wire":
            if disabled != "0" or e != l or (dst, edge) in wires or not math.isfinite(lo + hi):
                raise ValueError(f"invalid wire to {dst}")
            wires[dst, edge] = src, lo, hi
        elif kind == "combinational":
            if src.startswith("clkbuf_"):
                if e != l or lo != hi or (dst, edge) in buffers:
                    raise ValueError(f"expected a clock buffer at {dst}")
                buffers[dst, edge] = src, hi
        elif kind in ("setup", "hold", "Reg Clk to Q"):
            if e != "^" or (kind == "Reg Clk to Q" and lo != hi) or (kind, dst, edge) in flop:
                raise ValueError(f"unexpected sequential arc to {dst}")
            # Match paths.tsv. OpenSTA uses the min check for hold and max for setup.
            flop[kind, dst, edge] = lo if kind == "hold" else hi
    return wires, buffers, flop


def clock_deltas(flops, factors, wires, buffers):
    """Add changes to nominal leaf latencies. This keeps every wire delay fixed."""
    shifts = {}
    seen = set()
    for name in flops:
        for edge in EDGES:
            pin = name + "/CLK"
            path = set()
            delta = 0
            while pin != "clkbuf_0_clk/A":
                if pin in path:
                    raise ValueError("clock cycle")
                path.add(pin)
                driver, _, _ = wires[pin, edge]
                pin, delay = buffers[driver, edge]
                seen.add((driver, edge))
                delta = delta + delay * (factors[instance(driver)] - 1)
            shifts[name, edge] = delta
    if seen != buffers.keys():
        raise ValueError("clock buffer inventory differs from leaf paths")
    return shifts


def clock_floor(path, factors, shifts, uncertainty):
    worst = 0
    seen = set()
    for line in path.read_text().strip().splitlines()[3:]:
        pin, polarity, required, actual, _, _ = line.split()
        name = instance(pin)
        start, end = {"(high)": EDGES, "(low)": EDGES[::-1]}[polarity]
        if (name, start) in seen or pin != name + "/CLK":
            raise ValueError(f"bad clock pulse row at {pin}")
        seen.add((name, start))
        # At the routed 10 ns reference period the unskewed half-cycle is 5000 ps.
        skew = float(actual) * 1000 - 5000 + shifts[name, end] - shifts[name, start]
        worst = np.maximum(worst, float(required) * 1000 * factors[name] - skew)
    if seen != shifts.keys():
        raise ValueError("missing clock pulse checks")
    return np.ceil(2 * (worst + uncertainty))


def propagate(graph, wires, flop, shifts, factors):
    times = {}
    for (pin, edge), (lo, hi) in graph.launch.items():
        name = instance(pin)
        delta = shifts[name, "rise"] + flop["Reg Clk to Q", pin, edge] * (factors[name] - 1)
        times[pin, edge] = lo + delta, hi + delta

    order = TopologicalSorter({v: {a.source for a in arcs}
                               for v, arcs in graph.inputs.items()}).static_order()
    for key in order:
        if key in times:
            continue
        pin, _ = key
        factor = factors[instance(pin)]
        early, late = np.inf, -np.inf
        for arc in graph.inputs[key]:
            driver, wlo, whi = wires[arc.sink, arc.source[1]]
            if driver != arc.source[0]:
                raise ValueError(f"wire driver mismatch at {arc.sink}")
            # An input to a receiver is only wire. Its delay has no cell term.
            lo, hi = times[arc.source]
            early = np.minimum(early, lo + wlo + (arc.early - wlo) * factor)
            late = np.maximum(late, hi + whi + (arc.late - whi) * factor)
        times[key] = early, late
    return times


def pulse_floor(graph, wires, times, factors):
    """Require a positive quiet margin at every consumer of an internal output."""
    worst = 0
    for pin in graph.guard:
        arcs = [a for edge in EDGES for a in graph.inputs[pin, edge]]
        one_input = len({a.sink for a in arcs}) == 1
        for arc in arcs:
            source, prior = arc.source
            if source not in graph.guard:
                continue
            _, _, wlate = wires[arc.sink, prior]
            delay = (arc.late - wlate) * factors[instance(pin)]
            if one_input:
                following = "fall" if prior == "rise" else "rise"
                _, wearly, _ = wires[arc.sink, following]
                span = times[arc.source][1] + wlate - times[source, following][0] - wearly
            else:
                # Other inputs can change the winning arc and output polarity.
                er, lr = times[source, "rise"]
                ef, lf = times[source, "fall"]
                (_, wr, xr), (_, wf, xf) = [wires[arc.sink, e] for e in EDGES]
                span = np.ceil(np.maximum(lr, lf)) - np.floor(np.minimum(er, ef))
                span += max(xr, xf) - min(wr, wf)
            worst = np.maximum(worst, span + delay)
    return np.floor(worst) + 1 + graph.uncertainty


def endpoints(graph, times, shifts, flop, factors):
    u = graph.uncertainty
    names, setup, hold = [], [], []
    replay_setup, replay_hold = 0, np.inf
    for (pin, edge), (latency, su, h) in graph.endpoints.items():
        name = instance(pin)
        setup_req, hold_req = (flop[check, pin, edge] for check in ("setup", "hold"))
        if (math.ceil(setup_req), math.ceil(hold_req)) != (su, h):
            raise ValueError(f"STA check differs for {pin} {edge}")
        early, late = times[pin, edge]
        capture = latency + shifts[name, "rise"]
        su = np.ceil(setup_req * factors[name]) + u
        h = np.ceil(hold_req * factors[name]) + u
        late = np.ceil(late - capture)
        early = np.floor(early - capture)
        names.append(f"{pin}:{edge}")
        setup.append(late + su)
        hold.append(early - h)
        # The replay aperture clips a negative interval at the capture edge.
        replay_setup = np.maximum(replay_setup, late + np.maximum(su, 0))
        replay_hold = np.minimum(replay_hold, early - np.maximum(h, 0))
    names = np.array(names)
    limits = np.column_stack((names[np.argmax(setup, axis=0)], names[np.argmin(hold, axis=0)]))
    return (np.ceil(np.max(setup, axis=0) / 2), np.min(hold, axis=0),
            np.ceil(replay_setup / 2), replay_hold, limits)


def bounds(graph, tables, factors, pulse_report):
    wires, buffers, flop = tables
    flops = {instance(pin) for pin, _ in graph.launch.keys() | graph.endpoints.keys()}
    shifts = clock_deltas(flops, factors, wires, buffers)
    times = propagate(graph, wires, flop, shifts, factors)
    setup, hold, replay_setup, replay_hold, limits = endpoints(graph, times, shifts, flop, factors)
    internal = 0
    for pin, guard in graph.guard.items():
        er, lr = times[pin, "rise"]
        ef, lf = times[pin, "fall"]
        spread = np.ceil(np.maximum(lr, lf)) - np.floor(np.minimum(er, ef))
        internal = np.maximum(internal, spread + guard)
    u = graph.uncertainty
    periods = np.column_stack((setup, hold, internal + u, pulse_floor(graph, wires, times, factors),
                               clock_floor(pulse_report, factors, shifts, u)))
    return periods.astype(int), np.column_stack((replay_setup, replay_hold)).astype(int), limits


def guard(t):
    return error(t, JITTER_PS, DRIFT_PPM)


SHORT = [t - guard(t) for t in GRID]
LONG = [t + guard(t) for t in GRID]
PULSE = [t - 2 * guard(t // 2) for t in GRID]


@dataclass(frozen=True)
class Window:
    """Lower period bounds except for hold, the two-cycle upper bound, all in ps."""

    setup: int
    hold: int
    internal: int
    directional: int
    clock: int

    def lower(self):
        return max(self.setup, self.internal, self.directional)

    def width(self):
        return self.hold - max(self.lower(), self.clock)

    def codes(self, slowest=1., fastest=1.):
        start = max(bisect_left(SHORT, self.lower() * slowest),
                    bisect_left(PULSE, self.clock * slowest))
        stop = bisect_right(LONG, self.hold * fastest)
        return GRID[start:stop]

    def violations(self, period):
        short = period - guard(period)
        checks = dict(setup=short < self.setup, internal=short < self.internal,
                      directional=short < self.directional, hold=period + guard(period) > self.hold,
                      clock=period - 2 * guard(period // 2) < self.clock)
        return [name for name, bad in checks.items() if bad]


def select(nominal, preset, readings):
    """Controllers see the nominal limits and measured ratios only."""
    center, *quadrants = readings
    conservative = nominal.codes(max(quadrants), min(quadrants))

    def closest(ratio):
        return min(GRID, key=lambda t: abs(t - preset * ratio))

    return dict(preset=preset, center=closest(center), four_mean=closest(sum(quadrants) / 4),
                four_guard=conservative[(len(conservative) - 1) // 2] if conservative else None)


def characterize(windows, readings, preset):
    nominal = windows[0]
    rows = []
    for w, ratios in zip(windows, readings, strict=True):
        choices = select(nominal, preset, ratios)
        codes = w.codes()
        rows.append(dict(bounds_ps=vars(w), codes_ps=list(codes), selected_ps=choices,
                         failed_checks={k: w.violations(t) for k, t in choices.items() if t is not None}))
    return rows


def summarize(rows):
    summary = {}
    for mode in rows[0]["selected_ps"]:
        passed = rejected = missed = 0
        checks = Counter()
        for row in rows:
            if row["selected_ps"][mode] is None:
                rejected += 1
                missed += bool(row["codes_ps"])
            else:
                failures = row["failed_checks"][mode]
                passed += not failures
                checks.update(failures)
        summary[mode] = dict(pass_count=passed, failed=len(rows) - rejected - passed,
                             failed_checks=checks, rejected=rejected, rejected_with_code=missed)
    widths = sorted(Window(**row["bounds_ps"]).width() for row in rows)
    possible = sum(bool(row["codes_ps"]) for row in rows)
    empty = sum(w < 0 for w in widths)
    return dict(samples=len(rows), oracle_pass=possible, crossed_bounds=empty,
                no_guarded_code=len(rows) - possible - empty,
                width_ps=dict(min=widths[0], median=median(widths), max=widths[-1]),
                controllers=summary)


def analyze(build, top, periods, seed, samples):
    if np is None:
        raise ValueError("install NumPy for the variation sweep")
    route = build.resolve() / "route" / top
    trial = physical.read(route / "trial.json")
    graphs, data, summary = physical.load(build, top)
    hashes = {p: physical.digest(route / p) for p in ("trial.json", "routed.def")}
    hashes.update(summary["sha256"])
    for p in ("mapped.json", "plan.json"):
        if p in trial["sha256"]:
            hashes[p] = trial["sha256"][p]
    result = dict(layout=build.name, top=top, seed=seed, numpy=np.__version__, sha256=hashes,
                  tools=trial["tools"], router_seed=trial["or_seed"],
                  internal_guards_ps=sorted({v for g in graphs.values() for v in g.guard.values()}),
                  grid_step_ps=GRID.step, max_ps=GRID[-1], jitter_ps=JITTER_PS, drift_ppm=DRIFT_PPM,
                  uncertainty_ps=data["uncertainty_ps"], length_um=LENGTH_UM,
                  monitor_stages=MONITOR_STAGES, monitor_sites_fraction=SITES,
                  sigma_common_regional_independent=CASES, corners={})
    for name, period in zip(physical.CORNERS, periods, strict=True):
        g = graphs[name]
        lib = Path(os.environ["SKY130HD"]).resolve() / f"{physical.PREFIX}{name}.lib"
        tables = arc_tables(physical.arcs(route, top, lib))
        cells = {instance(p) for p, _ in g.inputs.keys() | g.launch.keys() | tables[1].keys()}
        if not result["corners"]:
            positions = placements(route / "routed.def", top, trial["die_um"], cells)
            factors, readings, groups = fields(positions, trial["die_um"], seed, samples)
            result.update(die_um=trial["die_um"], instances=len(positions), clock_buffers=len(tables[1]) // 2)
        if cells != positions.keys() or len(tables[1]) != 2 * trial["clock_buffers"]:
            raise ValueError(f"{name}: inconsistent cell or clock inventory")
        for report in ("pulse.rpt", "paths.tsv", "internal.tsv"):
            hashes[f"{name}/{report}"] = physical.digest(route / name / report)
        values, replay_bounds, limits = bounds(g, tables, factors, route / name / "pulse.rpt")
        windows = [Window(*map(int, row)) for row in values]
        nominal, ref = windows[0], trial["windows"][name]
        if (abs(max(nominal.setup, nominal.internal) - ref["data_floor_ps"]) > 1
                or abs(nominal.hold - ref["max_period_ps"]) > 1
                or nominal.clock != ref["pulse_floor_ps"]):
            raise ValueError(f"{name}: nominal timing differs from routed trial")
        rows = characterize(windows, readings.tolist(), period)
        fixed = ["nominal", "+x", "+y", "-x", "-y", "upper_fast", "split"]
        for i in range(len(fixed)):
            rows[i]["limiting_endpoints"] = {
                k: dict(pin=pin, xy_um=positions[instance(pin)])
                for k, pin in zip(("setup", "hold"), limits[i])
            }
            rows[i].update(fine_codes_ps=[t for t in FINE_GRID if not windows[i].violations(t)],
                           replay_aperture_ps=dict(zip(("setup", "hold"), map(int, replay_bounds[i]))))
        result["corners"][name] = dict(preset_ps=period, deterministic=dict(zip(fixed, rows)),
                                       random={case: summarize(rows[group.start:group.stop])
                                               for case, group in groups.items() if case in CASES})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="physical trial directory")
    parser.add_argument("--top", default="tiledcsa_wave")
    parser.add_argument("--periods", type=int, nargs=3, metavar=("TT", "FF", "SS"),
                        default=[4800, 3100, 18200])
    parser.add_argument("--samples", type=int, default=512, help="per random case")
    parser.add_argument("--seed", type=int, default=9421)
    args = parser.parse_args()
    if any(t not in GRID for t in args.periods) or not 1 <= args.samples or args.seed < 0:
        parser.error("use a positive sample count, a nonnegative seed and periods on the grid")
    try:
        print(json.dumps(analyze(args.build, args.top, args.periods, args.seed, args.samples), indent=2))
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
