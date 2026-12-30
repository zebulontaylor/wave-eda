"""Compare measured strobe settings with fixed and free phase on archived tiles."""

import argparse
import json
from pathlib import Path

from calibration import autotune, programmable
from variation.pareto import sweep


def compare(archive, strobe):
    """Keep the archived per-pin costs and drive each input from its unshifted reference."""
    original = {(r["design"], r["corner"], r["guard_ppm"], r["k"], r["phase_mode"]): r["period_ps"]
                for r in archive["rows"] if r["family"] == "wave" and r["grid_ps"] == 100}
    inputs = autotune.read(sweep.HERE / "inputs.json")
    rows = []
    for design, layout in inputs.items():
        if layout["family"] != "wave":
            continue
        for corner, point in layout["corners"].items():
            for ppm in (0, sweep.STRESS):
                need = sweep.requirements(point, ppm)
                nodes = {key: sweep.winner(group, ppm)["node"] for key, group in point["rows"].items()}
                # The archived launch_* checks move with the capture edge.
                # The input_* checks already use a fixed reference.
                for key in sweep.INPUT:
                    if key in need:
                        launch = key.replace("input_", "launch_")
                        need[launch] = need.pop(key)
                        nodes[launch] = nodes.pop(key)
                fixed_drive = {key.replace("launch_", "input_"): value for key, value in need.items()}
                codes = programmable.settings(strobe, corner, -point["rows"]["pulse"][0]["offset_fs"] // 1000,
                                              ppm)
                for k in (2, 3):
                    clock = dict(step_ps=100, jitter_ps=5, drift_ppm=1000, capture_cycles=k, margin_ps=0)
                    result = programmable.sweep(need, nodes, codes, clock)
                    key = (design, corner, ppm, k)
                    fixed = (result["fixed"] or {}).get("period_ps")
                    if fixed != original[key + ("fixed",)]:
                        raise ValueError(f"{key}: fixed period disagrees with the archive")
                    intervals, _ = sweep.bands(fixed_drive, k, True)
                    grid = sweep.grid(intervals, 100)
                    free = grid[0][0] if grid else None
                    chosen = result["point"]
                    if chosen and (free is None or chosen["period_ps"] < free):
                        raise ValueError(f"{key}: strobe beats the free-phase bound")
                    best = chosen or result["closest"]
                    rows.append(dict(design=design, corner=corner, ppm=ppm, k=k, fixed_ps=fixed,
                                     archive_free_ps=original[key + ("free",)], free_ps=free,
                                     strobe_ps=chosen["period_ps"] if chosen else None,
                                     code=best["code"], phase_ps=best["phase_ps"], margin_fs=best["margin_fs"],
                                     limiting_check=best["limiting_check"],
                                     closest_ps=best["period_ps"] if chosen is None else None))
    return rows


def summarize(rows):
    """Count layouts with a single capture index and settings for all three corners."""
    summary = []
    for ppm in (0, sweep.STRESS):
        for k in (2, 3):
            group = [r for r in rows if r["ppm"] == ppm and r["k"] == k]
            for mode in ("fixed", "strobe", "free", "archive_free"):
                key = mode + "_ps"
                periods = {}
                for row in group:
                    if row[key]:
                        periods.setdefault(row["design"], {})[row["corner"]] = row[key]
                passing = {design: times for design, times in periods.items() if len(times) == 3}
                fastest = min(passing, key=lambda d: (passing[d]["tt"], d), default=None)
                summary.append(dict(ppm=ppm, k=k, mode=mode, layouts=len(passing),
                                    fastest_tt=fastest, periods_ps=passing.get(fastest)))
    return summary


def report(path):
    from strobe.check import check

    strobe = autotune.read(path)
    check(strobe)
    archive = sweep.check()
    for layout in autotune.read(sweep.HERE / "inputs.json").values():
        for name in autotune.CORNERS.values():
            lib = f"sky130_fd_sc_hd__{name}.lib"
            if strobe["sha256"][lib] != layout["sha256"][lib]:
                raise ValueError(f"{name}: strobe and archive libraries differ")
    rows = compare(archive, strobe)
    return dict(sha256={"strobe.json": autotune.digest(path),
                        "inputs.json": autotune.digest(sweep.HERE / "inputs.json"),
                        "results.json": autotune.digest(sweep.HERE / "results.json")},
                step_ps=100, jitter_ps=5, drift_ppm=1000, summary=summarize(rows), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strobe", type=Path, default=autotune.PHYSICAL / "strobe/results.json")
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    result = report(args.strobe)
    if args.check:
        autotune.compare(args.check, result)
        print(json.dumps(result["summary"], indent=2))
    else:
        print(json.dumps(result, separators=(",", ":")).replace('{"design":', '\n{"design":'))


if __name__ == "__main__":
    main()
