"""Sweep local delay variation at the characterized SKY130 operating points."""

import argparse
import json
from pathlib import Path

from calibration.pvt.probes import common, minimum_periods
from variation import bounds as b

HERE = Path(__file__).resolve().parent
DATAPATH = b.PHYSICAL / "pvt/datapath"
MONITOR = b.PHYSICAL / "pvt/monitor/bounds.json"
VALIDATION = b.PHYSICAL.parent / "wave-lab/reports/calibration/robust/validation"
TABLE = HERE.parents[1] / "calibration/pvt/table.json"
TILE = "tile_cm3100"
DESIGNS = TILE, "binary_dot", "tile_r3"
SKEW, TARGET = 20, 50_000
LAUNCH = ("launch_setup", "launch_hold")


def budget(t, skew=SKEW):
    result = b.available(t, 2, skew_ps=skew)
    half = t // 2
    after = 1000 * (half - b.error(half, 5, 1000) - skew)
    return dict(result, launch_setup=after - 1000 * b.error(t, 5, 1000), launch_hold=after)


def tolerance(rows, clocks):
    """Largest passing symmetric ppm, with strict launch and branch separation."""
    limit = (b.PPM - 1, "range", "")
    for kind, group in rows.items():
        # The launch penalty rounds up to a whole fs before testing > 0.
        # A branch needs strictly positive unrounded separation.
        reserve = b.PPM if kind in LAUNCH else int(kind == "directional")
        for row in group:
            intercept = (clocks[kind] + row["offset_fs"]) * b.PPM - reserve
            if intercept < 0:
                return None
            slope = row["early_fs"] + row["late_fs"]
            if slope:
                limit = min(limit, (intercept // slope, kind, row["node"]))
    return limit


def sweep(rows, skew=SKEW):
    return {t: cap for t in b.GRID if (cap := tolerance(rows, budget(t, skew))) is not None}


def verify_corner(design, source, name, data):
    """Recover each original bound and its guarded grid before adding skew."""
    spec = source["corners"][name]
    rows = data["rows"]
    counts = dict(setup=2 * source["capture_bits"], hold=2 * source["capture_bits"],
                  pulse=source["pulse_checks"], internal=source["internal_pins"],
                  directional=data["checks"]["directional"],
                  launch_setup=2 * source["launch_bits"], launch_hold=2 * source["launch_bits"])
    if (counts != data["checks"] or counts["directional"] < counts["internal"]
            or counts["directional"] % 2
            or spec["slew_or_cap_violations"] or data["clock_floor_ps"] <= 0
            or data["bank_offset_fs"] < 0 or rows.keys() != counts.keys()):
        raise ValueError(f"{name}: incomplete graph")
    original = dict(setup=-1000 * spec["setup_ps"], hold=1000 * spec["max_period_ps"],
                    pulse=-1000 * spec["pulse_min_period_ps"], internal=-1000 * spec["internal_ps"],
                    directional=-spec["directional_threshold_fs"] - 20000,
                    launch_setup=-spec["launch_setup_fs"], launch_hold=-spec["launch_hold_fs"])
    for k, group in rows.items():
        if (not group or len(group) > counts[k] or group != b.envelope(group)
                or min(r["offset_fs"] for r in group) != original[k]):
            raise ValueError(f"{name}: wrong {k} envelope")
        for r in group:
            for key in ("early_fs", "late_fs"):
                b.window.integer(r[key], key, 0)
    if list(sweep(rows, 0)) != spec["grid_ps"]:
        raise ValueError(f"{name}: different nominal grid")
    if name in b.CORNERS and design != "binary_dot":
        if design == TILE:
            ref = HERE.parent / "results/tile_cm3100_bounds.json"
        else:
            ref = VALIDATION / design / "bounds.json"
        anchor = b.read(ref)["corners"][name[:2]]
        for k in ("rows", "checks"):
            if anchor[k] != {tag: v for tag, v in data[k].items() if tag not in LAUNCH}:
                raise ValueError(f"{name}: {design} {k} differ from control")


def point(grid, t):
    if t not in grid:
        return None
    ppm, check, node = grid[t]
    return dict(period_ps=t, ppm=ppm, check=check, node=node)


def legal(grid):
    return [t for t, cap in grid.items() if cap[0] >= TARGET]


def slack(data, t):
    return {k: row["slack_fs"] for k, row in b.margins(
        data["rows"], budget(t), TARGET, TARGET).items()}


def summarize(data, grid, period):
    best = max(grid, key=lambda t: grid[t][0])
    candidates = legal(grid)
    offset = data["bank_offset_fs"]
    shift = (offset * TARGET + b.PPM - 1) // b.PPM
    # One extra launch-bank shift changes the input and capture apertures.
    # Adjacent launches have the same shift at internal points.
    shifted = []
    for t in candidates:
        s = slack(data, t)
        if min(s["setup"], s["hold"]) >= shift and min(s[k] for k in LAUNCH) > shift:
            shifted.append(t)
    return dict(nominal=point(grid, period), best=point(grid, best),
                best_slack_fs=slack(data, best), grid_ps=candidates, bank_shift_fs=shift,
                shifted_grid_ps=shifted)


def verify_r3(name, data, candidates):
    ref = b.read(VALIDATION / "tile_r3/validation.json")["corners"][name[:2]]
    t = ref["evaluated_ps"]
    slacks = slack(data, t)
    expected = {k: row["slack_fs"] for k, row in ref["checks"].items()}
    expected.update(launch_setup=ref["launch"]["setup_fs"], launch_hold=ref["launch"]["hold_fs"])
    if (slacks != expected or candidates != ref["legal_ps"]
            or data["bank_offset_fs"] != ref["extra_shift"]["max_offset_fs"]):
        raise ValueError(f"{name}: different launch or data checks from tile_r3 validation")


def group(entry, grids):
    names = entry["corners"]
    choices = sorted(common(grids, names))
    selected = entry["period_ps"]
    cap = {t: min((grids[n][t][0], n, *grids[n][t][1:]) for n in names) for t in choices}
    best = max(choices, key=lambda t: cap[t][0], default=None)
    return dict(counts=entry["counts"], corners=names, selected_ps=selected,
                selected_ppm=cap[selected][0] if selected in cap else None,
                best_ps=best, best_ppm=cap[best][0] if best else None,
                limiting=list(cap[best][1:]) if best else None, grid_ps=legal(cap))


def measure_groups(choices, grids, monitor, readings):
    """Derive a common bound for each measured signature, keeping the data grids fixed."""
    from variation.pvt import probe

    samples = b.read(monitor)["corners"]
    periods = {tuple(e["counts"]): e["period_ps"] for e in readings["entries"]}
    ppm = readings["supported_limit_ppm"]
    signatures = {}
    for name in choices:
        key = tuple(readings["corners"][name]["counts"])
        signatures.setdefault(key, []).append(name)
    entries = []
    for counts, names in sorted(signatures.items()):
        entry = group(dict(counts=list(counts), corners=sorted(names),
                           period_ps=periods.get(counts)), grids)
        if not entry["grid_ps"] and all(choices[n] for n in names):
            entry["extra_rise"] = probe.split(samples, sorted(names), choices, ppm)
        entries.append(entry)
    return dict(sensor_ppm=ppm, groups=entries,
                paired_gap_ps=probe.gaps(samples, "ff_n40C_1v65", "tt_025C_1v80"))


def monitor_report(datapath, table_path, monitor, choices, grids):
    from calibration.pvt import table as lookup

    readings = b.read(table_path)
    if readings != lookup.build(datapath, monitor):
        raise ValueError(f"{table_path}: different nominal controller readings")
    guarded = lookup.build(datapath, monitor, readings["supported_limit_ppm"])
    if (set(guarded["unstable"]).intersection(choices) or guarded["possible_false_accepts"]
            or guarded["entries"] != readings["entries"]):
        raise ValueError(f"{table_path}: unstable monitor observations")
    return dict(table_sha256=b.digest(table_path),
                **measure_groups(choices, grids, monitor, readings))


def add_shifted_grids(entries, shifted):
    """Attach the common shifted codes and return the smallest period sets."""
    leaves = []
    for entry in entries:
        extra = entry.get("extra_rise")
        leaves.extend(extra["entries"] if extra else [entry])
    for leaf in leaves:
        leaf["shifted_grid_ps"] = sorted(common(shifted, leaf["corners"]))
    return {k: minimum_periods({i: leaf[key] for i, leaf in enumerate(leaves)})
            for k, key in (("periods_ps", "grid_ps"), ("shifted_ps", "shifted_grid_ps"))}


def evaluate(design, folder=HERE):
    source_path = DATAPATH / f"{design}.json"
    source = b.read(source_path)
    path = folder / f"{design}.json"
    archive = b.read(path)
    if (b.digest(source_path) != archive["sha256"]
            or archive["corners"].keys() != source["corners"].keys()):
        raise ValueError(f"{design}: unexpected timing inputs")
    corners, grids = {}, {}
    for name, data in archive["corners"].items():
        verify_corner(design, source, name, data)
        spec = source["corners"][name]
        grids[name] = sweep(data["rows"])
        item = summarize(data, grids[name], spec["period_ps"])
        corners[name] = dict(in_range=spec["in_range"], **item)
        if design == "tile_r3" and name in b.CORNERS:
            verify_r3(name, data, item["grid_ps"])
    supported = {n: row["grid_ps"] for n, row in corners.items() if row["in_range"]}
    if len(corners) != 16 or len(supported) != 14:
        raise ValueError(f"{design}: wrong PVT coverage")
    primary = TABLE if design == TILE else TABLE.with_name(f"{design}.json")
    result = dict(rows_sha256=b.digest(path), corners=corners, ideal_cover_ps=minimum_periods(supported),
                  **monitor_report(source_path, primary, MONITOR, supported, grids))
    shifted = {n: corners[n]["shifted_grid_ps"] for n in supported}
    result["conditional"] = add_shifted_grids(result["groups"], shifted)
    alternate = {TILE: "tap4.json", "binary_dot": "tap4_binary.json"}.get(design)
    if alternate:
        result["tap4"] = monitor_report(source_path, TABLE.with_name(alternate),
                                        MONITOR.with_name("tap4.json"), supported, grids)
        result["tap4"]["conditional"] = add_shifted_grids(result["tap4"]["groups"], shifted)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    results = {d: evaluate(d) for d in DESIGNS}
    if args.check:
        if results != b.read(HERE / "results.json"):
            parser.error("saved results differ from the recomputed bounds")
        print(f"Verified {len(results)} layouts, 16 operating points each")
    else:
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
