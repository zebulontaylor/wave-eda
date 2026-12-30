"""Plan a new two-cycle layout from the original mapping and extracted trials."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import replace
import json
import math
from pathlib import Path
from statistics import mean, median

from calibration import divider, ocv, programmable
from timing.window import integer, solve
from variation.bounds import PPM
from .__main__ import check_plan, delay, loads, verify_trial
from .area import plan_data
from .graph import EDGES, distances
from .mixed import DEFAULT_CELLS, SITES, branches, delay_area, pulse_bound
from .physical import CORNERS, PREFIX, digest, load, read


def cut(graph, plan, receivers=None):
    """Trace each load through the segments being replaced and collect their delays."""
    removed = set()
    measured = defaultdict(list)
    stage_guard = max(graph.guard.values())
    for i, edit in enumerate(plan["edits"]):
        pins = loads(edit)
        if receivers is not None:
            if not receivers.intersection(pins):
                continue
            if len(pins) != 1:
                raise ValueError("receiver repair requires private capture chains")
        cell = edit["cell"].removeprefix(PREFIX)
        for j in range(edit["count"]):
            pin = f"wp_delay_{i}_{j}/X"
            if graph.guard[pin] != stage_guard:
                raise ValueError(f"{graph.name}: unexpected delay-stage guard at {pin}")
            removed.add(pin)
            for edge in EDGES:
                arc, = graph.inputs[pin, edge]
                if arc.source[1] != edge:
                    raise ValueError(f"unexpected inversion at {pin}")
                for sink in pins:
                    measured[sink, cell, edge].append(arc.late)
    inputs = {}
    for node, arcs in graph.inputs.items():
        if node[0] in removed:
            continue
        inputs[node] = []
        for arc in arcs:
            source = arc.source
            while source[0] in removed:
                stage, = graph.inputs[source]
                source = stage.source
            inputs[node].append(replace(arc, source=source))
    guard = {pin: margin for pin, margin in graph.guard.items() if pin not in removed}
    return replace(graph, inputs=inputs, guard=guard), measured


def trim(original, graph, plan):
    """Keep half of the changes in logic delays and local launch and capture skew."""
    graph, measured = cut(graph, plan)
    if graph.guard != original.guard or graph.uncertainty != original.uncertainty:
        raise ValueError(f"{graph.name}: changed internal guards or uncertainty")
    if graph.launch.keys() != original.launch.keys() or graph.endpoints.keys() != original.endpoints.keys():
        raise ValueError(f"{graph.name}: changed register inventory")
    inputs = {}
    for node, arcs in graph.inputs.items():
        base = {(a.sink, a.source[1]): a for a in original.inputs[node]}
        inputs[node] = []
        for arc in arcs:
            old = base[arc.sink, arc.source[1]]
            if arc.source != old.source:
                raise ValueError(f"changed driver at {arc.sink}")
            inputs[node].append(replace(arc,
                                        early=(old.early + arc.early) / 2,
                                        late=(old.late + arc.late) / 2))
    # Clock insertion changes across placements. Keep half of the local
    # launch and capture shifts observed on the last routed trial.
    launch = {v: tuple((a + b) / 2 for a, b in zip(times, original.launch[v]))
              for v, times in graph.launch.items()}
    endpoints = {v: ((latency + original.endpoints[v][0]) / 2, setup, hold)
                 for v, (latency, setup, hold) in graph.endpoints.items()}
    return replace(graph, guard=original.guard, inputs=inputs, launch=launch,
                   endpoints=endpoints), measured


def model_for(original, history):
    """Use the last route's local skew and learn a stage model across routes."""
    graph = original
    observations = defaultdict(list)
    local = {}
    for graphs, plan in history:
        graph, measured = trim(original, graphs[original.name], plan)
        for (sink, cell, edge), values in measured.items():
            observations[cell, edge].extend(values)
            local[sink, cell, edge] = mean(values)
    delays = {}
    for cell in DEFAULT_CELLS:
        nominal = delay(cell, graph.name)
        delays[cell] = {}
        for edge in EDGES:
            steps = observations[cell, edge]
            # The first cell on an arithmetic branch can see a slower slew.
            # A median limits the influence of a single highly loaded stage.
            dt = median(steps) if steps else nominal[edge] * (1.15 if cell == "buf_1" else 1.02)
            delays[cell][edge] = round(dt)
    # A retained branch can have a different slew from the median chain.
    # Use its measured residual at half strength when changing the count.
    overrides = {}
    for (sink, cell, edge), dt in local.items():
        if cell in delays:
            per_cell = overrides.setdefault(sink, {}).setdefault(cell, {})
            per_cell[edge] = round((delays[cell][edge] + dt) / 2)
    return graph, {sink: {**delays, **overrides.get(sink, {})} for sink in distances(graph)}


