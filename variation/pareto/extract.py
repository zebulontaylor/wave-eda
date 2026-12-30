"""Reduce each frozen 2×2 gate export to the checks needed for a depth sweep."""

import argparse
import csv
from decimal import Decimal
import json
import math
from pathlib import Path
import sys

from variation import bounds as b
from variation.pvt.extract import inputs

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
SYS = b.PHYSICAL.parent
STRESS = 50_000


def registered(route, info, summary):
    """Separate paths from the launch bank so only those pay for its displacement."""
    from screen import check_annotation, check_pulses, endpoints

    launch, middle, final = (set(info[k]) for k in ("launches", "middles", "captures"))
    all_pins = launch | middle | final
    if len(all_pins) != summary["flops"]:
        raise ValueError("unexpected register count")
    out = {}
    measured = {c["name"]: c for c in b.read(route / "timing.json")["corners"]}
    for name in b.CORNERS:
        folder = route / name
        if not (folder / "clock.tsv").exists():
            folder = b.PHYSICAL / "build/gate" / info["design"] / name[:2]
        check_annotation(folder / "parasitics.rpt")
        if any((folder / file).read_text().strip() for file in ("limits.rpt", "min_period.rpt")):
            raise ValueError(f"{name}: electrical or period violations")
        clocks = {}
        for line in (folder / "clock.tsv").read_text().splitlines()[1:]:
            pin, early, late = line.split()
            if early != late or pin in clocks:
                raise ValueError(f"{name}: inconsistent clock at {pin}")
            clocks[pin] = Decimal(early) * 1000
        if set(clocks) != {pin + "/CLK" for pin in all_pins}:
            raise ValueError(f"{name}: missing propagated clocks")
        floor = math.floor(min(clocks.values())) - 1
        pulse = check_pulses(folder / "pulse.rpt", set(clocks), 20)
        if pulse != summary["corners"][name]["pulse"]:
            raise ValueError(f"{name}: changed pulse widths")
        path = folder / "paths.tsv"
        first = {}
        with path.open() as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                src, pin = row["launch"][:-2], row["pin"]
                if (not row["launch"].endswith("/Q") or src not in launch | middle
                        or first.setdefault(pin, src in launch) != (src in launch)):
                    raise ValueError(f"{name}: inconsistent stage at {pin}")
        pins = endpoints(path, {pin + "/D" for pin in middle | final})
        if measured[name]["endpoints"] != pins:
            raise ValueError(f"{name}: changed endpoint timing")
        data = b.endpoint_rows(path, measured[name], floor, clocks, 20)
        rows = {"pulse": [b.constraint(pulse["limiting_pin"] + ":" + pulse["polarity"],
                                       -1000 * pulse["min_period_ps"])]}
        for key in ("setup", "hold"):
            for prefix, moved in (("first_", True), ("rest_", False)):
                rows[prefix + key] = [r for r in data[key] if first[r["node"].split(":")[0]] == moved]
        counts = {key: len(group) for key, group in rows.items()}
        counts["pulse"] = pulse["checks"]
        out[name[:2]] = dict(rows=rows, checks=counts, clock_floor_ps=floor)
    return out


def wave(gate, hashes, reuse):
    if reuse:
        archive = SYS / "wave-lab/reports/calibration"
        paths = [BUILD / (gate.name + ".json"), gate / "bounds.json",
                 HERE.parent / ("results/" + gate.name + "_bounds.json"),
                 archive / "launch/bounds.json"]
        for path in paths:
            if path.exists():
                saved = b.read(path)
                if saved["sha256"] == hashes:
                    return saved["corners"]
    report = b.report(gate, [3000, 2000, 12000], dict(jitter_ps=5, drift_ppm=1000, skew_ps=20))
    (BUILD / (gate.name + ".json")).write_text(json.dumps(report))
    return report["corners"]


def winner(group, ppm):
    return min(group, key=lambda r: (r["offset_fs"] * b.PPM
                                     - ppm * (r["early_fs"] + r["late_fs"]), r["node"]))


def winners(group):
    """All rows of a given kind have the same coefficient of T, phase and skew."""
    nominal, stressed = winner(group, 0), winner(group, STRESS)
    return [nominal] if nominal == stressed else [nominal, stressed]


