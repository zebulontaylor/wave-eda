"""Audit alternate fixed-reference tables by searching the timing inequalities directly."""

import argparse
import json

from calibration.pvt import solve
from calibration.pvt.probes import common, groups
from variation import bounds as b
from variation.pvt import study as s

VARIANTS = ("mixed4", "mixed4r")


def checks(data, t, ppm, skew=s.SKEW, bank=False):
    clocks = s.budget(t, skew)
    if bank:
        extra = (data["bank_offset_fs"] * ppm + b.PPM - 1) // b.PPM
        for k in (*s.LAUNCH, "setup", "hold"):
            clocks[k] -= extra
    rows = b.margins(data["rows"], clocks, ppm, ppm)
    for k in s.LAUNCH:
        rows[k]["passed"] = rows[k]["slack_fs"] > 0
    return rows


def last_pass(data, period, bank=False):
    """Independent check of the algebraic ppm cutoff by monotone search."""
    lo, hi = -1, b.PPM
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if all(row["passed"] for row in checks(data, period, mid, bank=bank).values()):
            lo = mid
        else:
            hi = mid
    return lo


def profile(data, nominal, names):
    """Find period sets with and without the optional bank movement.

    The table qualifies a period with bank movement, then ranks the
    survivors by data variation alone. Also test varying both together.
    """
    options = sorted(common(nominal, names))
    caps = {t: min(last_pass(data[n], t) for n in names) for t in options}
    joint = {t: min(last_pass(data[n], t, bank=True) for n in names) for t in options}
    usable = [t for t in options if joint[t] >= s.TARGET]
    selected = max(usable, key=caps.get, default=None)
    best = max(options, key=joint.get, default=None)
    return dict(standard_grid_ps=[t for t in options if caps[t] >= s.TARGET],
                grid_ps=usable, period_ps=selected, unshifted_period_ps=max(options, key=caps.get, default=None),
                unshifted_limit_ppm=max(caps.values(), default=-1),
                data_limit_ppm=caps.get(selected), joint_limit_ppm=joint.get(selected),
                joint_best_ps=best, joint_best_ppm=joint.get(best, -1))


def evaluate(monitor, design, table_path=None):
    source = s.DATAPATH / f"{design}.json"
    path = s.HERE / f"{design}.json"
    archive = b.read(path)
    if archive["sha256"] != b.digest(source):
        raise ValueError(f"{design}: stale timing")
    data = archive["corners"]
    _, nominal, names, _, samples = solve.inputs(source, monitor, 4, 0)
    signatures = {n: tuple(samples[n]["capture_cycles"]) for n in names}
    choices = [dict(counts=list(counts), corners=list(part), **profile(data, nominal, part))
               for counts, part in sorted(groups(names, signatures).items())]
    conflicts = [c for c in choices if not c["grid_ps"]]
    result = dict(readings=len(choices), conflicts_5pct=conflicts,
                  data_only_ppm=min(c["unshifted_limit_ppm"] for c in choices),
                  joint_best_ppm=min(c["joint_best_ppm"] for c in choices))
    if not conflicts:
        result.update(joint_best_ps=[c["joint_best_ps"] for c in choices],
                      selected_data_ppm=min(c["data_limit_ppm"] for c in choices),
                      selected_joint_ppm=min(c["joint_limit_ppm"] for c in choices))
    if table_path is None:
        return dict(result, choices=choices)

    required = 0 if design == "binary_dot" else s.TARGET
    skew = s.SKEW if required else 0
    table = b.read(table_path)
    if (table["design"] != design or table["reference_ps"] != 10000 or table["hold_cycles"] != 13
            or table["sha256"]["datapath"] != b.digest(source) or table["sha256"]["taps"] != b.digest(monitor)
            or table["data_ocv_ppm"] != required or table["skew_ps"] != skew
            or table["launch_bank_ppm"] != required or (required and table["sha256"]["variation"] != b.digest(path))
            or table["feasible"] != (not conflicts if required else True)):
        raise ValueError(f"{design}: invalid controller settings")
    result.update(table_sha256=b.digest(table_path), data_ppm=required)
    if not table["feasible"]:
        if table["entries"] or [e["counts"] for e in table["conflicts"]] != [c["counts"] for c in conflicts]:
            raise ValueError(f"{design}: the conflicts differ")
        return result

    minimum = {}
    keys = ["counts", "corners"]
    if required:
        keys.extend(("standard_grid_ps", "grid_ps", "period_ps", "data_limit_ppm",
                     "unshifted_period_ps", "unshifted_limit_ppm"))
    for code, (choice, entry) in enumerate(zip(choices, table["entries"], strict=True), 1):
        period = entry["period_ps"]
        if entry["clk_code"] != code or any(entry[k] != choice[k] for k in keys):
            raise ValueError(f"{design}: incorrect selection at {entry['counts']}")
        if not required:
            nominal_grid = sorted(common(nominal, choice["corners"]))
            best = max(nominal_grid, key=lambda t: min(nominal[n][t] for n in choice["corners"]))
            if period != best or entry["grid_ps"] != nominal_grid:
                raise ValueError(f"{design}: incorrect nominal choice at {entry['counts']}")
        worst = []
        for name in choice["corners"]:
            slacks = checks(data[name], period, required, skew, bank=bool(required))
            if not all(row["passed"] for row in slacks.values()):
                raise ValueError(f"{design}: illegal selection for {name}")
            for key, row in slacks.items():
                worst.append(row["slack_fs"])
                if key not in minimum or row["slack_fs"] < minimum[key]["slack_fs"]:
                    minimum[key] = dict(corner=name, period_ps=period, node=row["node"],
                                        slack_fs=row["slack_fs"])
        if required and min(worst) != entry["margin_fs"]:
            raise ValueError(f"{design}: wrong guarded margin at {entry['counts']}")
    return dict(result, minimum=minimum)


def sensor_limit(monitor):
    """Search the integer mismatch cutoff while keeping the primary counts fixed."""
    samples = b.read(monitor)["corners"]
    passing = {n: tuple(sample["capture_cycles"]) for n, sample in samples.items() if sample["in_range"]}
    clock = solve.clock(10000, 5, 1000)
    lo, hi = -1, b.PPM
    while hi - lo > 1:
        mid = (lo + hi) // 2
        for name, counts in passing.items():
            sample = samples[name]
            pulse = sample["pulse"]["min_period_ps"]
            measured = solve.count(solve.bounds(sample, 20, mid, 4), pulse, clock)
            if not measured or measured[0] != counts:
                hi = mid
                break
        else:
            lo = mid
    return lo


def compare(variant):
    monitor = s.MONITOR.with_name(variant + ".json")
    folder = s.TABLE.parent / variant
    ppm = sensor_limit(monitor)
    if any(b.read(folder / f"{d}.json")["supported_limit_ppm"] != ppm for d in s.DESIGNS):
        raise ValueError(f"{variant}: sensor tolerance differs")
    return dict(monitor_sha256=b.digest(monitor), sensor_ppm=ppm,
                layouts={d: evaluate(monitor, d, folder / f"{d}.json") for d in s.DESIGNS})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    results = {v: compare(v) for v in VARIANTS}
    if args.check:
        if results != b.read(s.HERE / "mixed.json"):
            parser.error("different alternate monitors or clock choices")
        print("Verified alternate fixed-reference tables against all three layouts")
    else:
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
