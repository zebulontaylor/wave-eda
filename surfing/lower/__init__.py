"""Map a registered Yosys region to a level-balanced dual-rail pulse graph."""

from collections import defaultdict
from graphlib import TopologicalSorter
from heapq import heappop, heappush
import json
from pathlib import Path
import subprocess
import tempfile
from typing import NamedTuple

from frontend import check_wave


class Rail(NamedTuple):
    wire: int
    invert: bool = False

    def __invert__(self):
        return Rail(self.wire, not self.invert)


class Netlist(NamedTuple):
    """Inputs occupy the first IDs, followed by gates in topological order."""

    gates: dict[int, tuple[str, list[Rail] | tuple[Rail, ...]]]
    outputs: list[Rail]


class Region:
    """One structurally checked region and its optional word-level view."""

    def __init__(self, manifest, module, sources=(), *, merge=False, allow_bypass=False):
        self.manifest = manifest
        self.module = module
        self.sources = tuple(Path(path) for path in sources)
        self.merge = merge
        self.pins = check_wave.check_surfing(module, manifest, allow_bypass=allow_bypass)
        self.launch = list(check_wave.port_bits(module, manifest["launch"], "input").values())
        self.capture = list(self.pins["capture"])
        self._words = None

    @classmethod
    def read(cls, manifest_path, sources, *, merge=False, allow_bypass=False):
        manifest = check_wave.read_manifest(Path(manifest_path))
        sources = tuple(Path(path) for path in sources)
        if not sources:
            raise ValueError("expected at least one RTL source")
        module = check_wave.elaborate(manifest["top"], sources, merge=merge)
        return cls(manifest, module, sources, merge=merge, allow_bypass=allow_bypass)

    def words(self):
        """Return the flattened Yosys top before techmap. Bit IDs are local to this view."""
        if self._words is None:
            top = self.manifest["top"]
            passes = (f"hierarchy -check -top {top}; proc; flatten -noscopeinfo; "
                      "check -assert; opt_clean; check -assert")
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "words.json"
                subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire", "-p", passes,
                                "-o", path, *(p.absolute() for p in self.sources)], check=True)
                self._words = json.loads(path.read_text())["modules"][top]
        return self._words

    def generic(self):
        return logic(self)


def majority(a, b, drivers):
    """Recognize an OR of pairwise products or a generate/propagate carry."""
    def inputs(bit, kind):
        op, pins = drivers.get(bit, (None, ()))
        return pins if op == kind else ()

    for x, y in ((a, b), (b, a)):
        product = inputs(x, "AND")
        if not product:
            continue
        term = inputs(y, "AND")
        for i, value in enumerate(term):
            if sorted(inputs(value, "XOR")) == sorted(product):
                return (*product, term[1-i])
        pair = inputs(y, "OR")
        if pair:
            terms = [product, *(inputs(z, "AND") for z in pair)]
            bits = sorted(set().union(*terms))
            if (len(bits) == 3 and len({frozenset(t) for t in terms}) == 3
                    and all(len(set(t)) == 2 for t in terms)):
                return bits
    return ()


def logic(region, *, ripple=None):
    """Follow only the launch and capture pins selected by the region checker."""
    cells = region.module["cells"]

    def bit(path):
        inst, pin = path.rsplit("/", 1)
        return cells[inst]["connections"][pin][0]

    launch = region.launch
    values = {bit(region.pins["launch"][name]): Rail(i) for i, name in enumerate(launch)}
    roots = [bit(endpoint["pin"]) for endpoint in region.pins["capture"].values()]
    drivers = {}
    for path in region.pins["internal"]:
        cell = cells[path.rsplit("/", 1)[0]]
        pins = cell["connections"]
        drivers[bit(path)] = (cell["type"][2:-1], [pins[p][0] for p in "ABS" if p in pins])

    gates = {}
    shared = {}

    def gate(op, *args):
        if ripple and (op, args) in shared:
            return shared[op, args]
        wire = len(launch) + len(gates)
        gates[wire] = op, args
        if ripple:
            shared[op, args] = Rail(wire)
        return Rail(wire)

    # A residual tie on a mux arm (e.g. a shift's zero fill) removes
    # that product or leaves just its select. No DC level drives a rail.
    def arm(data, select):
        if data == "0":
            return None
        if data == "1":
            return select
        return gate("sand", values[data], select)

    order = TopologicalSorter({y: pins for y, (_, pins) in drivers.items()})
    for y in order.static_order():
        if y not in drivers:
            continue
        op, pins = drivers[y]
        if op in ("MUX", "NMUX"):
            a, b, s = pins
            if isinstance(s, str):
                raise ValueError("unsupported constant mux select")
            left, right = arm(a, ~values[s]), arm(b, values[s])
            out = ~(gate("sand", ~left, ~right)) if left and right else left or right
            if out is None:
                raise ValueError("constant mux output has no pulse source")
            values[y] = ~out if op == "NMUX" else out
            continue
        if any(isinstance(p, str) for p in pins):
            raise ValueError(f"unsupported constant input to {op}")
        args = [values[p] for p in pins]
        if op == "NOT":
            values[y] = ~args[0]
        elif op in ("XOR", "XNOR"):
            out = gate("sxor", *args)
            values[y] = ~out if op == "XNOR" else out
        elif op in ("AND", "NAND", "ANDNOT", "OR", "NOR", "ORNOT"):
            if ripple and op == "OR":
                chain, cin = ripple(*pins, drivers)
                if chain:
                    cell = values[cin]
                    for a, b in chain:
                        cell = gate("smaj", values[a], values[b], cell)
                    values[y] = cell
                    continue
            carry = majority(*pins, drivers) if op == "OR" else ()
            if carry:
                values[y] = gate("smaj", *(values[p] for p in carry))
                continue
            a, b = args
            if op.endswith("NOT"):
                b = ~b
            out = gate("sand", ~a, ~b) if "OR" in op else gate("sand", a, b)
            values[y] = ~out if op in ("NAND", "OR", "ORNOT") else out
        else:
            raise ValueError(f"unsupported gate {op}")
    return Netlist(gates, [values[y] for y in roots])


