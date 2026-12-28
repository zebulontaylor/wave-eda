#!/usr/bin/env python3
"""Find the integer-picosecond period window of a wave-pipelined region."""

import argparse
import json
from pathlib import Path


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def fields(obj, path, required, optional=()):
    if not isinstance(obj, dict):
        raise ValueError(f"{path} must be an object")
    missing = set(required) - obj.keys()
    extra = obj.keys() - set(required) - set(optional)
    if missing:
        raise ValueError(f"{path} missing {sorted(missing)}")
    if extra:
        raise ValueError(f"{path} has unknown fields {sorted(extra)}")


def integer(value, path, minimum=None):
    if type(value) is not int:
        raise ValueError(f"{path} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{path} must be at least {minimum}")


def named_rows(rows, path, required, optional=(), allow_empty=False):
    if not isinstance(rows, list) or (not rows and not allow_empty):
        raise ValueError(f"{path} must be a {'nonempty ' if not allow_empty else ''}list")
    names = set()
    for i, row in enumerate(rows):
        label = f"{path}[{i}]"
        fields(row, label, ("name", *required), optional)
        name = row["name"]
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError(f"{label}.name must be a nonempty, trimmed string")
        if name in names:
            raise ValueError(f"{path} repeats {name!r}")
        names.add(name)
        yield label, row


def validate(data):
    fields(data, "input", ("corners", "uncertainty_ps"))
    integer(data["uncertainty_ps"], "uncertainty_ps", 0)
    expected = {}
    for path, corner in named_rows(data["corners"], "corners", ("endpoints",), ("internal",)):
        for group, margins in (("endpoints", ("setup_ps", "hold_ps")), ("internal", ("guard_ps",))):
            pins = set()
            times = ("early_ps", "late_ps", *margins)
            rows = named_rows(corner.get(group, []), f"{path}.{group}", times,
                              allow_empty=group == "internal")
            for label, row in rows:
                pins.add(row["name"])
                for key in times:
                    integer(row[key], f"{label}.{key}", None if key in ("setup_ps", "hold_ps") else 0)
                if row["early_ps"] > row["late_ps"]:
                    raise ValueError(f"{label}.early_ps exceeds late_ps")
            first = expected.setdefault(group, pins)
            if pins != first:
                raise ValueError(f"{path}.{group} differs from first corner "
                                 f"(missing {sorted(first - pins)}, extra {sorted(pins - first)})")


def ceil_div(n, d):
    return -(-n // d)


def solve(data, cycles, phase_ps=0, period_ps=None):
    """Intersect all bounds, then check the requested period or the lower bound."""
    validate(data)
    integer(cycles, "cycles", 1)
    integer(phase_ps, "phase_ps")
    if period_ps is not None:
        integer(period_ps, "period_ps", 1)
    u = data["uncertainty_ps"]
    corners = data["corners"]
    endpoints = [(c["name"], pin) for c in corners for pin in c["endpoints"]]
    internal = [(c["name"], pin) for c in corners for pin in c.get("internal", [])]

    # The coefficient of T is constant within each check, so the same pin
    # limits that check for every period. Keep its name with the bound.
    setup = max((p["late_ps"] + p["setup_ps"] + u, c, p["name"]) for c, p in endpoints)
    hold = min((p["early_ps"] - p["hold_ps"] - u, c, p["name"]) for c, p in endpoints)
    separation = max(((p["late_ps"] - p["early_ps"] + p["guard_ps"] + u, c, p["name"])
                      for c, p in internal), default=None)

    # Both the period and the elapsed launch-to-capture time must be positive.
    earliest_capture = max(1, setup[0])
    separation_floor = max(1, separation[0]) if separation else 1
    lower = max(separation_floor, ceil_div(earliest_capture - phase_ps, cycles))
    # The next launch is only one period later, even for k > 1.
    hold_budget = hold[0] - phase_ps
    upper = hold_budget // (cycles - 1) if cycles > 1 else None
    window_ok = lower <= upper if cycles > 1 else hold_budget >= 0

    t = lower if period_ps is None else period_ps
    capture = cycles * t + phase_ps
    # At fixed T, intersect the allowed capture offsets across all endpoints.
    min_phase = earliest_capture - cycles * t
    max_phase = hold[0] - (cycles - 1) * t

    def check(limit, slack):
        return {"corner": limit[1], "node": limit[2], "slack_ps": slack}

    checks = {
        "setup": check(setup, capture - setup[0]),
        "hold": check(hold, t + hold[0] - capture),
    }
    if separation:
        checks["internal"] = check(separation, t - separation[0])
    if capture < 1:
        checks["positive_capture"] = {"slack_ps": capture - 1}
    worst = min(checks, key=lambda key: checks[key]["slack_ps"])
    return {
        "cycles": cycles,
        "phase_ps": phase_ps,
        "uncertainty_ps": u,
        "evidence": "endpoints_and_listed_internal_nodes" if internal else "endpoints_only",
        "window_feasible": window_ok,
        "min_period_ps": lower,
        "max_period_ps": upper,
        "min_period_any_phase_ps": max(separation_floor, earliest_capture - hold[0]),
        "evaluated_period_ps": t,
        "capture_ps": capture,
        "phase_window": {
            "min_phase_ps": min_phase,
            "max_phase_ps": max_phase,
            "feasible": min_phase <= max_phase and t >= separation_floor,
        },
        "feasible": checks[worst]["slack_ps"] >= 0,
        "worst_check": worst,
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path, help="timing bounds in JSON")
    parser.add_argument("--cycles", required=True, type=int, help="capture edge index, starting at 1")
    parser.add_argument("--phase-ps", type=int, default=0, help="signed capture offset (default 0)")
    parser.add_argument("--period-ps", type=int, help="test this period instead of the lower bound")
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
        result = solve(data, args.cycles, args.phase_ps, args.period_ps)
    except (ValueError, OSError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return 0 if result["feasible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
