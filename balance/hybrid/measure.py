"""Time each first capture at its physical age and every alignment link at one cycle."""

import argparse
from collections import defaultdict
import csv
from functools import lru_cache
import os
from pathlib import Path
import re
import sys

from timing.window import solve
from .plan import PHYSICAL, TRIALS, TOP
sys.path.insert(0, str(PHYSICAL / "scripts"))
from screen import (CORNERS, PREFIX, check_annotation, check_pulses, digest, dump, endpoints,
                    internals, inventory, run)
from trial import read, verify_hashes


def classify(tile, spec):
    """Validate every bit's data cone and its dedicated shift-register links."""
    ports, cells = tile["ports"], tile["cells"]
    inputs = set(ports["rows"]["bits"] + ports["cols"]["bits"])
    outputs = ports["sums"]["bits"]
    drivers, launch = {}, {}
    for name, cell in cells.items():
        pins = cell["connections"]
        if cell["type"].startswith(PREFIX + "dfxtp_"):
            if pins["CLK"] != ports["clk"]["bits"]:
                raise ValueError(f"unexpected clock at {name}")
            if pins["D"][0] in inputs:
                launch[name] = pins["D"][0]
        for port, kind in cell["port_directions"].items():
            if kind == "output":
                bit, = pins[port]
                if bit in drivers:
                    raise ValueError(f"multiple drivers at {name}")
                drivers[bit] = name

    @lru_cache(None)
    def origins(bit):
        name = drivers[bit]
        cell = cells[name]
        if cell["type"].startswith(PREFIX + "dfxtp_"):
            return {name}
        return set().union(*(origins(cell["connections"][p][0])
                             for p, d in cell["port_directions"].items() if d == "input"))

    if (len(launch) != len(inputs) or set(launch.values()) != inputs
            or len(outputs) != len(spec["hybrid_paths"])):
        raise ValueError("incomplete launch or output mapping")
    depth = spec["pipeline_cycles"]
    widths = [len(launch)] + [0] * depth
    ages, sources = {}, {}
    for i, row in enumerate(spec["hybrid_paths"]):
        path, age = row["registers"], row["first_age"]
        if (i != row["bit"] or type(age) is not int or not 1 <= age <= depth
                or len(path) + age != depth + 1
                or path[-1] != drivers[outputs[i]]):
            raise ValueError(f"incorrect alignment at sum bit {i}")
        for j, name in enumerate(path):
            stage = j + age
            if stage < depth and name != f"m{stage}_{widths[stage]}":
                raise ValueError(f"unexpected alignment stage {name}")
            widths[stage] += 1
            d = name + "/D"
            cell = cells[name]
            if d in ages or cell["type"] != PREFIX + "dfxtp_1":
                raise ValueError(f"unexpected receiver {name}")
            bit, = cell["connections"]["D"]
            src = origins(bit)
            if j:
                if drivers[bit] != path[j - 1]:
                    raise ValueError(f"missing direct alignment link at {name}")
            elif not src or not src <= launch.keys():
                raise ValueError(f"mixed launch ages at {name}")
            ages[d] = 1 if j else age
            sources[d] = {s + "/Q" for s in src}
    if widths != spec["stage_widths"] or sum(widths[1:-1]) != spec["midpoint_bits"]:
        raise ValueError("age histogram differs from the stage widths")
    return ages, sources


def limits(timing, corner, pulse, ages):
    groups = defaultdict(list)
    expected = {pin + ":" + edge for pin in ages for edge in ("rise", "fall")}
    if (len(corner["endpoints"]) != len(expected)
            or {row["name"] for row in corner["endpoints"]} != expected):
        raise ValueError("expected setup and hold on both receiver edges")
    for row in corner["endpoints"]:
        groups[ages[row["name"].split(":")[0]]].append(row)
    checks = {}
    for k, pins in sorted(groups.items()):
        data = dict(timing, corners=[dict(corner, endpoints=pins)])
        checks[str(k)] = solve(data, k)
    lower = max(pulse, *(r["min_period_ps"] for r in checks.values()))
    upper = min(r["max_period_ps"] for r in checks.values() if r["max_period_ps"] is not None)
    feasible = lower <= upper and all(r["window_feasible"] for r in checks.values())
    return dict(min_period_ps=lower, max_period_ps=upper, pulse_floor_ps=pulse,
                feasible=feasible, groups=checks)


def analyze(build):
    mapped = build / TOP
    route = build / "route" / TOP
    spec = read(mapped / "tile_map.json")
    summary = read(route / "summary.json")
    layout = read(route / "trial.json")
    timing = read(route / "timing.json")
    libdir = Path(os.environ["SKY130HD"]).resolve()
    libs = {c: libdir / (PREFIX + c + ".lib") for c in CORNERS}
    verify_hashes([mapped / "tile_map.json", mapped / "mapped.json", mapped / "mapped.v",
                   route / "summary.json", route / "timing.json", route / "routed.v",
                   route / "routed.spef", route / "equivalence.json", *libs.values()], layout["sha256"])
    proof = spec["alignment_proof"]
    if (layout["pipeline_cycles"] != spec["pipeline_cycles"] or layout["top"] != TOP
            or proof["mapped_sha256"] != layout["sha256"]["mapped.v"]
            or proof["proof_sha256"] != digest(mapped / "proof.ys")
            or not proof["equivalent"] or not read(route / "equivalence.json")["equivalent"]
            or timing["uncertainty_ps"] != 20
            or [c["name"] for c in timing["corners"]] != list(CORNERS)):
        raise ValueError("changed proof or incomplete corner coverage")
    pins, logic, clocks = inventory(mapped, TOP, tuple(layout["bits"]))
    ages, origins = classify(read(mapped / "mapped.json")["modules"][TOP], spec)
    if pins != ages.keys():
        raise ValueError("incomplete endpoint age map")
    out = route / "hybrid"
    out.mkdir(exist_ok=True)
    results = {}
    for corner in timing["corners"]:
        name = corner["name"]
        work = out / name
        work.mkdir(exist_ok=True)
        run(["sta", "-no_init", "-exit", str(PHYSICAL / "scripts/measure.tcl")],
            work, "sta.log", TOP=TOP, NETLIST=str(route / "routed.v"), INTERNAL="1",
            LIB=str(libs[name]), PARASITICS=str(route / "routed.spef"), WAVE_CLOCK_PORT="clk")
        if "Warning:" in (work / "sta.log").read_text() or (work / "limits.rpt").read_text().strip():
            raise ValueError(f"{name}: STA warning or electrical violation")
        check_annotation(work / "parasitics.rpt")
        pulse = check_pulses(work / "pulse.rpt", clocks, timing["uncertainty_ps"])
        if (endpoints(work / "paths.tsv", pins) != corner["endpoints"]
                or pulse != summary["corners"][name]["pulse"]):
            raise ValueError(f"{name}: endpoint or clock checks changed")
        with (work / "paths.tsv").open() as source:
            for row in csv.DictReader(source, delimiter="\t"):
                if row["launch"] not in origins[row["pin"]]:
                    raise ValueError(f"{name}: unexpected path to {row['pin']}")
        corner["internal"] = internals(work / "internal.tsv", logic, 20)
        result = limits(timing, corner, pulse["min_period_ps"], ages)
        results[name] = result
        print(name, result["min_period_ps"], result["max_period_ps"], result["feasible"])
    dump(out / "timing.json", timing)
    dump(out / "windows.json", results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_]+", args.trial):
        parser.error("invalid trial name")
    analyze(TRIALS / args.trial)
