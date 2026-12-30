"""Read a routed SKY130 experiment, preserving its independent pin inventory."""

from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
import math
import os
import re
from pathlib import Path
import subprocess
import tempfile

from timing.window import unique_keys, validate
from .graph import Arc, Graph, EDGES

PREFIX = "sky130_fd_sc_hd__"
CORNERS = ("tt_025C_1v80", "ff_n40C_1v95", "ss_n40C_1v40")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(), object_pairs_hook=unique_keys)


def inventory(module):
    ports = module["ports"]
    primary = {v for name, port in ports.items() if port["direction"] == "input" and name != "clk"
               for v in port["bits"]}
    outputs = {v for port in ports.values() if port["direction"] == "output" for v in port["bits"]}
    drivers, loads = {}, {}
    launch, capture, internal = set(), set(), set()
    for name, cell in module["cells"].items():
        if cell["type"] == "$scopeinfo":
            continue
        pins = cell["connections"]
        if any(len(v) != 1 for v in pins.values()):
            raise ValueError(f"non-scalar cell: {name}")
        if cell["type"].startswith(PREFIX + "dfxtp_"):
            if pins["CLK"] != ports["clk"]["bits"]:
                raise ValueError(f"unexpected clock at {name}")
            if pins["D"][0] in primary:
                launch.add(name + "/Q")
                drivers[pins["Q"][0]] = name + "/Q"
            elif pins["Q"][0] in outputs:
                loads[name + "/D"] = pins["D"][0]
                capture.add(name + "/D")
            else:
                raise ValueError(f"unexpected middle register: {name}")
        else:
            for p, direction in cell["port_directions"].items():
                pin = name + "/" + p
                if direction == "input":
                    loads[pin] = pins[p][0]
                else:
                    internal.add(pin)
                    drivers[pins[p][0]] = pin
    return launch, capture, internal, {sink: drivers[bit] for sink, bit in loads.items()}