def candidates(graph, floor, previous):
    """Use backward timing passes to focus large searches on short branches."""
    distance = distances(graph)
    if len(distance) <= 100:
        return set(distance)
    sinks = {s for s, d in distance.items() if d <= 1}
    for plan in previous:
        for edit in plan["edits"]:
            sinks.update(loads(edit))
    for ratio in (0.85, 1, 1.1):
        period = round(floor * ratio)
        reserve = round(period * 0.05)
        seed = plan_data(graph, period, 0, reserve, reserve, reserve, 8)
        sinks.update(e["sink"] for e in seed)
    return sinks


def constrain(model, graph, delays, counts, active, period, phase, guard, phase_error, reserve,
              *, ocv_ppm=0, floor=0):
    """Bound all paths, including the stages that can filter an opposite edge."""
    stage_guard = max(graph.guard.values())
    margin = graph.uncertainty + reserve + (ocv.SKEW_PS if ocv_ppm else 0)
    # Keep fractional ps in the solver so rounding does not accumulate along
    # a long chain. Clock insertion up to the common floor is unscaled.
    scale = PPM // math.gcd(PPM, ocv_ppm)
    fast = scale - ocv_ppm * scale // PPM
    slow = 2 * scale - fast
    early, late = {}, {}
    arrivals = graph.arrivals([])
    horizon = scale * (3 * 25600 + math.ceil(max(hi for _, hi in arrivals.values())))
    for node, (lo, hi) in sorted(arrivals.items()):
        if node in graph.launch:
            early[node] = floor * scale + math.floor(lo - floor) * fast
            late[node] = floor * scale + math.ceil(hi - floor) * slow
            continue
        early[node] = model.new_int_var(0, horizon, "")
        late[node] = model.new_int_var(math.ceil(hi) * scale, horizon, "")
        if node in graph.endpoints:
            latency, setup, hold = graph.endpoints[node]
            # Preserve the edge-sampled value even for negative library checks.
            hold = max(hold, -graph.uncertainty)
            setup = max(setup, -graph.uncertainty)
            model.add(early[node] >= scale * (period + phase + math.ceil(latency) + hold
                                              + margin + guard + phase_error))
            model.add(late[node] <= scale * (2 * (period - guard) + phase + math.floor(latency)
                                             - setup - margin - phase_error))
    for pin, minimum in graph.guard.items():
        for e in EDGES:
            for l in EDGES:
                model.add(late[pin, l] - early[pin, e] <= scale * (period - guard - margin - minimum))
    for sink, paths in sorted(branches(graph).items()):
        pin = paths[0][1].source[0]
        low, high = dict.fromkeys(EDGES, 0), dict.fromkeys(EDGES, 0)
        if sink in counts:
            for cell, dt in delays[sink].items():
                count = counts[sink][cell]
                for e, l in (EDGES, reversed(EDGES)):
                    pending = late[pin, l] - early[pin, e] + high[l] - low[e] + dt[l] * slow
                    pending += (count - 1) * max(0, dt[l] * slow - dt[e] * fast)
                    model.add(pending < scale * (period - guard - margin)).only_enforce_if(active[sink][cell])
                for edge in EDGES:
                    low[edge] += dt[edge] * fast * count
                    high[edge] += dt[edge] * slow * count
                for e in EDGES:
                    for l in EDGES:
                        spread = late[pin, l] - early[pin, e] + high[l] - low[e]
                        model.add(spread <= scale * (period - guard - margin - stage_guard))
        for node, arc in paths:
            model.add(early[node] <= early[arc.source] + math.floor(arc.early) * fast + low[arc.source[1]])
            model.add(late[node] >= late[arc.source] + math.ceil(arc.late) * slow + high[arc.source[1]])
        if paths[0][0] not in graph.endpoints:
            cost = math.ceil(max(a.late for _, a in paths)) * slow
            for e in EDGES:
                for l in EDGES:
                    spread = late[pin, l] - early[pin, e] + high[l] - low[e]
                    model.add(spread + cost < scale * (period - guard - margin))


