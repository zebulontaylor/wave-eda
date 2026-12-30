#!/usr/bin/env python3
"""Select fixed and per-corner even clock divisors at zero capture phase."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from timing import window


def pulse_limits(summary, timing_hash, names):
    """Use the routed screen's 50% duty limits only with the matching timing input."""
    if summary["routed"] is not True or summary["sha256"]["timing.json"] != timing_hash:
        raise ValueError("need a routed summary matching the timing.json SHA-256")
    if not isinstance(summary["corners"], dict) or names != summary["corners"].keys():
        raise ValueError("timing and pulse corner sets differ")
    window.integer(summary["flops"], "flops", 1)
    limits = {}
    for name, corner in summary["corners"].items():
        if corner["slew_or_cap_violations"] is not False:
            raise ValueError(f"{name}: check slew and capacitance")
        pulse = corner["pulse"]
        window.integer(pulse["checks"], f"{name} pulse count", 1)
        if pulse["checks"] != 2 * summary["flops"]:
            raise ValueError(f"{name}: need both pulse checks for every clock pin")
        window.integer(pulse["min_period_ps"], f"{name} pulse floor", 1)
        limits[name] = pulse["min_period_ps"]
    return limits


def error(duration, jitter_ps, drift_ppm):
    return jitter_ps + window.ceil_div(duration * drift_ppm, 1_000_000)


def sweep(data, cycles, tick_ps, max_divisor, jitter_ps, drift_ppm, pulse_floor,
          directional_floor=0, accept=None, launch_margin_fs=None):
    bounds = window.solve(data, cycles)
    lower = max(bounds["min_period_ps"], directional_floor)
    upper = bounds["max_period_ps"]

    # Test actual codes. Rounding a continuous optimum could cross either bound.
    passing = []
    nominal_count = 0
    filtered = False
    launch_rejected = False
    for divisor in range(2, max_divisor + 1, 2):
        period = divisor * tick_ps
        if (not bounds["window_feasible"] or period < max(lower, pulse_floor or 0)
                or (upper is not None and period > upper)):
            continue
        nominal_count += 1
        delta = error(period, jitter_ps, drift_ppm)
        short, long = period - delta, period + delta
        half = period // 2
        short_half = half - error(half, jitter_ps, drift_ppm)
        if short_half < 1:
            continue
        margins = [short - lower]
        if upper is not None:
            margins.append(upper - long)
        if pulse_floor is not None:
            margins.append(2 * short_half - pulse_floor)
        if min(margins) >= 0:
            if accept is not None and not accept(period):
                filtered = True
                continue
            candidate = dict(divisor=divisor, period_ps=period, short_ps=short, long_ps=long,
                             short_half_ps=short_half, period_margin_ps=min(margins))
            if launch_margin_fs is not None:
                reserve = launch_margin_fs(period)
                if reserve <= 0:
                    launch_rejected = True
                    continue
                candidate["combined_margin_fs"] = min(reserve, 1000 * min(margins))
            passing.append(candidate)

    reason = None
    if not bounds["window_feasible"]:
        reason = "timing"
    elif upper is not None and directional_floor > upper:
        reason = "directional_pulse"
    elif upper is not None and (pulse_floor or 0) > upper:
        reason = "pulse"
    elif not nominal_count:
        reason = "divider_range_or_step"
    elif not passing and launch_rejected:
        reason = "launch_aperture"
    elif not passing:
        reason = "ocv" if filtered else "clock_guards"

    def detail(point):
        # Setup uses k short periods. Hold uses the k-1 long periods after
        # the next launch, so one-cycle hold is independent of this clock.
        checks = window.solve(data, cycles, period_ps=point["short_ps"])["checks"]
        checks["hold"] = window.solve(data, cycles, period_ps=point["long_ps"])["checks"]["hold"]
        return dict(point, checks=checks)

    # Keep the faster code on ties. A registered reference has no upper
    # period bound, so only its fastest legal setting is meaningful here.
    score = "combined_margin_fs" if launch_margin_fs is not None else "period_margin_ps"
    best = max(passing, key=lambda p: p[score], default=None) if cycles == 2 else None
    fastest = detail(passing[0]) if passing else None
    return dict(min_period_ps=lower, max_period_ps=upper, pulse_min_period_ps=pulse_floor,
                rejected_by=reason, nominal_codes=nominal_count,
                divisors=[p["divisor"] for p in passing],
                fastest=fastest, interior=detail(best) if best else None)


