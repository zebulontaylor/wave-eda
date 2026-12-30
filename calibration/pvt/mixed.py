#!/usr/bin/env python3
"""Generate one set of decoder rows with separate clock periods for each layout."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration import autotune
from calibration.pvt.solve import PPM, ceil_div, choose, inputs
from calibration.pvt.table import assemble
from monitor import check
from variation.pvt import study

SOURCES = {"mixed4": "mixed.v", "mixed4r": "mixed_r3.v"}


def bank_margin(data, slack):
    """Displace the launch bank without changing the spacing of adjacent launches."""
    shift = ceil_div(data["bank_offset_fs"] * study.TARGET, PPM)
    adjusted = {k: v - shift if k in ("setup", "hold", *study.LAUNCH) else v
                for k, v in slack.items()}
    if min(adjusted.values()) < 0 or any(adjusted[k] <= 0 for k in study.LAUNCH):
        return None
    return min(adjusted.values())


def qualify(datapath, report, nominal):
    """Intersect the guarded nominal periods with all stressed data and launch checks."""
    design = report["design"]
    source = autotune.read(datapath)
    path = study.HERE / f"{design}.json"
    archive = autotune.read(path)
    if archive["sha256"] != report["sha256"]["datapath"] or archive["corners"].keys() != nominal.keys():
        raise ValueError(f"{design}: variation report does not match data path")
    report["sha256"]["variation"] = autotune.digest(path)
    report.update(data_ocv_ppm=study.TARGET, skew_ps=study.SKEW, launch_bank_ppm=study.TARGET)
    grids, scores, standard = {}, {}, {}
    for name, data in archive["corners"].items():
        study.verify_corner(design, source, name, data)
        sweep = study.sweep(data["rows"])
        legal = study.legal(sweep)
        if any(p not in nominal[name] for p in legal):
            raise ValueError(f"{name}: stressed period outside nominal grid")
        slacks = {p: study.slack(data, p) for p in legal}
        standard[name] = {p: min(s.values()) for p, s in slacks.items()}
        grids[name] = {p: m for p, s in slacks.items() if (m := bank_margin(data, s)) is not None}
        scores[name] = {p: sweep[p][0] for p in legal}
    return grids, scores, archive["corners"], standard


def build(datapath, taps, mismatch=0, *, variant="mixed4r", profile="default"):
    report, grids, supported, sensor, samples = inputs(datapath, taps, 4, mismatch)
    if profile != "default":
        if (profile, variant, report["design"]) != ("fastest", "mixed4r", "tile_r3"):
            raise ValueError("the fastest profile requires mixed4r and tile_r3")
        report["profile"] = profile
    monitor = autotune.read(taps)
    if monitor["source"] != SOURCES[variant]:
        raise ValueError("monitor report belongs to another sensor")
    check.check(monitor)
    report.update(monitor=variant, data_ocv_ppm=0, skew_ps=0, launch_bank_ppm=0)
    if report["design"] == "binary_dot":
        return assemble(report, grids, supported, sensor, samples)

    grids, scores, rows, standard = qualify(datapath, report, grids)
    # Both profiles require the same stressed clock grid. Changing the
    # ranking must also recompute margins and incorrect-request examples.
    rank = scores if profile == "default" else {n: {t: -t for t in opts} for n, opts in standard.items()}
    assemble(report, grids, supported, sensor, samples, rank)
    for entry in report["entries"]:
        p, names = entry["period_ps"], entry["corners"]
        best = choose(standard, names, rank)
        entry.update(data_limit_ppm=min(scores[n][p] for n in names),
                     standard_grid_ps=best["grid_ps"], unshifted_period_ps=best["period_ps"],
                     unshifted_limit_ppm=min(scores[n][best["period_ps"]] for n in names))
        for name in names:
            data = rows[name]
            slack = study.slack(data, p)
            shift = ceil_div(data["bank_offset_fs"] * study.TARGET, PPM)
            report["corners"][name].update(slack_fs=slack, data_limit_ppm=scores[name][p],
                                           bank_shift_fs=shift, shifted_pass=bank_margin(data, slack) is not None)
    for key in ("data_limit_ppm", "unshifted_limit_ppm"):
        report[key] = min((e[key] for e in report["entries"]), default=None)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("variant", choices=SOURCES)
    parser.add_argument("design", choices=study.DESIGNS)
    parser.add_argument("--profile", choices=("default", "fastest"), default="default",
                        help="fastest selects the shortest passing mixed4r period on tile_r3")
    parser.add_argument("--mismatch-ppm", default=0, type=int, help="independent sensor transit stress")
    parser.add_argument("--check", type=Path, help="verify a saved report instead of printing")
    args = parser.parse_args()
    try:
        result = build(study.DATAPATH / f"{args.design}.json",
                       study.MONITOR.with_name(f"{args.variant}.json"),
                       args.mismatch_ppm, variant=args.variant, profile=args.profile)
        if args.check:
            autotune.compare(args.check, result)
        else:
            print(json.dumps(result, indent=2))
        sys.exit(0 if result["feasible"] else 1)
    except (ValueError, TypeError, OSError, KeyError, AttributeError) as error:
        parser.error(str(error))
