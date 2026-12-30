"""Compare one-cycle paths on both sides of compact_cut15 with the mixed4r wave table."""

import argparse
import csv
from decimal import Decimal
import json
import math
import os
import subprocess
import sys

from variation import bounds as b
from variation.pvt import extract, study as s

HERE = s.HERE
CUT = b.PHYSICAL.parent / "wave-lab/reports/calibration/compact_cut15"
ANCHORS = HERE.parent / "results/compact_cut15_bounds.json"
LIBS = b.PHYSICAL / "pvt/lib/manifest.json"
TABLE = s.TABLE.parent / "mixed4r/tile_r3.json"
STA = b.PHYSICAL / "gate/export.tcl"


def measure(info, libs):
    """Export propagated timing, clock widths and raw SDF in a separate build."""
    route = b.PHYSICAL / info["route"]
    for name in ("routed.v", "routed.spef"):
        if b.digest(route / name) != info["source_sha256"][name]:
            raise ValueError(f"{name}: different register layout")
    for name in sorted(libs, key=lambda n: n not in b.CORNERS):
        lib = b.PHYSICAL / "build/pvt/lib" / libs[name]["file"]
        if b.digest(lib) != libs[name]["sha256"]:
            raise ValueError(f"wrong Liberty file for {name}")
        folder = HERE / "build/registered" / name
        folder.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, TOP=info["top"], NETLIST=str(route / "routed.v"), LIB=str(lib),
                   PARASITICS=str(route / "routed.spef"), INTERNAL="0", WAVE_CLOCK_PORT="clk")
        run = subprocess.run(["sta", "-no_init", "-exit", str(STA)], cwd=folder, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        (folder / "sta.log").write_text(run.stdout)
        if run.returncode or "Warning:" in run.stdout or "Error:" in run.stdout:
            raise ValueError(f"{name}: check {folder}/sta.log")


def libraries():
    return {n: spec for n, spec in b.read(LIBS)["corners"].items() if spec["in_range"]}


def extract_cut(name, info):
    sys.path[:0] = [str(b.PHYSICAL), str(b.PHYSICAL / "scripts")]
    from screen import check_annotation, check_pulses, endpoints

    folder = HERE / "build/registered" / name
    check_annotation(folder / "parasitics.rpt")
    if any((folder / file).read_text().strip() for file in ("limits.rpt", "min_period.rpt")):
        raise ValueError(f"{name}: electrical or period violations")
    launch, middle, final = (set(info[k]) for k in ("launches", "middles", "captures"))
    if (len(launch), len(middle), len(final), len(launch | middle | final)) != (64, 60, 40, 164):
        raise ValueError("unexpected register banks")
    clocks = {}
    for line in (folder / "clock.tsv").read_text().splitlines()[1:]:
        pin, early, late = line.split()
        if early != late or pin in clocks:
            raise ValueError(f"{name}: inconsistent clock at {pin}")
        clocks[pin] = Decimal(early) * 1000
    if set(clocks) != {pin + "/CLK" for pin in launch | middle | final}:
        raise ValueError(f"{name}: missing propagated register clocks")
    floor = math.floor(min(clocks.values())) - 1
    pulse = check_pulses(folder / "pulse.rpt", set(clocks), 20)
    if pulse["checks"] != 328:
        raise ValueError(f"{name}: incomplete clock width checks")
    path = folder / "paths.tsv"
    with path.open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            starts = launch if row["pin"][:-2] in middle else middle
            if not row["launch"].endswith("/Q") or row["launch"][:-2] not in starts:
                raise ValueError(f"{name}: wrong stage for {row['pin']}")
    pins = endpoints(path, {pin + "/D" for pin in middle | final})
    data = b.endpoint_rows(path, dict(endpoints=pins), floor, clocks, 20)
    data["pulse"] = [b.constraint(pulse["limiting_pin"] + ":" + pulse["polarity"],
                                  -1000 * pulse["min_period_ps"])]
    if name in b.CORNERS:
        ref = b.read(ANCHORS)["corners"][name[:2]]
        if (ref["rows"] != {k: b.envelope(v) for k, v in data.items()}
                or ref["clock_floor_ps"] != floor or pulse["checks"] != ref["checks"]["pulse"]):
            raise ValueError(f"{name}: upstream cells differ from the three-corner control")
    inputs, spread = extract.inputs(folder, info, 20, "raw.sdf")
    stages = {**inputs, "pulse": data["pulse"]}
    for k in ("setup", "hold"):
        for label, bank in (("mid", middle), ("out", final)):
            stages[label + "_" + k] = [r for r in data[k] if r["node"].split("/")[0] in bank]
    # The derate is fixed, so the worst row within each bank and check
    # remains the worst at every period. Keep the original fs coefficients.
    def rank(row):
        return row["offset_fs"] * b.PPM - s.TARGET * (row["early_fs"] + row["late_fs"]), row["node"]
    return dict(bank_offset_fs=spread, clock_floor_ps=floor,
                raw_sdf_sha256=b.digest(folder / "raw.sdf"),
                rows={k: min(v, key=rank) for k, v in stages.items()})


def margins(data, period, shifted):
    budget = s.budget(period)
    single = b.available(period, 1)
    shift = (data["bank_offset_fs"] * s.TARGET + b.PPM - 1) // b.PPM if shifted else 0
    result = {}
    for kind, row in data["rows"].items():
        if kind.startswith(("mid_", "out_")):
            available = single[kind.split("_")[1]]
        else:
            available = budget[kind]
        # Only the input bank moves in this sensitivity test. Midpoint
        # and final clock leaves stay fixed relative to one another.
        if kind.startswith(("mid_", "launch_")):
            available -= shift
        penalty = (s.TARGET * (row["early_fs"] + row["late_fs"]) + b.PPM - 1) // b.PPM
        result[kind] = available + row["offset_fs"] - penalty
    return result


def first(data, shifted):
    def passes(period):
        slack = margins(data, period, shifted)
        return all(v > 0 if k in s.LAUNCH else v >= 0 for k, v in slack.items())
    legal = [t for t in b.GRID if passes(t)]
    if not legal or legal != list(range(legal[0], b.GRID.stop, b.GRID.step)):
        raise ValueError("missing or nonmonotonic registered period grid")
    return legal[0]


def compare(raw):
    info = b.read(CUT / "manifest.json")
    if info["source_sha256"] != b.read(ANCHORS)["sha256"]:
        raise ValueError("the registered inputs differ from the three-corner control")
    sources = libraries()
    wave = b.read(HERE / "results.json")["tile_r3"]["corners"]
    table = b.read(TABLE)
    if (raw.keys() != sources.keys() or len(raw) != 14
            or sorted(n for g in table["entries"] for n in g["corners"]) != sorted(raw)):
        raise ValueError("inconsistent in-range cases")
    corners = {}
    for name, data in raw.items():
        if set(data["rows"]) != {"mid_setup", "mid_hold", "out_setup", "out_hold", "pulse", *s.LAUNCH}:
            raise ValueError(f"{name}: incomplete registered checks")
        t, shifted = first(data, False), first(data, True)
        if name in b.CORNERS:
            control = b.read(ANCHORS)["corners"][name[:2]]
            if t != control["fastest_ps_by_ppm"][str(s.TARGET)]:
                raise ValueError(f"{name}: different reference period")
        slack = margins(data, shifted, True)
        corners[name] = dict(pipe_ps=t, pipe_shifted_ps=shifted, shifted_slack_fs=slack,
                             lib_sha256=sources[name]["sha256"], **data)

    groups = []
    for g in table["entries"]:
        names = g["corners"]
        for key, field in (("grid_ps", "standard_grid_ps"), ("shifted_grid_ps", "grid_ps")):
            grid = sorted(set.intersection(*(set(wave[n][key]) for n in names)))
            if grid != g[field]:
                raise ValueError(f"{names}: mixed4r {field} changed")
        if g["period_ps"] not in g["grid_ps"]:
            raise ValueError(f"{names}: invalid programmed period")
        groups.append(dict(counts=g["counts"], corners=names,
                           pipe_ps=max(corners[n]["pipe_ps"] for n in names),
                           pipe_shifted_ps=max(corners[n]["pipe_shifted_ps"] for n in names),
                           r3_ps=min(g["standard_grid_ps"]), r3_shifted_ps=min(g["grid_ps"]),
                           programmed_ps=g["period_ps"]))
    hashes = dict(manifest=b.digest(CUT / "manifest.json"), anchors=b.digest(ANCHORS),
                  libraries=b.digest(LIBS), table=b.digest(TABLE), results=b.digest(HERE / "results.json"),
                  export=b.digest(STA), timing=b.digest(b.PHYSICAL / "scripts/measure.tcl"))
    return dict(fixed_ps=max(g["pipe_shifted_ps"] for g in groups), groups=groups,
                launch_bits=64, midpoint_bits=60, capture_bits=40, pins_per_transition=100,
                clock_width_checks=328, data_ppm=s.TARGET, skew_ps=s.SKEW, jitter_ps=5,
                drift_ppm=1000, step_ps=100, uncertainty_ps=20, sha256=hashes, corners=corners)


def verify_fastest(groups):
    """Check the faster table against the original decoder and signed timing rows."""
    from variation.pvt.mixed import checks, last_pass

    fast = b.read(TABLE.with_name("tile_r3_fastest.json"))
    original = b.read(TABLE)
    if (fast["profile"] != "fastest" or fast["sha256"] != original["sha256"]
            or not fast["feasible"] or fast["rejected"] != original["rejected"]):
        raise ValueError("wrong fastest table inputs or controls")
    data = b.read(HERE / "tile_r3.json")["corners"]
    minimum = {}
    joint = b.PPM
    for ref, entry, choice in zip(original["entries"], fast["entries"], groups, strict=True):
        t = entry["period_ps"]
        if (any(entry[k] != ref[k] for k in ("clk_code", "counts", "corners", "grid_ps"))
                or t != choice["r3_shifted_ps"]):
            raise ValueError(f"{entry['counts']}: changed decoder or incorrect period")
        margins_fs = []
        for name in entry["corners"]:
            joint = min(joint, last_pass(data[name], t, bank=True))
            slacks = checks(data[name], t, s.TARGET, bank=True)
            for kind, row in slacks.items():
                if not row["passed"]:
                    raise ValueError(f"{name}: failed {kind} at {t} ps")
                margins_fs.append(row["slack_fs"])
                minimum[kind] = min(minimum.get(kind, row["slack_fs"]), row["slack_fs"])
        if min(margins_fs) != entry["margin_fs"]:
            raise ValueError(f"{entry['counts']}: different joint timing margin")
    return joint, minimum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="replay the saved bounds without OpenSTA")
    args = parser.parse_args()
    if args.check:
        report = b.read(HERE / "registered.json")
        keys = ("bank_offset_fs", "clock_floor_ps", "raw_sdf_sha256", "rows")
        raw = {n: {k: data[k] for k in keys} for n, data in report["corners"].items()}
        if compare(raw) != report:
            parser.error("different grouped timing or input hashes")
        ppm, slacks = verify_fastest(report["groups"])
        print("Verified both register stages and 11 mixed4r choices at 14 PVT points")
        print(f"Fastest wave profile, joint limit {ppm} ppm, minimum slacks in fs {slacks}")
    else:
        info = b.read(CUT / "manifest.json")
        libs = libraries()
        measure(info, libs)
        print(json.dumps(compare({n: extract_cut(n, info) for n in libs}), indent=2))


if __name__ == "__main__":
    main()