def clock_options(model, row, step, limit, jitter, drift, margin, ocv_ppm=0):
    """Apply the same clock bounds as calibration.programmable to each code."""
    choices = row["codes"]
    minimum = row["launch_min_period_ps"]
    if minimum is None or math.ceil(minimum / step) > limit // step:
        return None
    ticks = model.new_int_var(math.ceil(minimum / step), limit // step, "")
    period = ticks * step
    code = model.new_int_var(0, len(choices) - 1, "")
    guard = model.new_int_var(jitter, divider.error(limit, jitter, drift), "")
    model.add((guard - jitter) * 1_000_000 >= period * drift)

    def select(values):
        if len(set(values)) == 1:
            return values[0]
        value = model.new_int_var(min(values), max(values), "")
        model.add_element(code, values, value)
        return value

    phase = select([c["phase_ps"] for c in choices])
    phase_error = select([c.get("phase_error_ps", 0) for c in choices])
    pulse = select([max(c["pulse_min_period_ps"] + (2 if ocv_ppm or "launch_setup_ps" in c else 1) * margin,
                        2 * (c.get("strobe_min_half_ps", 0) + margin)) for c in choices])
    required = select([phase_limit(c) + 2 * margin if c["code"] is not None else 0 for c in choices])
    model.add(period >= pulse + 2 * guard)
    model.add(period - guard >= required)
    if "launch_setup_ps" in choices[0]:
        setup = select([c["launch_setup_ps"] for c in choices])
        hold = select([c["launch_hold_ps"] for c in choices])
        # A full-period error also bounds the half-cycle drive error.
        model.add(period >= 2 * (setup + margin + 2 * guard))
        model.add(period >= 2 * (hold + margin + guard))
    return code, period, phase, guard, phase_error


def phase_limit(code):
    """Minimum whole period for a unique capture index, before the reserve."""
    if "phase_min_ps" in code:
        return max(-2 * code["phase_min_ps"], 2 * code["phase_max_ps"] + 1)
    phase = code["phase_ps"]
    return 2 * (abs(phase) + code.get("phase_error_ps", 0)) + int(phase >= 0)


def stable_order(edits, previous):
    """Keep surviving edits at their old instance indices where possible."""
    # trial.py names a stage wp_delay_<edit index>_<stage index>. Keep the
    # order of the segments at each sink even when a new segment fills a gap.
    by_sink = defaultdict(list)
    for edit in edits:
        by_sink[edit["sink"]].append(edit)
    slots = [None] * len(edits)
    remaining = Counter({s: len(row) for s, row in by_sink.items()})
    for i, edit in enumerate(previous[:len(slots)]):
        sink = edit["sink"]
        if remaining[sink]:
            slots[i] = sink
            remaining[sink] -= 1
    unused = iter(remaining.elements())
    return [by_sink[sink or next(unused)].pop(0) for sink in slots]


def optimize(graphs, delays, clocks, history, step, slack, ss, time_limit, *,
             jitter=5, drift=1000, margin=0, receivers=None, ocv_ppm=0, tt=None, clock_floors=None,
             padding_ppm=None):
    """Choose a shared physical plan and a discrete clock in each corner."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    floors = {}
    for name, graph in graphs.items():
        window = solve(dict(corners=[graph.estimate([])], uncertainty_ps=graph.uncertainty), 2)
        floors[name] = max(window["min_period_ps"], pulse_bound(graph)["min_period_ps"])
    slow = CORNERS[-1]
    sinks = sorted(receivers if receivers is not None else candidates(graphs[slow], floors[slow], history))
    counts, active = {}, {}
    for sink in sinks:
        counts[sink], active[sink] = {}, {}
        for cell in DEFAULT_CELLS:
            n = model.new_int_var(0, 5 if cell == "buf_1" else 16, "")
            enabled = model.new_bool_var("")
            counts[sink][cell], active[sink][cell] = n, enabled
            model.add(n >= 1).only_enforce_if(enabled)
            model.add(n == 0).only_enforce_if(~enabled)
    periods, codes = {}, {}
    for name, graph in graphs.items():
        tag = name[:2]
        row = clocks[tag]
        limit = min(25600, {slow: ss, CORNERS[0]: tt}.get(name) or 25600)
        options = clock_options(model, row, step, limit, jitter, drift, margin, ocv_ppm)
        if options is None:
            return None, "period below launch aperture"
        code, period, phase, guard, phase_error = options
        codes[name], periods[name] = code, period
        # A receiver-only change retains the extracted logic and avoids
        # perturbing the long paths that dominate a full re-optimization.
        if padding_ppm is None:
            fraction = 0.015 if receivers is not None or ocv_ppm else 0.03
            padding = max(step // 4, round(floors[name] * fraction))
        else:
            padding = math.ceil(floors[name] * padding_ppm / PPM)
        reserve = margin + slack + padding
        constrain(model, graph, delays[name], counts, active, period, phase, guard, phase_error, reserve,
                  ocv_ppm=ocv_ppm, floor=clock_floors[name] if clock_floors else 0)
    sites = sum(SITES[cell] * count for row in counts.values() for cell, count in row.items())
    weight = len(distances(graphs[slow])) + 4 * len(graphs[slow].endpoints)
    # Scale each period by the unpadded floor so the slow library does
    # not dominate. One floor of additional spacing costs weight sites.
    objective = 1000 * sites + sum(round(1000 * weight / floors[n]) * p
                                   for n, p in periods.items())
    if ocv_ppm:
        objective += round(3000 * weight / floors[CORNERS[0]]) * periods[CORNERS[0]]
    # Use the latest counts as a hint. A small penalty on changing a load
    # encourages localized repairs when period and area are otherwise similar.
    variables = [v for row in counts.values() for v in row.values()]
    for plan in history:
        seen = Counter()
        for e in plan["edits"]:
            for sink in loads(e):
                seen[sink, e["cell"].removeprefix(PREFIX)] += e["count"]
        prior = [seen[s, c] for s in sinks for c in DEFAULT_CELLS]
        if all(cell in DEFAULT_CELLS for _, cell in seen):
            model.add_forbidden_assignments(variables, [prior])
    if history:
        changes = []
        for var, before in zip(variables, prior):
            model.add_hint(var, before)
            change = model.new_int_var(0, 16 + before, "")
            model.add_abs_equality(change, var - before)
            changes.append(change)
        objective += 1500 * sum(changes)
    model.minimize(objective)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_search_workers = 4
    solver.parameters.relative_gap_limit = 0.015
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(model.validate())
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, solver.status_name(status)
    edits = [dict(sink=s, cell=PREFIX + c, count=solver.value(counts[s][c]))
             for s in sinks for c in DEFAULT_CELLS if solver.value(counts[s][c])]
    if history and receivers is None:
        edits = stable_order(edits, history[-1]["edits"])
    points = {n: (solver.value(periods[n]), clocks[n[:2]]["codes"][solver.value(codes[n])])
              for n in graphs}
    return (edits, points), solver.status_name(status)


def receiver_model(parent, plan, delays):
    """Keep measured arithmetic, cut only the private chains at capture D pins."""
    receivers = {pin for pin, _ in parent.endpoints}
    graph, measured = cut(parent, plan, receivers)
    for (sink, cell, edge), values in measured.items():
        if cell in delays[sink]:
            delays[sink][cell] = {**delays[sink][cell], edge: round(mean(values))}
    return graph


def receiver_history(history, receivers):
    """Restrict duplicate checks to plans with the same retained arithmetic."""
    def retained(plan):
        return [e for e in plan["edits"] if e["sink"] not in receivers]

    keep = retained(history[-1])
    prior = [dict(edits=[e for e in p["edits"] if e["sink"] in receivers])
             for p in history if retained(p) == keep]
    return keep, prior


def clock_inputs(summary, table, strobe, fixed_only, step, ocv_ppm=None, margin_ps=None):
    """Validate the clock assumptions against the last measured route."""
    clock = dict(step_ps=step or 100, jitter_ps=5, drift_ppm=1000, margin_ps=0)
    if table:
        if (table["sha256"]["timing.json"] != summary["sha256"]["timing.json"]
                or table["capture_cycles"] != 2):
            raise ValueError("expected the parent's two-cycle programmable table")
        if step and step != table["step_ps"]:
            raise ValueError("step differs from the measured clock table")
        if strobe and table["sha256"].get("strobe.json") != digest(strobe):
            raise ValueError("strobe differs from the measured clock table")
        clock = {key: table[key] for key in clock}
    if margin_ps is not None:
        clock["margin_ps"] = margin_ps
    clock["ocv_ppm"] = table["ocv_ppm"] if table else 0
    if ocv_ppm is not None:
        clock["ocv_ppm"] = ocv_ppm
    for name, value in clock.items():
        integer(value, name, 0)
    if not 2 <= clock["step_ps"] <= 25600 or clock["step_ps"] % 2 or clock["drift_ppm"] >= 1_000_000:
        raise ValueError("expected an even grid in 2..25600 ps and drift below 1e6 ppm")
    if clock["ocv_ppm"] >= PPM:
        raise ValueError("ocv_ppm must be below 1000000")
    source = read(strobe) if strobe else None
    if source is not None:
        from strobe.check import check
        check(source)
    rows = {}
    for name in CORNERS:
        tag = name[:2]
        lib = f"{PREFIX}{name}.lib"
        if source is not None and (source["sha256"][lib] != summary["sha256"][lib]
                                   or source["corners"][tag]["library"] != name):
            raise ValueError(f"{tag}: strobe and parent use different libraries")
        pulse = summary["corners"][name]["pulse"]["min_period_ps"]
        choices = programmable.settings(source, tag, pulse, clock["ocv_ppm"])
        minimum = clock["step_ps"]
        if table:
            row = table["scenarios"][tag]
            if (row["corner"] != name or pulse != row["pulse_min_period_ps"]
                    or (source and programmable.settings(source, tag, pulse, table["ocv_ppm"]) != row["codes"])):
                raise ValueError(f"{tag}: table and parent timing disagree")
            minimum = row["launch_min_period_ps"]
            if not source:
                if table["ocv_ppm"] != clock["ocv_ppm"] and row["codes"] and not fixed_only:
                    raise ValueError("changing table variation requires --strobe")
                choices = row["codes"]
            if minimum is not None:
                integer(minimum, "launch aperture", clock["step_ps"])
            if choices and [c["code"] for c in choices] != list(range(8)):
                raise ValueError(f"{tag}: expected all eight strobe codes")
        if fixed_only or not choices:
            choices = [dict(code=None, phase_ps=0, phase_error_ps=0, pulse_min_period_ps=pulse)]
        rows[tag] = dict(codes=choices, launch_min_period_ps=minimum)
    return rows, clock


def clock_floors(route, graphs):
    """Read the common insertion floor used by the routed variation model."""
    floors = {}
    for name, graph in graphs.items():
        pins = {v[0].split("/")[0] + "/CLK" for v in graph.launch.keys() | graph.endpoints.keys()}
        times = {}
        with (route / name / "clock.tsv").open() as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                pin = row["pin"]
                delay = float(row["rise_min_ns"]) * 1000
                if (pin in times or row["rise_min_ns"] != row["rise_max_ns"]
                        or not 0 < delay < math.inf):
                    raise ValueError(f"{name}: invalid clock arrival at {pin}")
                times[pin] = delay
        if times.keys() != pins:
            raise ValueError(f"{name}: incomplete clock inventory")
        floors[name] = math.floor(min(times.values())) - 1
    return floors


def joint_clocks(rows, clock, joint, route, top):
    """Project the measured joint clock branches onto the standalone data graph."""
    if (not clock["ocv_ppm"] or not joint["integrated"] or joint["top"] != top
            or joint["capture_cycles"] != 2 or joint["sha256"]["trial.json"] != digest(route / "trial.json")
            or any(joint[key] != value for key, value in clock.items())
            or joint["scenarios"].keys() != rows.keys()):
        raise ValueError("expected the parent's integrated two-cycle variation report")
    for name in CORNERS:
        tag = name[:2]
        scenario = joint["scenarios"][tag]
        if (scenario["corner"] != name or [row["code"] for row in scenario["codes"]] != list(range(8))):
            raise ValueError(f"{tag}: expected all eight joint strobe codes")
        choices = []
        for row in scenario["codes"]:
            bounds = row["clock"]
            # The standalone graph already includes local insertion and skew.
            # Use the midpoint shift between banks, and count the root
            # mismatch once. The data constraints include the 20 ps skew.
            phase = -(bounds["launch_minus_capture_min_ps"] + bounds["launch_minus_capture_max_ps"]) // 2
            error = row["phase_error_ps"] - ocv.SKEW_PS
            integer(error, "phase error", 0)
            need = row["needs_fs"]
            choices.append(dict(code=row["code"], phase_ps=phase, phase_error_ps=error,
                                phase_min_ps=-bounds["launch_minus_capture_max_ps"] - row["phase_error_ps"],
                                phase_max_ps=-bounds["launch_minus_capture_min_ps"] + row["phase_error_ps"],
                                launch_setup_ps=math.ceil(need["launch_setup"] / 1000),
                                launch_hold_ps=math.ceil(need["launch_hold"] / 1000),
                                pulse_min_period_ps=math.ceil(need["pulse"] / 1000),
                                strobe_min_half_ps=math.ceil(need["strobe"] / 1000)))
        rows[tag]["codes"] = choices


def estimate(graph, delays, edits, point, clock, receivers=None, *, floor=0):
    """Recompute path extrema from the proposed integer counts independently."""
    period, code = point
    phase, skew = code["phase_ps"], code.get("phase_error_ps", 0)
    delta = divider.error(period, clock["jitter_ps"], clock["drift_ppm"])
    short, long = period - delta, period + delta
    half = period // 2 - divider.error(period // 2, clock["jitter_ps"], clock["drift_ppm"])
    changes = []
    for e in edits:
        sink = e["sink"]
        if receivers is not None and sink not in receivers:
            # Keep this index reserved for a measured internal segment.
            changes.append((sink, 0, {}))
        else:
            changes.append((sink, e["count"], delays[sink][e["cell"].removeprefix(PREFIX)]))
    proposed = graph.edited(changes)
    ppm = clock.get("ocv_ppm", 0)
    if ppm:
        fast, slow = 1 - ppm / PPM, 1 + ppm / PPM
        launch = {v: (floor + (lo - floor) * fast, floor + (hi - floor) * slow)
                  for v, (lo, hi) in proposed.launch.items()}
        inputs = {v: [replace(a, early=a.early * fast, late=a.late * slow) for a in arcs]
                  for v, arcs in proposed.inputs.items()}
        proposed = replace(proposed, launch=launch, inputs=inputs,
                           uncertainty=graph.uncertainty + ocv.SKEW_PS)
    corner = programmable.sampled_corner(proposed.estimate([]), graph.uncertainty)
    data = dict(corners=[corner], uncertainty_ps=proposed.uncertainty)
    setup = solve(data, 2, period_ps=short, phase_ps=phase - skew)["checks"]
    hold = solve(data, 2, period_ps=long, phase_ps=phase + skew)["checks"]["hold"]
    margins = dict(setup=setup["setup"]["slack_ps"], hold=hold["slack_ps"],
                   internal=setup["internal"]["slack_ps"],
                   directional=short - pulse_bound(proposed)["min_period_ps"],
                   clock=2 * half - code["pulse_min_period_ps"])
    if code["code"] is not None:
        margins.update(strobe=half - code.get("strobe_min_half_ps", 0),
                       phase=(short - phase_limit(code)) // 2)
    if "launch_setup_ps" in code:
        margins.update(launch_setup=half - delta - code["launch_setup_ps"],
                       launch_hold=half - code["launch_hold_ps"])
    if ppm or "launch_setup_ps" in code:
        margins["clock"] //= 2
    if min(margins.values()) < clock["margin_ps"]:
        raise ValueError(f"{graph.name}: failed independent timing check {margins}")
    return dict(period_ps=period, phase_ps=phase, code=code["code"], margins_ps=margins)


def propose(build, top, trials, *, step=None, slack=0, ss=None, time_limit=20,
            strobe=None, table=None, fixed_only=False, repair=False, ocv_ppm=None,
            margin_ps=None, tt=None, padding_ppm=None, joint=None):
    if not top.isidentifier() or not top.endswith("_wave") or (build / top / "plan.json").exists():
        raise ValueError("expected an unmodified wave trial as --build")
    integer(slack, "slack", 0)
    integer(time_limit, "time limit", 1)
    if ss is not None:
        integer(ss, "SS period limit", 1)
    if tt is not None:
        integer(tt, "TT period limit", 1)
    if padding_ppm is not None:
        integer(padding_ppm, "padding_ppm", 0)
        if padding_ppm >= PPM:
            raise ValueError("padding_ppm must be below 1000000")
    if step is not None:
        integer(step, "step", 2)
    if repair and not trials:
        raise ValueError("--repair requires a routed --trial")
    original, _, summary = load(build, top)
    latest = summary
    history = []
    for trial in trials:
        plan = read(trial / top / "plan.json")
        check_plan(plan, summary, original[CORNERS[0]])
        verify_trial(build, trial, top, plan)
        graphs, _, latest = load(trial, top)
        history.append((graphs, plan))
    rows, clock = clock_inputs(latest, table, strobe, fixed_only, step, ocv_ppm, margin_ps)
    route = (trials[-1] if trials else build) / "route" / top
    floors = clock_floors(route, history[-1][0] if history else original) if clock["ocv_ppm"] else {}
    if joint is not None and not fixed_only:
        joint_clocks(rows, clock, joint, route, top)
    graphs, delays = {}, {}
    for name in CORNERS:
        graphs[name], delays[name] = model_for(original[name], history)
    previous = [p for _, p in history]
    receivers = None
    keep = []
    if repair:
        parent, plan = history[-1]
        receivers = {pin for pin, _ in parent[CORNERS[0]].endpoints}
        keep, previous = receiver_history(previous, receivers)
        for name in CORNERS:
            graphs[name] = receiver_model(parent[name], plan, delays[name])
    result, status = optimize(graphs, delays, rows, previous,
                              clock["step_ps"], slack, ss, time_limit,
                              jitter=clock["jitter_ps"], drift=clock["drift_ppm"],
                              margin=clock["margin_ps"], receivers=receivers,
                              ocv_ppm=clock["ocv_ppm"], tt=tt, clock_floors=floors, padding_ppm=padding_ppm)
    report = dict(parent=str((trials[-1] if trials else build).resolve()), top=top,
                  status="no_proposal", solver=status, stage="estimate", clock=clock,
                  trial_count=len(history), slack_ps=slack, padding_ppm=padding_ppm,
                  tt_limit_ps=tt, ss_limit_ps=ss, receiver_only=repair)
    if not result:
        report["reason"] = f"no feasible estimate found ({status})"
        return None, report
    edits, points = result
    if not edits and not keep:
        report["reason"] = "the estimated solution uses no delay cells"
        return None, report
    if repair:
        # Preserve the existing order of intermediate segments and the IDs
        # of receiver delays. The physical runner reuses cells by name.
        replacement = stable_order(keep + edits, history[-1][1]["edits"])
    else:
        replacement = edits
    plan = dict(top=top, mapped_sha256=summary["sha256"]["mapped.v"], edits=replacement)
    check_plan(plan, summary, original[CORNERS[0]])
    corners = {n[:2]: estimate(graphs[n], delays[n], replacement, points[n], clock, receivers,
                               floor=floors.get(n, 0))
               for n in CORNERS}
    report.update(status="proposal", corners=corners,
                  delay_cells=sum(e["count"] for e in replacement), delay_area_um2=delay_area(plan))
    return plan, report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--build", type=Path, required=True, help="original unedited trial root")
    parser.add_argument("--top", required=True)
    parser.add_argument("--trial", type=Path, action="append", default=[],
                        help="prior routed repair, repeat in chronological order")
    parser.add_argument("--strobe", type=Path, help="measured strobe results.json")
    parser.add_argument("--table", type=Path, help="last route's programmable clock report")
    parser.add_argument("--joint", type=Path, help="last route's integrated variation report")
    parser.add_argument("--fixed-only", action="store_true", help="plan for zero capture phase")
    parser.add_argument("--repair", action="store_true", help="change only the last trial's capture chains")
    parser.add_argument("--step-ps", type=int, help="period grid in ps, default 100 or table value")
    parser.add_argument("--ocv-ppm", type=int, help="symmetric data and strobe variation in ppm")
    parser.add_argument("--margin-ps", type=int, help="minimum timing reserve after variation")
    parser.add_argument("--tt", type=int, help="upper limit for the TT period in ps")
    parser.add_argument("--ss", type=int, help="upper limit for the SS period in ps")
    parser.add_argument("--slack", type=int, default=0, help="additional planning margin in ps")
    parser.add_argument("--padding-ppm", type=int, help="override extra planning cushion as ppm of each floor")
    parser.add_argument("--time-limit", type=int, default=20, help="CP-SAT time limit in seconds")
    parser.add_argument("--out", type=Path, required=True, help="write a new cumulative delay plan")
    args = parser.parse_args()
    try:
        plan, report = propose(args.build, args.top, args.trial, step=args.step_ps, slack=args.slack,
                               ss=args.ss, time_limit=args.time_limit, strobe=args.strobe,
                               table=read(args.table) if args.table else None, fixed_only=args.fixed_only,
                               repair=args.repair, ocv_ppm=args.ocv_ppm, margin_ps=args.margin_ps,
                               tt=args.tt, padding_ppm=args.padding_ppm, joint=read(args.joint) if args.joint else None)
        if plan:
            with args.out.open("x") as out:
                json.dump(plan, out, indent=2)
                out.write("\n")
        print(json.dumps(report, indent=2))
        return 0 if plan else 1
    except (OSError, TypeError, ValueError, KeyError, IndexError, ImportError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
