"""Check pulse graph wiring and compare both settled rails with registered RTL."""

from collections import Counter
from pathlib import Path
import subprocess
import tempfile

from frontend import check_wave
from . import Netlist, Rail


# Equation order matches wave-array/surfing/graph.py and cells/dual.spice.
EQUATIONS = {
    "sbuf": ("at", "af"),
    "sand": ("at & bt", "(af & bf) | (af & bt) | (at & bf)"),
    "sxor": ("(af & bt) | (at & bf)", "(af & bf) | (at & bt)"),
    "sxor3": ("(at & bf & cf) | (af & bt & cf) | (af & bf & ct) | (at & bt & ct)",
              "(af & bf & cf) | (at & bt & cf) | (at & bf & ct) | (af & bt & ct)"),
    "smaj": ("(at & bt) | (bt & ct) | (ct & at)", "(af & bf) | (bf & cf) | (cf & af)"),
}
ARITY = {"sbuf": 1, "sand": 2, "sxor": 2, "sxor3": 3, "smaj": 3}
FIELDS = {"name", "depth", "inputs", "launch", "outputs", "capture", "output_invert", "nodes"}
GATE = {"op", "id", "args", "invert", "level"}


def validate_netlist(region, net):
    """Require a topological Boolean network with explicit polarity at every pin."""
    if not isinstance(net, Netlist) or not isinstance(net.gates, dict):
        raise ValueError("mapper must return Netlist(gates, outputs)")

    def pins(refs, count, bound):
        if not isinstance(refs, (tuple, list)) or len(refs) != count:
            raise ValueError(f"expected {count} inputs at {bound}")
        for a in refs:
            if (not isinstance(a, Rail) or type(a.wire) is not int or type(a.invert) is not bool
                    or not 0 <= a.wire < bound):
                raise ValueError(f"invalid rail {a!r} at {bound}")

    n = len(region.launch)
    for index, (wire, cell) in enumerate(net.gates.items(), n):
        if type(wire) is not int or wire != index:
            raise ValueError(f"expected gate ID {index}, got {wire!r}")
        if not isinstance(cell, (list, tuple)) or len(cell) != 2:
            raise ValueError(f"expected (operation, inputs) at {wire}")
        op, args = cell
        if not isinstance(op, str) or op not in ARITY:
            raise ValueError(f"unsupported mapped cell {op} at {wire}")
        pins(args, ARITY[op], wire)
    pins(net.outputs, len(region.capture), n + len(net.gates))


def validate(graph, region=None):
    """Check the entire physical graph and optionally bind its ports to the RTL."""
    if not isinstance(graph, dict) or set(graph) - {"input_bits", "capture_lead"} != FIELDS:
        raise ValueError("expected the emitted graph fields")
    lead = graph.get("capture_lead", 0)
    if type(lead) is not int or lead not in (0, 1, 2):
        raise ValueError("capture_lead must be 0, 1 or 2")
    if not isinstance(graph["name"], str) or not graph["name"].strip():
        raise ValueError("missing region name")
    if any(not isinstance(graph[k], list) for k in FIELDS - {"name", "depth"}):
        raise ValueError("expected graph banks and gates to be lists")
    names = graph["launch"] + graph["capture"]
    if any(not isinstance(x, str) or not x.strip() for x in names) or len(set(names)) != len(names):
        raise ValueError("empty or duplicate packed pin name")
    if region and (graph["name"] != region.manifest["top"]
                   or graph["launch"] != region.launch or graph["capture"] != region.capture):
        raise ValueError("scheduler changed top or port order")
    ni, no = len(graph["inputs"]), len(graph["capture"])
    bits = graph.get("input_bits", graph["inputs"])
    if (not isinstance(bits, list) or len(bits) != ni or any(type(i) is not int for i in bits)
            or bits != sorted(bits) or set(bits) != set(range(len(graph["launch"])))
            or any(n > 4 for n in Counter(bits).values())):
        raise ValueError("each packed launch bit needs one to four consecutive physical inputs")
    if (not ni or not no or graph["inputs"] != list(range(ni))
            or any(type(i) is not int for i in graph["inputs"])):
        raise ValueError("bad input or output bank")
    levels = [0] * ni
    loads = Counter()

    def edges(args, invert, count, target, early=0):
        if len(args) != count or len(invert) != count or any(type(x) is not bool for x in invert):
            raise ValueError("wrong arity or polarity")
        for wire in args:
            if (type(wire) is not int or not 0 <= wire < len(levels)
                    or not target - early <= levels[wire] <= target):
                raise ValueError(f"invalid edge from {wire} at level {target}")
        loads.update(args)

    for node in graph["nodes"]:
        if (not isinstance(node, dict) or set(node) != GATE or not isinstance(node["op"], str)
                or not isinstance(node["args"], list) or not isinstance(node["invert"], list)):
            raise ValueError("malformed gate")
        level = node["level"]
        if (type(node["id"]) is not int or node["id"] != len(levels)
                or type(level) is not int or level < levels[-1]):
            raise ValueError("wrong node ID or level")
        if node["op"] not in ARITY:
            raise ValueError(f"unsupported graph cell {node['op']}")
        edges(node["args"], node["invert"], ARITY[node["op"]], level - 1)
        levels.append(level)
    if type(graph["depth"]) is not int or graph["depth"] != levels[-1] or graph["depth"] < 1:
        raise ValueError("wrong depth")
    edges(graph["outputs"], graph["output_invert"], no, graph["depth"], min(lead, graph["depth"]-1))
    for wire in range(len(levels)):
        if not 1 <= loads[wire] <= 2:
            raise ValueError(f"fanout {loads[wire]} on wire {wire}")