def balance(name, launch, capture, gates, result):
    # Work back from the receivers. Pair the two shortest remaining paths
    # under one relay until a driver has at most two loads. An output tap
    # counts as a load even if another receiver uses the opposite polarity.
    inputs = list(range(len(launch)))
    outputs = len(launch) + len(gates)
    cells = {outputs: ("receive", list(result))}
    loads = defaultdict(list)
    for i, ref in enumerate(result):
        heappush(loads[ref.wire], (0, outputs, i))
    for wire in reversed(range(outputs)):
        uses = loads[wire]
        if not uses:
            if wire < len(inputs):
                raise ValueError(f"{launch[wire]} has no load after mapping")
            continue  # Gate absorbed into a majority.
        while len(uses) > 2:
            relay = outputs + len(cells)
            cells[relay] = ("sbuf", [Rail(wire)])
            for _ in range(2):
                distance, sink, pin = heappop(uses)
                args = cells[sink][1]
                args[pin] = Rail(relay, args[pin].invert)
            heappush(uses, (distance + 1, relay, 0))
        if wire in gates:
            op, refs = gates[wire]
            cells[wire] = op, list(refs)
            height = 1 + max(d for d, _, _ in uses)
            for i, ref in enumerate(refs):
                heappush(loads[ref.wire], (height, wire, i))

    # The reverse insertion order now visits drivers before users. Place
    # each gate at its earliest level, then align all taps at the receiver.
    levels = dict.fromkeys(inputs, 0)
    nodes = []

    def place(op, args, level):
        index = len(launch) + len(nodes)
        nodes.append(dict(id=index, op=op, args=[a.wire for a in args],
                          invert=[a.invert for a in args], level=level))
        levels[index] = level
        return index

    wires = {i: i for i in inputs}
    for wire in reversed(cells):
        op, args = cells[wire]
        target = max(levels[wires[a.wire]] for a in args)
        if wire == outputs:
            target = max(target, 1)
        aligned = []
        for arg in args:
            source = wires[arg.wire]
            while levels[source] < target:
                source = place("sbuf", [Rail(source)], levels[source] + 1)
            aligned.append(Rail(source, arg.invert))
        if wire != outputs:
            wires[wire] = place(op, aligned, target + 1)

    return pack(name, launch, capture, nodes, target, aligned)


def pack(name, launch, capture, nodes, target, aligned):
    inputs = list(range(len(launch)))
    ids = {i: i for i in inputs}
    nodes.sort(key=lambda n: n["level"])
    for node in nodes:
        index = len(ids)
        ids[node["id"]] = index
        node["id"] = index
        node["args"] = [ids[i] for i in node["args"]]
    return dict(name=name, inputs=inputs, nodes=nodes, depth=target,
                outputs=[ids[a.wire] for a in aligned],
                output_invert=[a.invert for a in aligned], launch=launch, capture=capture)


def lower(module, manifest, *, optimize=False):
    """Map a check_wave.elaborate() module. Use compile_region for the RTL proof."""
    return map_region(Region(manifest, module), optimize=optimize)


def map_region(region, *, mapper=None, scheduler=None, optimize=False):
    """Run a mapper or scheduler in isolation. The returned graph is unproved."""
    from .pipeline import candidates

    graphs = (g for _, g in candidates(region, mapper, scheduler, optimize) if g is not None)
    return min(graphs, key=lambda g: (len(g["nodes"]), g["depth"]))


def compile_region(manifest_path, sources, *, merge=False, allow_bypass=False, **options):
    """Read registered RTL, map and schedule its data paths, then prove the result."""
    from .pipeline import build

    region = Region.read(manifest_path, sources, merge=merge, allow_bypass=allow_bypass)
    return build(region, reserved=[manifest_path], **options)[0]
