"""Extract the TT arrivals before the seed layout's private delay chains."""

import csv
import sys

from balance.graph import EDGES
from balance.robust.search import separate
from .plan import BASE, PHYSICAL, TRIALS

sys.path[:0] = [str(PHYSICAL), str(PHYSICAL / "scripts")]
from gate.inertial import quiet
from replay import routed
from screen import CORNERS, PREFIX, digest, endpoints
from trial import read, verify_hashes


def extract(name="tile_k4", index=0):
    """Return measured clock-relative rise and fall estimates in ps, in output order."""
    trial = TRIALS / name
    seed = trial / BASE.name
    route = trial / "route" / BASE.name
    gate = PHYSICAL / "build/gate" / name
    hashes = read(route / "trial.json")["sha256"]
    verify_hashes([seed / "plan.json", seed / "mapped.json", route / "timing.json"], hashes)
    manifest = read(gate / "manifest.json")
    corner = CORNERS[index]
    tag = corner[:2]
    sdf = gate / (tag + ".sdf")
    if (manifest["sha256"]["routed.v"] != hashes["routed.v"]
            or manifest["annotation"][tag]["sdf_sha256"] != digest(sdf)
            or manifest["sha256"]["timing.json"] != hashes["timing.json"]
            or digest(BASE / "mapped.json") != hashes["base.json"]
            or digest(BASE / "mapped.v") != hashes["base.v"]):
        raise ValueError(f"{name} gate export or base mapping changed")

    tile = read(seed / "mapped.json")["modules"][BASE.name]
    regs = {cell["connections"]["Q"][0]: instance for instance, cell in tile["cells"].items()
            if cell["type"].startswith(PREFIX + "dfxtp_")}
    captures = [regs[b] for b in tile["ports"]["sums"]["bits"]]
    if captures != manifest["captures"] or len(set(captures)) != 40:
        raise ValueError("gate and mapped output registers differ")

    pins = [inst + "/D" for inst in captures]
    plan = read(seed / "plan.json")
    _, removed = separate(plan, set(pins))
    timing = read(route / "timing.json")
    data, = (c for c in timing["corners"] if c["name"] == corner)
    work = route / corner
    if endpoints(work / "paths.tsv", pins) != data["endpoints"] or timing["uncertainty_ps"] != 20:
        raise ValueError("seed timing checks changed")

    circuit = routed.load(sdf)
    internal = data["internal"]
    edges = quiet.arrivals(work / "internal.tsv", internal)
    # The threshold is independent of the probe period. A removed stage is
    # always a non-inverting A to X delay cell on a single receiver branch.
    branches = quiet.inspect(circuit, internal, 10000, 20, edges)
    pulse = max(b["nominal_threshold_fs"] / 1000 + 20 for b in branches
                if "nominal_threshold_fs" in b and b["sink"][:-1] + "X" not in removed)
    spread = max(r["late_ps"] - r["early_ps"] + r["guard_ps"] + 20
                 for r in internal if r["name"] not in removed)
    inputs = {n.name: n.inputs for n in circuit.nodes}
    checks = {row["name"]: row for row in data["endpoints"]}
    with (work / "paths.tsv").open() as f:
        clocks = {r["pin"]: float(r["capture_latency_ps"]) for r in csv.DictReader(f, delimiter="\t")}

    visited = set()
    rows = {}
    for pin in pins:
        source, = inputs[pin]
        while source in removed:
            if source in visited:
                raise ValueError(f"shared or cyclic delay chain at {pin}")
            visited.add(source)
            wire, = inputs[source]
            source, = inputs[wire]
        arrival = [v / 1000 - clocks[pin] for v in edges[source]]
        margins = [checks[pin + ":" + edge][field] for field in ("hold_ps", "setup_ps")
                   for edge in EDGES]
        rows[pin] = arrival + margins
    if visited != removed:
        raise ValueError("seed contains unaccounted receiver delays")
    return dict(rows=rows, floor=max(pulse, spread)), plan
