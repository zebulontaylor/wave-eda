"""Read the two-pass OpenSTA exports and reduce launch and wave constraints."""

import argparse
from decimal import Decimal
import json
import math
from pathlib import Path
import sys

from variation.pvt.study import DATAPATH, DESIGNS, HERE, b


def inputs(folder, info, u, clock_sdf="gate.sdf"):
    """Charge each launch edge for variation on the longest incoming wire."""
    from gate import launch
    capture = info["captures"][0]
    pins = info["launches"]
    clocks = launch.clock_insertions((folder / clock_sdf).read_text(), [*pins, capture])
    checks = launch.requirements((folder / "raw.sdf").read_text(), pins)
    longest = max(row["wire", edge] for row in checks.values() for edge in launch.EDGES)
    setup, hold = [], []
    for pin, row in checks.items():
        skew = clocks[pin] - clocks[capture]
        for edge in launch.EDGES:
            name = f"{pin}/D:{edge}"
            wire = row["wire", edge]
            before = max(0, 1000 * u + row["SETUP", edge])
            after = max(0, 1000 * u + row["HOLD", edge])
            setup.append(b.constraint(name, skew - wire - before, late=longest))
            hold.append(b.constraint(name, wire - skew - after, early=longest))
    spread = max(abs(value - clocks[capture]) for value in clocks.values())
    return dict(launch_setup=setup, launch_hold=hold), spread


def extract(folder, source, info):
    """Reuse the measured graph, all propagated latencies and both SDFs."""
    from gate.inertial import quiet
    from replay import routed
    from screen import check_pulses, endpoints

    for path, key in (("timing.json", "timing"), ("gate.sdf", "sdf"), ("raw.sdf", "raw_sdf")):
        if b.digest(folder / path) != source[key + "_sha256"]:
            raise ValueError(f"{folder}/{path} has changed")
    data = b.read(folder / "timing.json")
    u = data["uncertainty_ps"]
    corner, = data["corners"]
    if (u != 20 or folder.name != corner["name"] or
            endpoints(folder / "paths.tsv", {n + "/D" for n in info["captures"]}) != corner["endpoints"]):
        raise ValueError(f"{folder}: inconsistent path timing")
    header, *arrivals = (folder / "clock.tsv").read_text().splitlines()
    clocks = {}
    for line in arrivals:
        pin, lo, hi = line.split()
        if lo != hi or pin in clocks:
            raise ValueError(f"{folder}: inconsistent clock {pin}")
        clocks[pin] = Decimal(lo) * 1000
    if (header.split() != ["pin", "rise_min_ns", "rise_max_ns"] or
            set(clocks) != {p + "/CLK" for p in info["launches"] + info["captures"]}):
        raise ValueError(f"{folder}: missing clock delays")
    floor = math.floor(min(clocks.values())) - 1
    rows = b.endpoint_rows(folder / "paths.tsv", corner, floor, clocks, u)
    pulse = check_pulses(folder / "pulse.rpt", set(clocks), u)
    rows["pulse"] = [b.constraint(pulse["limiting_pin"] + ":" + pulse["polarity"],
                                  -1000 * pulse["min_period_ps"])]
    internal = corner["internal"]
    edges = quiet.arrivals(folder / "internal.tsv", internal)
    rows["internal"] = [
        b.constraint(p["name"], 1000 * (p["early_ps"] - p["late_ps"] - p["guard_ps"] - u),
                     1000 * (p["early_ps"] - floor), 1000 * (p["late_ps"] - floor))
        for p in internal]
    rows["directional"] = b.branch_rows(routed.load(folder / "gate.sdf"), internal, edges, floor, u)
    launch_rows, spread = inputs(folder, info, u)
    rows.update(launch_rows)
    counts = {k: len(group) for k, group in rows.items()}
    counts["pulse"] = pulse["checks"]
    return dict(clock_floor_ps=floor, bank_offset_fs=spread, checks=counts,
                rows={k: b.envelope(v) for k, v in rows.items()})


def rebuild(root, design):
    sys.path[:0] = [str(b.PHYSICAL), str(b.PHYSICAL / "scripts")]
    from pvt.datapath.measure import DESIGNS as archives

    info = b.read(archives[design] / "manifest.json")
    path = DATAPATH / f"{design}.json"
    source = b.read(path)
    corners = {}
    for name, spec in source["corners"].items():
        folder = root / design / name
        if b.digest(folder / "routed.v") != source["sha256"]["routed.v"]:
            raise ValueError(f"{folder}: wrong netlist")
        if name in b.CORNERS:
            for file in ("clock.tsv", "paths.tsv", "internal.tsv", "pulse.rpt", "routed.v",
                         "timing.json", "gate.sdf", "raw.sdf"):
                if b.digest(folder / file) != b.digest(root / design / "controls" / name / file):
                    raise ValueError(f"{folder}/{file} differs from the frozen control")
        corners[name] = extract(folder, spec, info)
    return dict(sha256=b.digest(path), corners=corners)


def save(path, data):
    # One line per point keeps the archive compact and isolates diffs.
    text = json.dumps(data, separators=(",", ":"))
    for name in data["corners"]:
        text = text.replace(f'"{name}":', f'\n"{name}":')
    path.parent.mkdir(exist_ok=True)
    path.write_text(text + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", nargs="?", choices=DESIGNS)
    parser.add_argument("--root", type=Path, default=b.PHYSICAL / "build/pvt/datapath")
    args = parser.parse_args()
    for design in [args.design] if args.design else DESIGNS:
        path = HERE / "build" / f"{design}.json"
        save(path, rebuild(args.root, design))
        print(path, flush=True)
