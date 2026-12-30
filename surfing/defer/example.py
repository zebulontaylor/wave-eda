"""Generate the residual dot-product trial with both pulse networks and pin probes."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from surfing.lower import compile_region
from . import Timing, schedule, materialize
from .emit import original, prove, rtl

HERE = Path(__file__).resolve().parent
TRIAL = Timing(period_ps=720, width_ps=270, pitch_ps=112, stable_ps=680, guard_ps=20)


def compile_dot():
    with tempfile.TemporaryDirectory() as temp:
        return compile_region(HERE/"dot_bias.json", [HERE/"dot_bias.sv"],
                              mapper="arithmetic", scheduler="relay", duplicate=True,
                              report=Path(temp)/"arithmetic.json")


def fixture(g, plan):
    """Probe each surviving driver, including all late transmitters on their original IDs."""
    moved = {d for d in plan["levels"] if d}
    if moved != {3}:
        raise ValueError("the late-word fixture expects one shifted tap at level 3")
    mask = sum(int(d > 0) << i for i, d in enumerate(plan["levels"]))
    base, new = original(g), materialize(g, plan)
    lines = [rtl(g, base, "regular", TRIAL), rtl(g, new, "deferred", TRIAL),
             "module defer_example(input wire fire, input wire [47:0] word, late,",
             "    output wire [16:0] one, zero, ref_t, ref_f);",
             f"    localparam integer DEPTH = {g['depth']};",
             f"    localparam [47:0] MASK = 48'h{mask:012x};",
             "    wire [47:0] shifted = (word & ~MASK) | (late & MASK);",
             "    regular baseline (.word, .fire, .one(ref_t), .zero(ref_f));",
             "    deferred candidate (.word(shifted), .fire, .one, .zero);",
             "    int checked [0:DEPTH];"]
    for level in range(g["depth"]+1):
        ids = [n["id"] for bank in new for n in bank if n["level"] == level]
        if not ids:
            raise ValueError("missing stage in the dot-product fixture")
        lines.append(f"    if (1) begin : stage_{level}")
        for net, name in (("baseline", "a"), ("candidate", "b")):
            for rail in "tf":
                wires = ", ".join(f"{net}.{rail}[{i}]" for i in ids)
                lines.append(f"        wire [{len(ids)-1}:0] {name}{rail} = {{{wires}}};")
        lines += [f"        always @(posedge baseline.fast[{level}]) begin",
                  f"            #{TRIAL.width_ps//2};",
                  "            if ((at ^ af) !== '1 || {at, af} !== {bt, bf})",
                  f'                $fatal(1, "incorrect pulse at level {level}");',
                  f"            #{TRIAL.width_ps};",
                  "            if ((at | af | bt | bf) !== '0)",
                  f'                $fatal(1, "missing spacer at level {level}");',
                  f"            checked[{level}]++;", "        end", "    end"]
    return "\n".join([*lines, "endmodule", ""])


def generate(out, check):
    graph = compile_dot()
    plan = schedule(graph, TRIAL)
    prove(graph, plan)
    files = {"graph.json": json.dumps(graph, separators=(",", ":"), sort_keys=True)+"\n",
             "plan.json": json.dumps(plan, indent=2, sort_keys=True)+"\n",
             "events.sv": fixture(graph, plan)}
    if not check:
        out.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        path = out/name
        if path.is_symlink():
            raise ValueError(f"refusing linked output {path}")
        if check:
            if path.read_text() != body:
                raise ValueError(f"stale file {path}")
        else:
            path.write_text(body)
    print(f"PASS both rails, {len(graph['nodes'])} to {plan['remaining']} cells, "
          f"{plan['net_sites']} sites saved including launch drivers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        generate(args.out, args.check)
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
    except (OSError, KeyError, ValueError) as error:
        parser.error(str(error))