def extract(design, reuse=False):
    sys.path[:0] = [str(b.PHYSICAL), str(b.PHYSICAL / "scripts")]
    from gate.check import clock_insertions
    gate = b.PHYSICAL / "build/gate" / design
    info = b.read(gate / "manifest.json")
    route = b.PHYSICAL / info["route"]
    trial = b.read(route / "trial.json")
    summary = b.read(route / "summary.json")
    hashes = dict(summary["sha256"])
    if (info["source_sha256"] != hashes or len(info["launches"]) != 64
            or len(info["captures"]) != 40 or info["top"] != trial["top"]
            or trial["bits"] != [64, 40, len(info["middles"])]
            or b.read(route / "timing.json")["uncertainty_ps"] != 20):
        raise ValueError(f"{design}: expected the same 2×2 timing contract")
    paths = [route / "routed.v", route / "routed.spef", route / "timing.json"]
    for path in paths + [gate / "routed.v"]:
        if b.digest(path) != hashes[path.name]:
            raise ValueError(f"{path}: input changed")
    raw, unavailable = {}, info.get("unavailable", {})
    for full in b.CORNERS:
        tag = full[:2]
        raw[tag] = b.digest(gate / tag / "raw.sdf")
        if tag in unavailable:
            # A negative data arc can block propagation SDF simulation.
            # Registered path costs come from STA. Only use raw SDF for
            # the clock insertions, launch D wire and input requirements.
            if not info["middles"] or raw[tag] != unavailable[tag]["raw_sdf_sha256"]:
                raise ValueError(f"{design}: no usable SDF")
            continue
        ann = info["annotation"][tag]
        key = tag + ".sdf"
        hashes[key] = b.digest(gate / key)
        if raw[tag] != ann.get("raw_sdf_sha256", raw[tag]) or hashes[key] != ann["sdf_sha256"]:
            raise ValueError(f"{design}: SDF changed")
    pipe = bool(info["middles"])
    if pipe:
        base = registered(route, dict(info, design=design), summary)
    else:
        base = wave(gate, hashes, reuse)
    corners, leaves = {}, {}
    launch_reference = bool(trial.get("capture_clock_stages"))
    for tag, point in base.items():
        sdf = "raw.sdf" if tag in unavailable else f"../{tag}.sdf"
        launch, offset = inputs(gate / tag, info, 20, sdf)
        clocks = clock_insertions((gate / tag / sdf).read_text(), info["launches"] + info["captures"])
        left, right = ([clocks[pin] for pin in info[bank]] for bank in ("launches", "captures"))
        leaves[tag] = dict(min=min(right) - max(left), max=max(right) - min(left),
                           launch0=left[0], capture0=right[0])
        if launch_reference:
            # Shifting the whole capture subtree does not shift a drive
            # scheduled from the first launch clock. Keep both apertures.
            alternate = {k: winners(v) for k, v in launch.items()}
            changed = dict(info, captures=[info["launches"][0]])
            times, spread = inputs(gate / tag, changed, 20, sdf)
            launch = {k.replace("launch_", "input_"): v for k, v in times.items()}
        rows = dict(point["rows"], **launch)
        counts = dict(point["checks"], **{k: len(v) for k, v in launch.items()})
        corners[tag] = dict(rows={k: winners(v) for k, v in rows.items()}, checks=counts,
                            raw_sdf_sha256=raw[tag], clock_floor_ps=point["clock_floor_ps"],
                            bank_offset_fs=offset)
        if launch_reference:
            corners[tag].update(input_offset_fs=spread, capture_drive=alternate)
    return dict(family="registered" if pipe else "wave", top=trial["top"],
                source=str(gate.relative_to(SYS)), route=str(route.relative_to(SYS)),
                unavailable=unavailable,
                area_um2=trial["area_um2"], delay_cells=trial.get("delay_cells", 0),
                delay_area_um2=trial.get("delay_area_um2", 0),
                launch_clock_stages=trial.get("launch_clock_stages", 0),
                capture_clock_stages=trial.get("capture_clock_stages", 0), leaf_offsets_fs=leaves,
                drive="launch0" if launch_reference else "capture0",
                flops=summary["flops"], register_depth=trial.get("pipeline_cycles", 2 if pipe else 1),
                sha256=hashes, corners=corners)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", nargs="*", help="default to all archived layouts")
    parser.add_argument("--reuse", action="store_true", help="accept previously saved matching bounds")
    args = parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    out = BUILD / "inputs.json"
    designs = args.design or sorted(b.read(HERE / "inputs.json"))
    data = b.read(out) if out.exists() and args.design else {}
    for design in designs:
        data[design] = extract(design, args.reuse)
        out.write_text(json.dumps(dict(sorted(data.items())), separators=(",", ":")) + "\n")
        print(design, flush=True)


if __name__ == "__main__":
    main()
