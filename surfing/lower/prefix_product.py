"""Reduce shared partial products with Dadda counters and a final prefix adder."""

from collections import Counter
from pathlib import Path
import subprocess
import tempfile

from . import Netlist, Rail
from .arithmetic import UnsupportedArithmetic, _substitute, terms
from .prefix import add_columns
from .prove import validate, validate_netlist


def _columns(coefficients, width, product):
    # Each coefficient is an integer with one bit for each required copy
    # of a monomial. For example, ab + ab needs one ab at the next weight.
    columns = [[] for _ in range(width)]
    for factors, coefficient in sorted(coefficients.items()):
        weight = coefficient % (1 << width)
        if weight:
            ref = product(factors)
            while weight:
                columns[(weight & -weight).bit_length()-1].append(ref)
                weight &= weight - 1
    return columns


def _reduce(columns, cell, levels):
    """Compressor outputs become available in the next reduction round."""
    peak = max(map(len, columns))
    targets = [2]
    while targets[-1] < peak:
        targets.append(3 * targets[-1] // 2)
    for height in reversed(targets[:-1]):
        out = [[] for _ in columns]
        for i, col in enumerate(columns):
            pins = sorted(col, key=lambda x: levels[x.wire], reverse=True)
            while len(pins) + len(out[i]) > height:
                n = 2 if len(pins) + len(out[i]) == height+1 else 3
                refs = [pins.pop() for _ in range(n)]
                out[i].append(cell("sxor" if n == 2 else "sxor3", *refs))
                if i+1 < len(out):
                    out[i+1].append(cell("sand" if n == 2 else "smaj", *refs))
            out[i].extend(pins)
        columns = out
    if len(columns) < 2 or any(not c for c in columns[:-1]):
        raise UnsupportedArithmetic("prefix product needs contiguous data columns")
    return columns


def _witness(region):
    n = len(region.launch)
    gates = {}
    levels = [0] * n
    products = {}

    def cell(op, *args):
        wire = len(levels)
        gates[wire] = op, args
        levels.append(1 + max(levels[a.wire] for a in args))
        return Rail(wire)

    def product(factors):
        if len(factors) == 1 or factors[0] == factors[1]:
            return Rail(factors[0])
        if factors not in products:
            products[factors] = cell("sand", *(Rail(i) for i in factors))
        return products[factors]

    rows = []
    for _, width, coefficients in terms(region):
        initial = _columns(coefficients, width, product)
        rows.append(_reduce(initial, cell, levels))
    if not products:
        raise UnsupportedArithmetic("prefix product requires variable partial products")
    split = len(levels)
    outputs = [ref for columns in rows for ref in add_columns(cell, columns)]
    return Netlist(gates, outputs), split, rows


def mapper(region):
    """Share monomials across capture words before scheduling their pulse trees."""
    return _witness(region)[0]


def _signature(inputs, net, dictionary):
    """Intern equal expressions across both DAGs, ignoring only transparent buffers."""
    values = [Rail(i) for i in inputs]

    def resolve(pin):
        return ~values[pin.wire] if pin.invert else values[pin.wire]

    for op, args in net.gates.values():
        pins = tuple(sorted(map(resolve, args)))
        if op == "sbuf":
            values.append(pins[0])
        else:
            key = op, pins
            values.append(Rail(dictionary.setdefault(key, len(inputs) + len(dictionary))))
    return tuple(map(resolve, net.outputs))


def _suffix_rtl(net, split, rows):
    """Make both carry-save rows symbolic and check the instantiated prefix logic."""
    def bit(r):
        return ("~" if r.invert else "") + f"w{r.wire}"

    def vector(bits):
        return "{" + ",".join(reversed(bits)) + "}"

    pins = sorted({bit(x) for word in rows for col in word for x in col})
    lines = ["module prefix_sum(input " + ",".join(pins) + ", output ok);"]
    for wire, (op, args) in net.gates.items():
        if wire < split:
            continue
        values = list(map(bit, args))
        if op == "smaj":
            a, b, c = values
            rhs = f"({a} & {b}) | ({a} & {c}) | ({b} & {c})"
        elif op in ("sand", "sxor", "sxor3"):
            rhs = (" & " if op == "sand" else " ^ ").join(values)
        else:
            raise ValueError(f"unexpected prefix primitive {op}")
        lines.append(f"wire w{wire} = {rhs};")
    checks = []
    start = 0
    for columns in rows:
        a, b = [vector([bit(col[i]) if len(col) > i else "1'b0" for col in columns])
                for i in range(2)]
        z = vector(list(map(bit, net.outputs[start:start+len(columns)])))
        checks.append(f"({z} == ({a} + {b}))")
        start += len(columns)
    return "\n".join([*lines, "assign ok = " + " && ".join(checks) + ";", "endmodule"])


def certify(region, graph):
    """Check the scheduled logic, polynomial cut and symbolic prefix suffix."""
    validate(graph, region)
    if "input_bits" in graph:
        return False
    net, split, rows = _witness(region)
    validate_netlist(region, net)

    def refs(args, invert):
        return [Rail(i, inv) for i, inv in zip(args, invert, strict=True)]

    actual = Netlist({g["id"]: (g["op"], refs(g["args"], g["invert"])) for g in graph["nodes"]},
                     refs(graph["outputs"], graph["output_invert"]))
    expressions = {}
    if (_signature(graph["inputs"], actual, expressions)
            != _signature(graph["inputs"], net, expressions)):
        raise ValueError("prefix product graph differs from the witness")

    front = dict(inputs=graph["inputs"], nodes=[])
    for wire, (op, args) in net.gates.items():
        if wire >= split:
            break
        if any(x.invert for x in args):
            raise ValueError("unexpected inversion before prefix cut")
        front["nodes"].append(dict(id=wire, op=op, args=[x.wire for x in args]))
    for columns, (_, width, poly) in zip(rows, terms(region), strict=True):
        if len(columns) != width or any(len(c) > 2 or any(x.invert for x in c) for c in columns):
            raise ValueError("bad carry-save boundary")
        assigned = [(i, ref.wire) for i, col in enumerate(columns) for ref in col]
        got = _substitute(front, assigned, width)
        spec = Counter()
        for factors, weight in poly.items():
            spec[tuple(dict.fromkeys(factors))] += weight  # x AND x = x
        if any((spec[k] - got[k]) % (1 << width) for k in set(spec) | set(got)):
            raise ValueError("carry-save rows differ from source arithmetic")

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "prefix_sum.v"
        path.write_text(_suffix_rtl(net, split, rows))
        script = "prep -top prefix_sum; sat -prove ok 1 -timeout 30 -verify"
        subprocess.run(["yosys", "-q", "-f", "verilog -noautowire", "-p", script, path],
                       check=True, text=True, stderr=subprocess.PIPE)
    return True
