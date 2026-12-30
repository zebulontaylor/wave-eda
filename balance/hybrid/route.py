"""Map a mixed-age tile and prove it against a reference with only the alignment flops."""

import argparse
from copy import deepcopy
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from .plan import BASE, PHYSICAL, TOP, TRIALS, choose, feedback
from .probe import extract
sys.path[:0] = [str(PHYSICAL), str(PHYSICAL / "scripts")]
from screen import CORNERS, PREFIX, digest, dump, run, screen
from trial import apply_edits, read, finalize, fingerprints
from equiv.tile import PROOF, SOURCES, RTL

SOURCES_RTL = [RTL / f for f in SOURCES[TOP]]


def insert(design, ages):
    """Keep the original capture at the selected age and shift its output to K."""
    tile = design["modules"].pop(BASE.name)
    design["modules"][TOP] = tile
    cells, nets = tile["cells"], tile["netnames"]
    source = {c["connections"]["Q"][0]: n for n, c in cells.items()
              if c["type"].startswith(PREFIX + "dfxtp_")}
    wire = max(v for net in nets.values() for v in net["bits"] if type(v) is int)
    k = max(ages)
    widths = [64] + [0] * (k - 1) + [40]
    paths = []
    for index, (bit, age) in enumerate(zip(tile["ports"]["sums"]["bits"], ages, strict=True)):
        name = source[bit]
        output = cells[name]
        path = []
        for stage in range(age, k):
            wire += 1
            inst = f"m{stage}_{widths[stage]}"
            widths[stage] += 1
            if inst in cells or inst + "_q" in nets:
                raise ValueError("alignment instance collision")
            middle = cells[inst] = deepcopy(output)
            middle["connections"]["Q"] = [wire]
            nets[inst + "_q"] = dict(hide_name=0, bits=[wire], attributes={})
            output["connections"]["D"] = [wire]
            if middle["type"] != PREFIX + "dfxtp_1":
                raise ValueError(f"unexpected capture drive at {name}")
            path.append(inst)
        paths.append(dict(bit=index, first_age=age, registers=path + [name]))
    return widths, paths


def reference(ages):
    # At zero gate delay the direct outputs update one cycle after launch.
    # The SAT check can prove the inserted flops but cannot prove wave timing.
    body = [f"module {TOP}(input clk, input [31:0] rows, cols, output [39:0] sums);",
            "wire [39:0] raw;", "tiledcompact_wave dut(.clk, .rows, .cols, .sums(raw));"]
    for i, age in enumerate(ages):
        src = f"raw[{i}]"
        for j in range(age, max(ages)):
            dst = f"q{i}_{j}"
            body.append(f"reg {dst}; always @(posedge clk) {dst} <= {src};")
            src = dst
        body.append(f"assign sums[{i}] = {src};")
    return "read_verilog -sv <<SV\n" + "\n".join(body) + "\nendmodule\nSV\n"


def prove(folder, lib, ages, count):
    steps = max(ages) + 1
    script = PROOF.format(sources=" ".join(SOURCES[TOP]), align=reference(ages), top=TOP,
                          registers=count, edges=steps, steps=steps + 1)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        for source in SOURCES_RTL:
            shutil.copyfile(source, work / source.name)
        shutil.copyfile(lib, work / "cells.lib")
        shutil.copyfile(folder / "mapped.v", work / "mapped.v")
        (work / "proof.ys").write_text(script)
        run(["yosys", "-e", ".*", "proof.ys"], work, "proof.log")
        for name in ("proof.ys", "proof.log"):
            shutil.copyfile(work / name, folder / name)
    if "SAT proof finished - no model found: SUCCESS!" not in (folder / "proof.log").read_text():
        raise ValueError("missing sequential proof")
    return dict(reference="per-bit alignment only", proof_sha256=digest(folder / "proof.ys"),
                mapped_sha256=digest(folder / "mapped.v"), cells_sha256=digest(lib),
                rtl_sha256=fingerprints(SOURCES_RTL), registers=count, equivalent=True)


def prepare(folder, lib, refine=False, widen_hold=False):
    data, seed = extract()
    edits, ages = choose(data, seed)
    if refine or widen_hold:
        edits = feedback(edits, data["rows"], widen_hold)
    design = read(BASE / "mapped.json")
    apply_edits(design, edits, BASE.name, digest(BASE / "mapped.v"))
    widths, paths = insert(design, ages)
    folder.mkdir(parents=True, exist_ok=False)
    dump(folder / "hybrid_plan.json", edits)
    dump(folder / "mapped.json", design)
    (folder / "edit.ys").write_text(f"""read_json mapped.json
hierarchy -check -top {TOP}
check -assert
write_verilog -noattr -noexpr mapped.v
tee -o stats.json stat -json -liberty "{lib}"
""")
    run(["yosys", "edit.ys"], folder, "edit.log")
    proof = prove(folder, lib, ages, sum(widths))
    dump(folder / "tile_map.json", dict(top=TOP, pipeline_cycles=max(ages), stage_widths=widths,
         midpoint_bits=sum(widths[1:-1]), hybrid_paths=paths, alignment_proof=proof))
    print("Prepared", folder, widths)


def route(build, libs):
    folder = build / TOP
    spec = read(folder / "tile_map.json")
    proof = spec["alignment_proof"]
    if (proof["mapped_sha256"] != digest(folder / "mapped.v") or
            proof["proof_sha256"] != digest(folder / "proof.ys") or
            proof["cells_sha256"] != digest(libs[CORNERS[0]]) or
            proof["rtl_sha256"] != fingerprints(SOURCES_RTL)):
        raise ValueError("stale alignment proof")
    if (build / "route").exists():
        raise ValueError("expected a new route")
    counts = (64, 40, spec["midpoint_bits"])
    args = SimpleNamespace(guard_ps=20, uncertainty_ps=20, launch_clock_stages=0, routed=False)
    options = dict(build=build, source=SOURCES_RTL[0], expected_counts=counts,
                   remap=False, extra_rtl=SOURCES_RTL[1:])
    screen(args, "tiledcompact", "pipe", libs, **options)
    subprocess.run([PHYSICAL / "route/run.sh", "--top", TOP], check=True,
                   env=dict(os.environ, WAVE_BUILD_DIR=str(build), WAVE_CLOCK_PORT="clk",
                            WAVE_LAUNCH_STAGES="0", WAVE_CORE_UM="260"))
    args.routed = True
    screen(args, "tiledcompact", "pipe", libs, **options)
    finalize(build, TOP, SOURCES_RTL, libs, 260, counts, pipeline_cycles=spec["pipeline_cycles"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--refine", action="store_true")
    parser.add_argument("--widen-hold", action="store_true")
    args = parser.parse_args()
    if (args.refine or args.widen_hold) and not args.prepare:
        parser.error("set design options only when preparing the mapping")
    if not re.fullmatch(r"[a-zA-Z0-9_]+", args.trial):
        parser.error("invalid trial name")
    libs = {c: Path(os.environ["SKY130HD"]).resolve() / (PREFIX + c + ".lib") for c in CORNERS}
    if args.prepare:
        prepare(TRIALS / args.trial / TOP, libs[CORNERS[0]], args.refine, args.widen_hold)
    else:
        route(TRIALS / args.trial, libs)
