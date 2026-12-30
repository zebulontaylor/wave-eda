"""Plan receiver delays for a compact tile with guarded launch periods."""

import argparse
import json
import math
from pathlib import Path

from balance.__main__ import check_plan, verify_trial
from balance.mixed import delay_area
from balance.physical import CORNERS, digest, load, read
from .search import clock_floor, plan_chains

TOP = "tiledcompact_wave"


def generate(base, seed, periods, shifts, reserve):
    if any(p <= 0 or p % 100 or p > 25600 for p in periods):
        raise ValueError("expected periods on the 100 to 25600 ps preset grid in steps of 100 ps")
    if reserve < 0 or min(shifts) < 0:
        raise ValueError("expected nonnegative planning reserve and launch shifts")
    directory = seed / "route" / TOP
    signature = read(directory / "trial.json")
    if signature["launch_clock_stages"]:
        raise ValueError("the seed must use the original launch clock")
    plan_file = seed / TOP / "plan.json"
    old = read(plan_file)
    original, _, base_summary = load(base, TOP)
    check_plan(old, base_summary, original[CORNERS[0]], routed=True)
    verify_trial(base, seed, TOP, old)
    graphs, _, summary = load(seed, TOP)
    floors = {n: clock_floor(directory / n / "clock.tsv", graphs[n]) for n in CORNERS}
    pulse = {n: summary["corners"][n]["pulse"]["min_period_ps"] for n in CORNERS}
    result, score = plan_chains(old, graphs, floors, pulse, periods, shifts, reserve)
    check_plan(result, base_summary, original[CORNERS[0]], routed=True)
    rows = {n: dict(period_ps=t, launch_shift_ps=s,
                    estimated_slack_ps={k: math.floor(v) for k, v in row.items()})
            for n, t, s, row in zip(CORNERS, periods, shifts, score)}
    passed = all(all(v > 0 if k == "directional" else v >= 0 for k, v in row.items())
                 for row in score)
    return result, dict(stage="estimate", passed=passed, corners=rows,
                        data_delay_cells=sum(e.get("count", 0) for e in result["edits"]),
                        data_delay_area_um2=delay_area(result), seed_plan_sha256=digest(plan_file),
                        seed_timing_sha256=summary["sha256"]["timing.json"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base", type=Path, required=True, help="unmodified compact tile trial")
    parser.add_argument("--seed", type=Path, required=True, help="balanced route with a single clock tree")
    parser.add_argument("--period-ps", type=int, nargs=3, required=True, metavar=("TT", "FF", "SS"))
    parser.add_argument("--shift-ps", type=int, nargs=3, required=True, metavar=("TT", "FF", "SS"),
                        help="estimated extra launch latency relative to capture")
    parser.add_argument("--reserve-ps", type=int, default=560,
                        help="SS-equivalent receiver reserve before preferring smaller area")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan, report = generate(args.base, args.seed, args.period_ps, args.shift_ps, args.reserve_ps)
        if report["passed"]:
            with args.out.open("x") as out:
                json.dump(plan, out, indent=2)
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0 if report["passed"] else 1
    except (ValueError, OSError, TypeError, KeyError, IndexError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
