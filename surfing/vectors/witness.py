"""Use Yosys SAT for capture values missed by the bounded candidate pool."""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .model import evaluate


def query(graph, excluded):
    # Keep graph labels out of the generated source. All indices and polarities
    # have already passed lower.prove.validate.
    ni, no = len(graph["launch"]), len(graph["outputs"])
    lines = [f"module witness(input [{ni-1}:0] word, output [{no-1}:0] result, output allowed);",
             f"wire [{len(graph['inputs'])+len(graph['nodes'])-1}:0] w;"]
    if "input_bits" in graph:
        for i, bit_id in enumerate(graph["input_bits"]):
            lines.append(f"assign w[{i}] = word[{bit_id}];")
    else:
        lines.append(f"assign w[{ni-1}:0] = word;")
    allowed = " & ".join(f"(word != {ni}'h{v:x})" for v in sorted(excluded)) or "1'b1"
    lines.append(f"assign allowed = {allowed};")

    def bit(i, invert):
        return ("~" if invert else "") + f"w[{i}]"

    for gate in graph["nodes"]:
        args=[bit(i,inv) for i,inv in zip(gate["args"],gate["invert"],strict=True)]
        if gate["op"]=="smaj":
            a,b,c=args
            expr=f"({a} & {b}) | ({b} & {c}) | ({a} & {c})"
        else:
            expr=(" & " if gate["op"]=="sand" else " ^ ").join(args)
        lines.append(f"assign w[{gate['id']}] = {expr};")
    for j,(i,inv) in enumerate(zip(graph["outputs"],graph["output_invert"],strict=True)):
        lines.append(f"assign result[{j}] = {bit(i,inv)};")
    return "\n".join([*lines,"endmodule",""])


def solve(graph, excluded, targets):
    """Try joint witnesses first, then split incompatible requirements."""
    extra=[]
    with TemporaryDirectory() as root:
        path=Path(root)/"query.v"
        path.write_text(query(graph,excluded))
        model=path.with_name("picked.json")
        work=[targets]
        while work:
            goal=work.pop()
            if not goal:
                continue
            cmd=" ".join(f"-set result[{i}] {v}" for i,v in goal)
            script=("read_verilog query.v; prep -top witness; "
                    f"sat -set allowed 1 {cmd} -show word -timeout 10 -dump_json picked.json")
            model.unlink(missing_ok=True)
            try:
                subprocess.run(["yosys","-q","-p",script],cwd=root,check=True,
                               capture_output=True,text=True,timeout=30)
            except subprocess.SubprocessError as err:
                raise ValueError("Yosys could not complete the capture witness search") from err
            if not model.is_file():
                if len(goal)==1:
                    bit,value=goal[0]
                    raise ValueError(f"no witness found for {graph['capture'][bit]}={value} outside training")
                cut=len(goal)//2
                work.extend([goal[cut:],goal[:cut]])
                continue
            signal,=json.loads(model.read_bytes())["signal"]
            value=signal["data"][0] if "data" in signal else signal["wave"][0]
            if (signal["name"]!="word" or len(value)!=len(graph["launch"])
                    or set(value)-{"0","1"}):
                raise ValueError("incomplete capture witness")
            word=int(value,2)
            result=evaluate(graph,word)[0]
            if word in excluded or any((result>>i)&1!=want for i,want in goal):
                raise ValueError("incorrect SAT witness")
            extra.append(word)
    return list(dict.fromkeys(extra))
