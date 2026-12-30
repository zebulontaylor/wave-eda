"""Plan branch delays or compare a routed edit with its original timing."""

import argparse
import json
from pathlib import Path
import re

from timing.window import integer, solve
from .graph import distances, optimize
from .mixed import DEFAULT_CELLS, delay_area, mixed, pulse_bound
from .physical import CORNERS, PREFIX, digest, inventory, load, read

# Stage estimates in ps include a small wire allowance. Only a new extraction
# sees the changed upstream load, transition times and capture clock.
STAGES = {
    "buf_1": ((76, 76), (49, 50), (273, 277)),
    "clkdlybuf4s50_2": ((477, 468), (318, 306), (1830, 1980)),
    "dlygate4sd3_1": ((530, 545), (368, 358), (1920, 2110)),
    "clkdlybuf4s25_1": ((242, 237), (158, 154), (872, 855)),
    "clkdlybuf4s50_1": ((465, 410), (310, 270), (1710, 1440)),
    "clkdlybuf4s15_1": ((170, 170), (110, 112), (590, 605)),
}


def delay(cell, name):
    rise, fall = STAGES[cell.removeprefix(PREFIX)][CORNERS.index(name)]
    return dict(rise=rise, fall=fall)


def loads(edit):
    other = edit.get("also", [])
    if not isinstance(other, list):
        raise ValueError("also must be a list of additional sinks")
    pins = (edit["sink"], *other)
    if len(set(pins)) != len(pins):
        raise ValueError("a shared segment repeats a sink")
    return pins


def edits_for(plan, name):
    return [(loads(e), e["count"], delay(e["cell"], name)) for e in plan["edits"]]


def check_plan(plan, summary, graph, *, routed=False):
    if plan["top"] != summary["top"] or plan["mapped_sha256"] != summary["sha256"]["mapped.v"]:
        raise ValueError("plan belongs to a different mapped netlist")
    available = set(distances(graph))
    drivers = {a.sink: a.source[0] for arcs in graph.inputs.values() for a in arcs}
    previous = {}
    resized = set()
    if not plan["edits"]:
        raise ValueError("no edits needed or supplied")
    for i, e in enumerate(plan["edits"]):
        if "resize" in e:
            if not routed:
                raise ValueError("drive strength changes require --trial")
            name = e["instance"]
            if (name in resized or set(e) != {"resize", "instance"}
                    or not re.fullmatch(PREFIX + r"[a-z0-9_]+_\d+", e["resize"])):
                raise ValueError(f"invalid resize at {name}")
            resized.add(name)
            continue
        integer(e["count"], "stage count", 1)
        pins = loads(e)
        segment = (e["cell"], frozenset(pins))
        if (e["cell"] not in {PREFIX + cell for cell in STAGES}
                or any(p not in available or previous.get(p) == segment for p in pins)):
            raise ValueError(f"unmodeled cell or invalid or repeated load in {e}")
        if len({drivers[p] for p in pins}) != 1:
            raise ValueError(f"cannot join unrelated nets at {pins}")
        for p in pins:
            previous[p] = segment
            drivers[p] = i


def verify_trial(build, trial, top, plan):
    folder = trial / top
    original = read(folder / "base.json")["modules"][top]
    baseline = read(build / top / "mapped.json")["modules"][top]
    # Yosys records the absolute RTL path on each object. Trial builds can
    # stage sources elsewhere without changing a single mapped connection.
    for module in (baseline, original):
        for obj in (module, *module["cells"].values(), *module["netnames"].values()):
            for key in ("src", "cell_src", "module_src"):
                obj.get("attributes", {}).pop(key, None)
    if (read(folder / "plan.json") != plan or digest(folder / "base.v") != plan["mapped_sha256"]
            or original != baseline):
        raise ValueError("route did not use this plan and source mapping")
    edited = read(folder / "mapped.json")["modules"][top]
    before = inventory(original)
    after = inventory(edited)
    drivers = dict(before[3])
    expected = {n: c["type"] for n, c in original["cells"].items()}
    for index, edit in enumerate(plan["edits"]):
        if "resize" in edit:
            name, new = edit["instance"], edit["resize"]
            old = original["cells"][name]["type"]
            if old == new or old.rsplit("_", 1)[0] != new.rsplit("_", 1)[0]:
                raise ValueError(f"invalid drive strength change at {name}")
            expected[name] = new
            continue
        pins = loads(edit)
        source = drivers[pins[0]]
        if any(drivers[p] != source for p in pins):
            raise ValueError(f"load pins have different drivers: {pins}")
        for j in range(edit["count"]):
            inst = f"wp_delay_{index}_{j}"
            expected[inst] = edit["cell"]
            drivers[inst + "/A"] = source
            source = inst + "/X"
        for pin in pins:
            drivers[pin] = source
    if (before[:2] != after[:2] or after[3] != drivers
            or {n: c["type"] for n, c in edited["cells"].items()} != expected):
        raise ValueError("post-edit mapped graph differs from planned branch changes")