def select(timing, *, summary=None, layout=None, cycles=2, tick_ps=150, max_divisor=256,
           jitter_ps=5, drift_ppm=1000):
    """Read timing bytes and optionally a matching routed summary in bytes."""
    for key, value, minimum in (("cycles", cycles, 1), ("tick_ps", tick_ps, 1),
                                ("max_divisor", max_divisor, 2), ("jitter_ps", jitter_ps, 0),
                                ("drift_ppm", drift_ppm, 0)):
        window.integer(value, key, minimum)
    if cycles not in (1, 2) or max_divisor > 256 or max_divisor % 2 or drift_ppm >= 1_000_000:
        raise ValueError("need 1 or 2 cycles, an even maximum divisor <= 256 and drift < 1e6 ppm")

    data = json.loads(timing, object_pairs_hook=window.unique_keys)
    window.validate(data)
    if cycles == 2 and not data["corners"][0].get("internal"):
        raise ValueError("two-cycle selection requires internal timing checks")
    hashes = {"timing.json": sha256(timing).hexdigest()}
    limits = {}
    if layout is not None and summary is None:
        raise ValueError("--layout requires --summary")
    if summary is not None:
        hashes["summary.json"] = sha256(summary).hexdigest()
        report = json.loads(summary, object_pairs_hook=window.unique_keys)
        if layout is not None:
            report = report["layouts"][layout]
        limits = pulse_limits(report, hashes["timing.json"], {c["name"] for c in data["corners"]})

    clock = dict(cycles=cycles, tick_ps=tick_ps, max_divisor=max_divisor,
                 jitter_ps=jitter_ps, drift_ppm=drift_ppm)
    fixed = sweep(data, **clock, pulse_floor=max(limits.values(), default=None))
    corners = {c["name"]: sweep(dict(data, corners=[c]), **clock, pulse_floor=limits.get(c["name"]))
               for c in data["corners"]}
    return dict(sha256=hashes, layout=layout, clock=clock, phase_ps=0, uncertainty_ps=data["uncertainty_ps"],
                pulse_checked=bool(limits), fixed=fixed, per_corner=corners,
                calibrated_feasible=all(c["fastest"] for c in corners.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("timing", type=Path)
    pulse = parser.add_mutually_exclusive_group(required=True)
    pulse.add_argument("--summary", type=Path, help="matching routed summary.json with pulse limits")
    pulse.add_argument("--timing-only", action="store_true", help="skip clock pulse screening")
    parser.add_argument("--layout", help="read this layout from a saved multi-layout summary")
    parser.add_argument("--cycles", type=int, choices=(1, 2), default=2, help="capture edge index")
    parser.add_argument("--tick-ps", type=int, default=150, help="external reference period")
    parser.add_argument("--max-divisor", type=int, default=256, help="largest even divisor to test")
    parser.add_argument("--jitter-ps", type=int, default=5, help="extra period and half-period error")
    parser.add_argument("--drift-ppm", type=int, default=1000, help="absolute fractional duration error in ppm")
    parser.add_argument("--require", choices=("fixed", "calibrated"), default="fixed",
                        help="select the condition for a successful exit")
    args = parser.parse_args()
    try:
        result = select(args.timing.read_bytes(), summary=args.summary.read_bytes() if args.summary else None,
                        layout=args.layout, cycles=args.cycles, tick_ps=args.tick_ps, max_divisor=args.max_divisor,
                        jitter_ps=args.jitter_ps, drift_ppm=args.drift_ppm)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    passed = result["fixed"]["fastest"] if args.require == "fixed" else result["calibrated_feasible"]
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
