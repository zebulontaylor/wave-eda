"""Emit a nominal timed pulse network and compare both settled rails in Yosys."""

from pathlib import Path
import subprocess
import tempfile

from surfing.lower.prove import EQUATIONS, validate
from . import Timing, materialize


def original(g):
    validate(g)
    bits = g.get("input_bits", g["inputs"])
    return [dict(id=i, bit=bit, level=0, invert=False) for i, bit in enumerate(bits)], g["nodes"]


def rtl(g, network, name, timing=None, *, monitor=None):
    """The event model takes a positive fire pulse per transaction. No input storage."""
    tx, nodes = network
    ni, no = len(g["launch"]), len(g["capture"])
    last = len(g["inputs"])+len(g["nodes"])-1
    lines = ["`timescale 1ps/1fs", f"module {name} (",
             f"    input wire [{ni-1}:0] word,"]
    if timing:
        lines.append("    input wire fire,")
    lines += [f"    output wire [{no-1}:0] one, zero", ");", f"    wire [{last}:0] t, f;"]
    if timing:
        lines += ["    // Simulation only. One ideal stage delay per local tap.",
                  f"    wire [{g['depth']}:0] fast;", "    assign fast[0] = fire;"]
        for i in range(1, g["depth"]+1):
            lines.append(f"    assign #{timing.pitch_ps} fast[{i}] = fast[{i-1}];")
    for tap in tx:
        mask = f"fast[{tap['level']}] & " if timing else ""
        for pin, sign in zip("ft" if tap["invert"] else "tf", ("", "~")):
            lines.append(f"    assign {pin}[{tap['id']}] = {mask}{sign}word[{tap['bit']}];")
    delay = f"#{timing.pitch_ps} " if timing else ""
    for node in nodes:
        mask = f" & fast[{node['level']-1}]" if timing else ""
        for rail, eq in zip("tf", EQUATIONS[node["op"]]):
            for arg, wire, swap in zip("abc", node["args"], node["invert"]):
                for pin, source in zip("tf", "ft" if swap else "tf"):
                    eq = eq.replace(arg+pin, f"{source}[{wire}]")
            lines.append(f"    assign {delay}{rail}[{node['id']}] = ({eq}){mask};")
    for i, (wire, swap) in enumerate(zip(g["outputs"], g["output_invert"])):
        for out, rail in zip(("one", "zero"), "ft" if swap else "tf"):
            lines.append(f"    assign {out}[{i}] = {rail}[{wire}];")
    if monitor:
        lines.append(monitor)
    return "\n".join([*lines, "endmodule", ""])


def prove(g, plan):
    """Compare all observable pairs with the original graph for an unconstrained word."""
    before = rtl(g, original(g), "regular")
    after = rtl(g, materialize(g, plan), "deferred")
    miter = f"""
module compare(input wire [{len(g['launch'])-1}:0] word, output wire ok);
    wire [{len(g['capture'])-1}:0] t, f, shifted_t, shifted_f;
    regular a(.word, .one(t), .zero(f));
    deferred b(.word, .one(shifted_t), .zero(shifted_f));
    assign ok = (t == shifted_t) && (f == shifted_f) && (f == ~t);
endmodule
"""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)/"compare.sv"
        path.write_text(before+after+miter)
        script = ("hierarchy -check -top compare; proc; flatten; opt; techmap; opt; check -assert; "
                  "abc -g simple; opt; sat -prove ok 1 -verify -timeout 60")
        subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire",
                        "-p", script, path], check=True)
    return after


def pulses(g, plan):
    return rtl(g, materialize(g, plan), "deferred", Timing(**plan["timing"]))