def arcs(route, top, lib):
    env = dict(os.environ, LIB=str(lib), TOP=top, NETLIST=str(route / "routed.v"),
               PARASITICS=str(route / "routed.spef"))
    with tempfile.TemporaryDirectory() as scratch:
        run = subprocess.run(["sta", "-no_init", "-exit", str(Path(__file__).with_name("arcs.tcl"))],
                             cwd=scratch, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        if run.returncode or "Warning:" in run.stdout or "Error:" in run.stdout:
            raise ValueError(f"STA export failed: {run.stdout}")
        rows = (Path(scratch) / "arcs.tsv").read_text().splitlines()
        library = (Path(scratch) / "library.tsv").read_text().splitlines()
        check_arcs(rows, library)
        return rows


def check_arcs(rows, library):
    # Pin coverage alone misses e.g. a single noncritical rise-to-rise
    # transition at an XOR. Check the complete Liberty multiset independently.
    expected = Counter(library)
    seen = Counter()
    for row in rows:
        src, dst, kind, e, l, disabled, early, late = row.split("\t")
        if kind in {"wire", "width"}:
            continue
        if disabled != "0" or not math.isfinite(float(early) + float(late)):
            raise ValueError(f"disabled or invalid arc {src} -> {dst}")
        seen["\t".join((src, dst, kind, e, l))] += 1
    if not expected or seen != expected:
        raise ValueError(f"Liberty arc mismatch: missing {expected - seen}, extra {seen - expected}")


def check_annotation(path):
    lines = path.read_text().splitlines()
    if (len(lines) < 2 or lines[0] != f"Found {len(lines) - 2} unannotated drivers."
            or lines[-1] != "Found 0 partially unannotated drivers."
            or any(not re.fullmatch(r"clkload\d+/[XY]", s.strip()) for s in lines[1:-1])):
        raise ValueError(f"incomplete SPEF annotation in {path}")


def graph(route, corner, uncertainty, pins, rows):
    name = corner["name"]
    launch, capture, internal, drivers = pins
    guard = {p["name"]: p["guard_ps"] for p in corner["internal"]}
    margins = {p["name"]: (p["setup_ps"], p["hold_ps"]) for p in corner["endpoints"]}
    if not guard or set(guard) != internal or set(margins) != {f"{p}:{e}" for p in capture for e in EDGES}:
        raise ValueError(f"{name}: timing and mapped pin inventories differ")
    starts, ends = {}, {}
    for line in (route / name / "internal.tsv").read_text().splitlines():
        pin, *values = line.split()
        if pin in launch:
            for i, edge in enumerate(EDGES):
                starts[pin, edge] = float(values[i]) * 1000, float(values[i + 2]) * 1000
    checks = set()
    with (route / name / "paths.tsv").open() as f:
        for p in csv.DictReader(f, delimiter="\t"):
            pin, edge = p["pin"], p["edge"]
            key = pin, edge, p["sense"]
            row = float(p["capture_latency_ps"]), *margins[pin + ":" + edge]
            if (p["launch"] not in launch or key in checks or row != ends.get((pin, edge), row)
                    or row[1 if p["sense"] == "max" else 2] != math.ceil(float(p["margin_ps"]))):
                raise ValueError(f"{name}: unexpected check {key}")
            checks.add(key)
            ends[pin, edge] = row
    if checks != {(p, e, s) for p in capture for e in EDGES for s in ("min", "max")}:
        raise ValueError(f"{name}: incomplete check coverage")
    if set(starts) != {(p, e) for p in launch for e in EDGES} or len(ends) != len(margins):
        raise ValueError(f"{name}: incomplete launch or capture coverage")

    wires, gates = {}, []
    transition = {"^": "rise", "v": "fall"}
    for row in rows:
        src, dst, kind, e, l, disabled, early, late = row.split("\t")
        if not ((kind == "wire" and dst in drivers) or
                (kind == "combinational" and dst in internal)):
            continue
        lo, hi = float(early) * 1e12, float(late) * 1e12
        if disabled != "0" or not math.isfinite(lo + hi):
            raise ValueError(f"{name}: invalid arc {src} -> {dst}")
        if kind == "wire":
            if e != l or src != drivers[dst] or (dst, transition[e]) in wires:
                raise ValueError(f"{name}: unexpected wire {src} -> {dst}")
            wires[dst, transition[e]] = lo, hi
        else:
            gates.append((src, transition[e], dst, transition[l], lo, hi))
    expected = {(p, edge) for p in drivers for edge in EDGES}
    if set(wires) != expected:
        raise ValueError(f"{name}: missing wires {expected - wires.keys()}")
    inputs = defaultdict(list)
    for pin in capture:
        for edge in EDGES:
            inputs[pin, edge].append(Arc((drivers[pin], edge), pin, *wires[pin, edge]))
    seen = set()
    for pin, e, out, l, lo, hi in gates:
        source = drivers[pin], e
        wire_lo, wire_hi = wires[pin, e]
        inputs[out, l].append(Arc(source, pin, lo + wire_lo, hi + wire_hi))
        seen.add((pin, e))
    if seen != {(p, e) for p, e in expected if p not in capture}:
        raise ValueError(f"{name}: incomplete cell arc coverage")
    if set(inputs) != {(p, e) for p in capture | internal for e in EDGES}:
        raise ValueError(f"{name}: missing timed outputs")
    result = Graph(name, starts, inputs, guard, ends, uncertainty)
    reconstructed = result.estimate([])
    for group in ("internal", "endpoints"):
        expected = {p["name"]: p for p in corner[group]}
        for p in reconstructed[group]:
            for key in ("early_ps", "late_ps"):
                if abs(expected[p["name"]][key] - p[key]) > 1:
                    raise ValueError(f"{name}: cannot reproduce {p['name']} {key}")
    return result


def load(build, top):
    folder = build.resolve() / top
    route = build.resolve() / "route" / top
    summary = read(route / "summary.json")
    data = read(route / "timing.json")
    validate(data)
    if (summary["top"] != top or summary["routed"] is not True
            or set(summary["corners"]) != set(CORNERS)
            or {c["name"] for c in data["corners"]} != set(CORNERS)):
        raise ValueError(f"{top}: expected routed TT, FF and SS")
    if digest(route / "timing.json") != summary["sha256"]["timing.json"]:
        raise ValueError("timing.json changed since STA")
    manifest = read(route / "trial.json")
    hashes = manifest["sha256"]
    files = [folder / "mapped.json", route / "equivalence.json"]
    if "summary.json" in hashes:
        files.append(route / "summary.json")
    if (folder / "plan.json").exists():
        files.extend(folder / f for f in ("plan.json", "base.v", "base.json"))
    for path in files:
        if digest(path) != hashes[path.name]:
            raise ValueError(f"{path} changed since routing")
    proof = read(route / "equivalence.json")
    if (manifest["top"] != top or proof["equivalent"] is not True
            or proof["base_sha256"] != hashes["mapped.v"]
            or proof["edited_sha256"] != hashes["routed.v"]
            or any(hashes[k] != v for k, v in summary["sha256"].items())):
        raise ValueError(f"{top}: stale trial or routed equivalence evidence")
    module = read(folder / "mapped.json")["modules"][top]
    pins = inventory(module)
    if (summary["flops"] != len(pins[0]) + len(pins[1])
            or summary["internal_pins"] != len(pins[2])):
        raise ValueError(f"{top}: mapped and screened pin counts differ")
    libs = Path(os.environ["SKY130HD"]).resolve()
    graphs = {}
    for corner in data["corners"]:
        name = corner["name"]
        check_annotation(route / name / "parasitics.rpt")
        limits = summary["corners"][name]
        if (limits["slew_or_cap_violations"] is not False
                or (route / name / "limits.rpt").read_text().strip()
                or limits["pulse"]["checks"] != 2 * summary["flops"]
                or type(limits["pulse"]["min_period_ps"]) is not int
                or limits["pulse"]["min_period_ps"] <= 0
                or limits["pulse"]["min_period_ps"] != manifest["windows"][name]["pulse_floor_ps"]):
            raise ValueError(f"{name}: electrical or clock pulse screen failed")
        lib = libs / f"{PREFIX}{name}.lib"
        for path in (folder / "mapped.v", route / "routed.v", route / "routed.spef", lib):
            if digest(path) != summary["sha256"][path.name]:
                raise ValueError(f"{path} changed since STA")
        graphs[name] = graph(route, corner, data["uncertainty_ps"], pins, arcs(route, top, lib))
    return graphs, data, summary