def endpoint_slacks(data, corner, period):
    u = data["uncertainty_ps"]
    return {p["name"]: dict(hold_ps=p["early_ps"] - p["hold_ps"] - u - period,
                            setup_ps=2 * period - p["late_ps"] - p["setup_ps"] - u)
            for p in corner["endpoints"]}


def timing(data, corner, period, pulse):
    result = solve(dict(data, corners=[corner]), 2, period_ps=period)
    low = max(result["min_period_ps"], pulse)
    high = result["max_period_ps"]
    return dict(min_period_ps=low, max_period_ps=high, pulse_floor_ps=pulse,
                window_feasible=low <= high, feasible=low <= period <= high,
                internal_pins=len(corner["internal"]), checks=result["checks"])


def compare(before, graphs, summary, targets, plan, trial=None):
    """Unrequested corners remain diagnostics at the first requested period."""
    corners = {}
    resizes = sum("resize" in e for e in plan["edits"])
    if resizes and not trial:
        raise ValueError("drive strength changes require --trial")
    # Resizing changes every outgoing slew. Only the re-extracted graph
    # models those arcs and the resulting changes to sibling branches.
    stages = ["before"] + ([] if resizes else ["estimate"]) + (["routed"] if trial else [])
    for c in before["corners"]:
        name = c["name"]
        g = graphs[name]
        period, slack = targets.get(name, (next(iter(targets.values()))[0], None))
        pulse = summary["corners"][name]["pulse"]["min_period_ps"]
        cases = [(c, pulse, g)]
        if not resizes:
            proposed = g.edited(edits_for(plan, name))
            cases.append((proposed.estimate([]), pulse, proposed))
        if trial:
            new, _, measured = trial
            expected = dict(g.guard)
            for i, e in enumerate(plan["edits"]):
                for j in range(e.get("count", 0)):
                    expected[f"wp_delay_{i}_{j}/X"] = max(g.guard.values())
            if new[name].guard != expected:
                raise ValueError(f"{name}: missing internal output or changed guard")
            if new[name].uncertainty != g.uncertainty:
                raise ValueError(f"{name}: uncertainty changed")
            cases.append((next(row for row in trial[1]["corners"] if row["name"] == name),
                          measured["corners"][name]["pulse"]["min_period_ps"], new[name]))
        report = dict(period_ps=period, requested=name in targets, planning_slack_ps=slack)
        table = {}
        for label, (row, floor, graph) in zip(stages, cases):
            report[label] = timing(before, row, period, floor)
            report[label]["modeled_pulse"] = pulse_bound(graph)
            table[label] = endpoint_slacks(before, row, period)
        ordered = sorted(table["before"], key=lambda pin: (table["before"][pin]["hold_ps"], pin))
        report["endpoints"] = [dict(name=pin, **{k: table[k][pin] for k in stages}) for pin in ordered]
        corners[name] = report
    stage = stages[-1]
    common_min = max(r[stage]["min_period_ps"] for r in corners.values())
    common_max = min(r[stage]["max_period_ps"] for r in corners.values())
    passed = all(corners[n][stage]["feasible"] for n in targets)
    return dict(top=plan["top"], stage=stage, targets_met=passed,
                common_window=dict(min_period_ps=common_min, max_period_ps=common_max,
                                   feasible=common_min <= common_max),
                delay_cells=sum(e.get("count", 0) for e in plan["edits"]),
                resized_cells=resizes,
                delay_area_um2=delay_area(plan), corners=corners)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--build", type=Path, required=True, help="unmodified trial root")
    parser.add_argument("--top", required=True)
    parser.add_argument("--strategy", choices=("milp", "greedy", "mixed"), default="milp")
    parser.add_argument("--cell", choices=STAGES, default="dlygate4sd3_1")
    parser.add_argument("--endpoint-quiet-ps", type=int,
                        help="try smaller receiver chains with this extra pulse margin in ps")
    for flag in ("tt", "ff", "ss"):
        parser.add_argument("--" + flag, type=int, help="requested period in ps")
    parser.add_argument("--depth", type=int, help="editable gate levels upstream of capture D")
    parser.add_argument("--slack", type=int, default=0, help="extra margin for planning in ps")
    parser.add_argument("--corner-slacks", type=int, nargs=3, metavar=("TT", "FF", "SS"),
                        help="individual planning margins in ps instead of --slack")
    parser.add_argument("--time-limit", type=int, default=20, help="solver time limit in seconds")
    parser.add_argument("--palette", choices=STAGES, nargs="+",
                        help="cell types in driver-to-sink order for mixed planning")
    parser.add_argument("--candidate-plan", action="append", type=Path,
                        help="restrict mixed search to load pins from these plans (repeatable)")
    parser.add_argument("--area-limit", type=float, help="mixed delay-cell area limit in square um")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="write a new physical plan")
    mode.add_argument("--plan", type=Path, help="analyze this existing plan")
    parser.add_argument("--trial", type=Path, help="re-extracted trial to verify against --plan")
    args = parser.parse_args()
    try:
        if args.trial and not args.plan:
            raise ValueError("--trial requires --plan")
        if args.endpoint_quiet_ps is not None:
            if args.strategy != "greedy" or not args.out:
                raise ValueError("--endpoint-quiet-ps requires --strategy greedy and --out")
            integer(args.endpoint_quiet_ps, "endpoint pulse margin", 0)
        if not args.top.isidentifier() or not args.top.endswith("_wave"):
            raise ValueError("expected a wave top")
        if args.corner_slacks and args.slack:
            raise ValueError("choose --slack or --corner-slacks")
        if ((args.palette or args.candidate_plan or args.area_limit is not None)
                and (args.strategy != "mixed" or not args.out)):
            raise ValueError("palette, candidate plans and area limit require --strategy mixed --out")
        targets = {}
        for n, margin in zip(CORNERS, args.corner_slacks or [args.slack] * 3):
            integer(margin, n + " slack", 0)
            period = getattr(args, n[:2])
            if period is not None:
                integer(period, n, 1)
                targets[n] = period, margin
        if not targets:
            raise ValueError("request at least one period using --tt, --ff or --ss")
        integer(args.slack, "slack", 0)
        integer(args.time_limit, "time limit", 1)
        if args.depth is not None:
            integer(args.depth, "depth", 0)
        if (args.build / args.top / "plan.json").exists():
            raise ValueError("use the unmodified trial as --build and an edited route as --trial")
        base = load(args.build, args.top)
        graphs, _, summary = base
        if args.plan:
            plan = read(args.plan)
        elif args.strategy == "mixed":
            cells = args.palette or DEFAULT_CELLS
            if len(set(cells)) != len(cells):
                raise ValueError("repeated cell type in palette")
            delays = {c: {n: delay(c, n) for n in targets} for c in cells}
            candidates = None
            if args.candidate_plan:
                candidates = set()
                for path in args.candidate_plan:
                    seed = read(path)
                    check_plan(seed, summary, graphs[CORNERS[0]])
                    for edit in seed["edits"]:
                        candidates.update(loads(edit))
            edits = mixed(graphs, targets, delays, args.depth, candidates,
                          args.area_limit, args.time_limit)
            plan = dict(top=args.top, mapped_sha256=summary["sha256"]["mapped.v"], edits=edits)
        else:
            cell = PREFIX + args.cell
            delays = {n: delay(cell, n) for n in targets}
            if args.strategy == "greedy":
                from .greedy import greedy
                counts = greedy(graphs, targets, delays, depth=args.depth)
            else:
                counts = optimize(graphs, targets, delays, time_limit=args.time_limit, depth=args.depth)
            plan = dict(top=args.top, mapped_sha256=summary["sha256"]["mapped.v"],
                        edits=[dict(sink=s, count=n, cell=cell) for s, n in counts.items()])
            if args.endpoint_quiet_ps is not None:
                from .endpoints import compact
                plan = compact(graphs, targets, plan, delay, args.endpoint_quiet_ps)
        check_plan(plan, summary, graphs[CORNERS[0]], routed=bool(args.trial))
        trial = None
        if args.trial:
            verify_trial(args.build, args.trial, args.top, plan)
            trial = load(args.trial, args.top)
        report = compare(base[1], graphs, summary, targets, plan, trial)
        if args.out and report["targets_met"]:
            if args.area_limit is not None and report["delay_area_um2"] > args.area_limit:
                raise ValueError("planned delay cells exceed area limit")
            for name, (_, margin) in targets.items():
                checks = report["corners"][name]["estimate"]["checks"]
                if args.strategy == "mixed":
                    pulse = report["corners"][name]["estimate"]["modeled_pulse"]
                    if pulse["min_period_ps"] > targets[name][0]:
                        raise ValueError(f"{name}: pulse risk at {pulse['sink']}")
                if any(check["slack_ps"] < margin for check in checks.values()):
                    raise ValueError(f"{name}: insufficient estimated planning margin")
            with args.out.open("x") as f:
                json.dump(plan, f, indent=2)
        print(json.dumps(report, indent=2))
        return 0 if report["targets_met"] else 1
    except (ValueError, KeyError, OSError, ImportError, TypeError, IndexError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
