"""Build leveled parity networks from affine maps of the checked launch bits."""

from functools import reduce
from graphlib import TopologicalSorter
from heapq import heappop, heappush
from itertools import combinations
from operator import and_, or_, xor
from pathlib import Path
import subprocess
import tempfile

from . import Netlist, Rail
from .prove import miter, validate


def _indices(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask -= bit


def coefficients(region):
    """Read affine functions directly from the techmapped Yosys pins.

    Bit i represents launch i. The bit above all launch bits is the
    constant coefficient. XOR cancels repeated appearances of a bit.
    """
    cells = region.module["cells"]
    bias = 1 << len(region.launch)

    def pin(path):
        instance, port = path.rsplit("/", 1)
        return cells[instance]["connections"][port][0]

    values = {pin(region.pins["launch"][name]): 1 << i for i, name in enumerate(region.launch)}
    values.update({"0": 0, "1": bias})
    gates = {}
    for path in region.pins["internal"]:
        cell = cells[path.rsplit("/", 1)[0]]
        op = cell["type"]
        if op not in ("$_XOR_", "$_XNOR_", "$_NOT_", "$_BUF_"):
            raise ValueError(f"linear mapper requires XOR or inversion, found {op} at {path}")
        pins = cell["connections"]
        args = [pins[k][0] for k in "AB" if k in pins]
        gates[pin(path)] = args, op in ("$_XNOR_", "$_NOT_")
    for wire in TopologicalSorter({k: a for k, (a, _) in gates.items()}).static_order():
        if wire in gates:
            args, invert = gates[wire]
            values[wire] = reduce(xor, (values[k] for k in args), bias if invert else 0)
    result = [values[pin(endpoint["pin"])] for endpoint in region.pins["capture"].values()]
    for name, mask in zip(region.capture, result, strict=True):
        if not mask & (bias - 1):
            raise ValueError(f"{name} is constant after XOR cancellation and has no pulse source")
    if reduce(or_, result) & (bias - 1) != bias - 1:
        raise ValueError("a launch bit has no load after XOR cancellation")
    return result


def _factors(active, window, emit):
    """Share pairs or triples across rows using compact output membership masks."""
    supports = {}
    for row, wires in active.items():
        for wire in wires:
            supports[wire] = supports.get(wire, 0) | (1 << row)

    def overlap(pins):
        return reduce(and_, (supports[i] for i in pins))

    def priority(pins, common):
        saved = (len(pins) - 1) * (common.bit_count() - 1)
        return -saved, -len(pins), pins

    # Restrict pair and triple enumeration to nearby IDs. This bounds the
    # work even when a parity output contains thousands of launch bits.
    queue = []
    wires = sorted(supports)
    for i, wire in enumerate(wires):
        nearby = wires[i+1:i+window]
        for size in (1, 2):
            for other in combinations(nearby, size):
                pins = (wire, *other)
                common = overlap(pins)
                if common.bit_count() > 1:
                    heappush(queue, priority(pins, common))

    shared = {row: [] for row in active}
    while queue:
        item = heappop(queue)
        pins = item[2]
        common = overlap(pins)
        if common.bit_count() < 2:
            continue
        updated = priority(pins, common)
        if updated != item:
            heappush(queue, updated)
            continue
        wire = emit(pins)
        for i in pins:
            supports[i] ^= common
        for row in _indices(common):
            shared[row].append(wire)
    for row, pins in active.items():
        active[row] = [p for p in pins if (supports[p] >> row) & 1]
    return shared


def network(width, masks, window=0):
    """Pack disjoint term sets in each output. A shared gate is emitted once."""
    gates = {}

    def emit(pins):
        wire = width + len(gates)
        gates[wire] = ("sxor" if len(pins) == 2 else "sxor3", [Rail(p) for p in pins])
        return wire

    active = {row: list(_indices(m & ((1 << width) - 1))) for row, m in enumerate(masks)}
    out = [None] * len(masks)
    while active:
        next_rows = _factors(active, window, emit) if window else {row: [] for row in active}
        for row, wires in active.items():
            # Pack residual terms into complete levels without launching a
            # lone relay unless the common terms left one wire unmatched.
            if len(wires) <= 1:
                next_rows[row].extend(wires)
            else:
                n = (len(wires)+2)//3
                start = 0
                for i in range(n):
                    size = 2 if i < 3*n - len(wires) else 3
                    next_rows[row].append(emit(wires[start:start+size]))
                    start += size
        active = {}
        for row, wires in next_rows.items():
            if len(wires) > 1:
                active[row] = wires
            elif wires:
                out[row] = Rail(wires[0], bool(masks[row] >> width))
            else:
                raise ValueError("empty affine term set")
    return Netlist(gates, out)


def grouped(width, masks, size):
    """Share repeated parities within and across contiguous groups of input bits."""
    from surfing.energy.parity import reduce as pack

    if type(size) is not int or not 2 <= size <= width:
        raise ValueError("group size must be between two and the launch width")
    gates, cache = {}, {}

    def emit(op, args):
        key = tuple(args)
        if key not in cache:
            result = Rail(width + len(gates))
            gates[result.wire] = op, key
            cache[key] = result
        return cache[key]

    outputs = []
    group_mask = (1 << size) - 1
    for mask in masks:
        support = mask & ((1 << width) - 1)
        row = []
        while support:
            first = (support & -support).bit_length() - 1
            block = support & (group_mask << ((first // size) * size))
            support ^= block
            row.append(pack([Rail(i) for i in _indices(block)], emit))
        ref = pack(row, emit)
        outputs.append(~ref if mask >> width else ref)
    return Netlist(gates, outputs)


def best_group(region, masks):
    """Screen group sizes with a legal latest-level schedule before full retiming."""
    from .launch import sites
    from .schedule import _Plan

    width = len(region.launch)
    if width < 2:
        raise ValueError("group search needs at least two inputs")
    best = None
    for size in range(2, min(width, 16) + 1):
        net = grouped(width, masks, size)
        plan = _Plan(region, net)
        tentative = plan.emit(plan.age, plan.cost())
        key = sites(tentative), tentative["depth"], len(tentative["nodes"])
        if best is None or key < best:
            chosen = f"groups_{size}", net
            best = key
    return chosen


def mappings(region, *, search=False):
    masks = coefficients(region)
    width = len(region.launch)
    yield "packed", network(width, masks)
    if len(masks) > 1:
        yield "shared", network(width, masks, window=8)
        if search and width >= 2:
            yield best_group(region, masks)


def certify(region, graph):
    """Reconstruct every output coefficient and sign on the actual scheduled rails."""
    validate(graph, region)
    bias = 1 << len(region.launch)
    values = [1 << i for i in graph.get("input_bits", graph["inputs"])]

    def read(wire, invert):
        return values[wire] ^ (bias if invert else 0)

    for node in graph["nodes"]:
        if node["op"] not in ("sbuf", "sxor", "sxor3"):
            raise ValueError(f"nonlinear graph cell {node['op']}")
        value = 0
        for wire, invert in zip(node["args"], node["invert"], strict=True):
            value ^= read(wire, invert)
        values.append(value)
    for label, mask, wire, inv in zip(region.capture, coefficients(region), graph["outputs"],
                                      graph["output_invert"], strict=True):
        if read(wire, inv) != mask:
            raise ValueError(f"affine coefficient mismatch at {label}")
    return True


def prove_basis(region, graph):
    """Compare the true and false registered rails over zero and all unit vectors.

    After the affine check, the bias and every column characterize the
    function completely. The selector can also exceed the last input
    index, which makes the full input word zero.
    """
    certify(region, graph)
    rtl = miter(graph, region.manifest, region.module)
    width = len(region.launch)
    basis = f"""
module affine_miter(input clk, input [{width.bit_length()-1}:0] index, output ok);
    wire [{width-1}:0] word = {width}'d1 << index;
    surf_miter check_rails(clk, word, ok);
endmodule
"""
    script = ("hierarchy -check -top affine_miter; proc; flatten; techmap; opt; "
              "check -assert; "
              "sat -seq 3 -prove-skip 2 -prove ok 1 -verify -timeout 30")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"basis.sv"
        path.write_text(rtl + basis)
        subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire", "-p", script,
                        *(p.absolute() for p in region.sources), path],
                       check=True, text=True, stderr=subprocess.PIPE)
    return rtl