def relay_paths(graph, bypasses):
    """Trace registered copies in the validated graph, including duplicated inputs."""
    paths = {}
    bits = graph.get("input_bits", graph["inputs"])
    for i, label in enumerate(graph["capture"]):
        if label not in bypasses:
            continue
        wire, invert = graph["outputs"][i], graph["output_invert"][i]
        relays = []
        while wire >= len(bits):
            node = graph["nodes"][wire - len(bits)]
            if node["op"] != "sbuf":
                raise ValueError(f"{label}: expected a relay chain, got {node['op']}")
            relays.append(wire)
            invert ^= node["invert"][0]
            wire = node["args"][0]
        source = graph["launch"][bits[wire]]
        if not relays or invert or source != bypasses[label]:
            raise ValueError(f"{label}: expected relays copying {bypasses[label]} without inversion")
        paths[label] = dict(launch=source, input=wire, relays=relays[::-1])
    if paths.keys() != bypasses.keys():
        raise ValueError("missing direct receiver in the pulse graph")
    return paths


def miter(graph, manifest, module):
    validate(graph)
    if graph["name"] != manifest["top"]:
        raise ValueError("wrong top")
    pins = [f".{manifest['clock']}(clk)"]
    for role, direction, bank in (("launch", "input", "word"), ("capture", "output", "gold")):
        labels = check_wave.port_bits(module, manifest[role], direction)
        if list(labels.values()) != graph[role]:
            raise ValueError(f"wrong {role} port order")
        start = 0
        for name in manifest[role]:
            width = len(module["ports"][name]["bits"])
            pins.append(f".{name}({bank}[{start} +: {width}])")
            start += width

    ni, no = len(graph["inputs"]), len(graph["outputs"])
    width = len(graph["launch"])
    last = ni + len(graph["nodes"]) - 1
    lines = [f"module surf_miter(input clk, input [{width-1}:0] word, output ok);",
             f"  wire [{no-1}:0] gold, one, zero;",
             f"  {graph['name']} rtl ({', '.join(pins)});",
             f"  reg [{width-1}:0] launch;",
             f"  reg [{no-1}:0] true_q, false_q;",
             "  always @(posedge clk) begin",
             "    launch <= word;",
             "    true_q <= one;",
             "    false_q <= zero;",
             "  end",
             "  assign ok = (true_q == gold) && (false_q == ~gold);",
             f"  wire [{last}:0] t, f;"]
    if "input_bits" in graph:
        for i, bit in enumerate(graph["input_bits"]):
            lines.extend([f"  assign t[{i}] = launch[{bit}];", f"  assign f[{i}] = ~launch[{bit}];"])
    else:
        lines.extend([f"  assign t[{ni-1}:0] = launch;", f"  assign f[{ni-1}:0] = ~launch;"])
    for node in graph["nodes"]:
        for rail, eq in zip("tf", EQUATIONS[node["op"]]):
            for p, arg, swap in zip("abc", node["args"], node["invert"]):
                for pin, source in zip("tf", "ft" if swap else "tf"):
                    eq = eq.replace(p + pin, f"{source}[{arg}]")
            lines.append(f"  assign {rail}[{node['id']}] = {eq};")
    for i, (wire, swap) in enumerate(zip(graph["outputs"], graph["output_invert"])):
        for bank, rail in zip(("one", "zero"), "ft" if swap else "tf"):
            lines.append(f"  assign {bank}[{i}] = {rail}[{wire}];")
    return "\n".join([*lines, "endmodule", ""])


def prove(graph, manifest, module, sources):
    # At step 3 both banks contain the result for the unconstrained word
    # from step 1. The structural check forbids any other state on its path.
    script = ("hierarchy -check -top surf_miter; proc; flatten; techmap; opt; "
              "abc -g simple; opt; check -assert; "
              "sat -seq 3 -prove-skip 2 -prove ok 1 -verify -timeout 30")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "miter.sv"
        rtl = miter(graph, manifest, module)
        path.write_text(rtl)
        subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire", "-p", script,
                        *(Path(p).absolute() for p in sources), path],
                       check=True, stderr=subprocess.PIPE, text=True)
    return rtl


def prove_cells():
    """Check both rails of every primitive used in an arithmetic certificate."""
    truth = {"sbuf": "at", "sand": "at & bt", "sxor": "at ^ bt", "sxor3": "at ^ bt ^ ct",
             "smaj": "((at + bt + ct) >= 2)"}
    lines = ["module surf_cells(input at, bt, ct, output ok);",
             "  wire af = ~at, bf = ~bt, cf = ~ct;"]
    for op, (true, false) in EQUATIONS.items():
        lines.append(f"  wire {op}_ok = (({true}) == ({truth[op]})) && (({false}) != ({truth[op]}));")
    lines.append("  assign ok = " + " && ".join(op + "_ok" for op in truth) + ";")
    lines.append("endmodule")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "cells.sv"
        path.write_text("\n".join(lines) + "\n")
        subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire", "-p",
                        "prep -top surf_cells; sat -prove ok 1 -verify", path],
                       check=True, stderr=subprocess.PIPE, text=True)
