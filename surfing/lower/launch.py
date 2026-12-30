"""Replace input fanout relays with generated single and dual-output transmitters."""

from collections import Counter
from types import SimpleNamespace

from . import Netlist, Rail
from .schedule import _Plan, scheduler

# Folded arithmetic and narrow control footprints in 0.46 x 5.44 um sites.
SITES = {"sand": 12, "sbuf": 9, "smaj": 16, "sxor": 14, "sxor3": 15}


def sites(g, *, weak=False):
    """Count sites in the emitted clock trees, interface and data cells."""
    widths = dict(SITES, sand=10, sbuf=8) if weak else SITES
    counts = Counter(g.get("input_bits", g["inputs"]))
    tx = sum((n+1)//2 for n in counts.values())
    total = sum(18*(n//2) + 15*(n%2) for n in counts.values()) + 16*len(g["outputs"])
    banks = [2*tx] + [0]*g["depth"]
    for node in g["nodes"]:
        total += widths[node["op"]]
        banks[node["level"]] += 1
    chains = (max(banks)+63)//64
    total += chains*(9*len(banks) + 4*(2*(len(banks)+2)+4))
    for k, width in enumerate(banks):
        slots = 1 if k else 2
        n = width//slots
        small, extra = divmod(n, chains)
        for size, copies in ((small, chains-extra), (small+1, extra)):
            loads = size*slots
            total += 5*copies*((loads+31)//32+(loads+7)//8)
    return total


def _strip(g):
    """Remove alignment relays. A swap on a relay stays on its consuming pins."""
    ids = [Rail(i) for i in g["inputs"]]
    gates = {}

    def pins(wires, signs):
        return [~ids[i] if invert else ids[i] for i, invert in zip(wires, signs, strict=True)]

    for node in g["nodes"]:
        args = pins(node["args"], node["invert"])
        if node["op"] == "sbuf":
            ids.append(args[0])
        else:
            i = len(g["inputs"])+len(gates)
            gates[i] = node["op"], args
            ids.append(Rail(i))
    return Netlist(gates, pins(g["outputs"], g["output_invert"]))


def _signature(g, intern):
    """Canonical expressions share integer IDs so reconvergence never expands a tree."""
    net = _strip(g)
    refs = list(g.get("input_bits", g["inputs"]))
    uses = Counter()

    def canonical(pins):
        return tuple(Rail(refs[r.wire], r.invert) for r in pins)

    for op, pins in net.gates.values():
        key = op, canonical(pins)
        ident = intern.setdefault(key, len(g["launch"])+len(intern))
        uses[ident] += 1
        refs.append(ident)
    return uses, canonical(net.outputs)


def check_duplication(before, after):
    """Require the same arithmetic expressions, pin signs and packed outputs."""
    from .prove import validate
    validate(before)
    validate(after)
    if any(before[k] != after[k] for k in ("name", "launch", "capture")):
        raise ValueError("changed launch or capture interface")
    intern = {}
    if _signature(before, intern) != _signature(after, intern):
        raise ValueError("launch duplication changed the Boolean graph")


def _partition(plan, limit, mode):
    # The schedule's age counts stages back from the receiver. Each
    # consumer reserves 2**age leaf positions in the launcher's tree.
    widths, bases, totals = {}, {}, {}
    for i in plan.inputs:
        sinks = plan.sinks[i]
        if mode == "balanced":
            widths[i] = min(limit, (len(sinks)+1)//2)
            continue
        # Compare capacities as exponents. Shifting relative to each input's
        # latest sink keeps independent deep paths from allocating huge masks.
        ages = [plan.age[j] for j, _ in sinks]
        base = bases[i] = min(ages)
        total = totals[i] = sum(1 << (age-base) for age in ages)
        needed = (total+limit-1)//limit
        widths[i] = max(max(ages)+1, base+(needed-1).bit_length())
    maximum = max(widths.values())
    bits, indices = [], {}
    for i, width in widths.items():
        if mode == "balanced":
            loads = plan.sinks[i]
            for k, target in enumerate(loads):
                indices[target] = len(bits)+k*width//len(loads)
            bits.extend([i]*width)
            continue
        exponent = maximum if mode == "global" else width
        capacity = 1 << min(exponent-bases[i], (totals[i]-1).bit_length())
        free = 0
        for j, pin in sorted(plan.sinks[i], key=lambda p: -plan.age[p[0]]):
            weight = 1 << (plan.age[j]-bases[i])
            if free < weight:
                bits.append(i)
                free = capacity
            free -= weight
            indices[j, pin] = len(bits)-1

    offset = len(bits)-len(plan.inputs)

    def remap(i, refs):
        return [Rail(indices[i, pin] if ref.wire < len(plan.inputs) else ref.wire+offset,
                     ref.invert) for pin, ref in enumerate(refs)]

    gates = {i+offset: (op, remap(i, pins)) for i, (op, pins) in plan.gates.items()}
    net = Netlist(gates, remap(plan.rx, plan.outputs))
    region = SimpleNamespace(launch=list(range(len(bits))), capture=plan.region.capture,
                             manifest=plan.region.manifest)
    return bits, region, net


def candidates(graph):
    """Yield the original graph and distinct partitions under one or two TX2 cells per bit."""
    if "input_bits" in graph or graph.get("capture_lead"):
        raise ValueError("expected a strict graph with one input pair per launch bit")
    yield graph
    region = SimpleNamespace(launch=graph["launch"], capture=graph["capture"],
                             manifest={"top": graph["name"]})
    plan = _Plan(region, _strip(graph))
    seen = set()
    for limit in (4, 2):
        for mode in ("balanced", "global", "local"):
            bits, physical, net = _partition(plan, limit, mode)
            if len(bits) == len(plan.inputs):
                continue
            key = tuple(bits), tuple(ref.wire for _, refs in net.gates.values() for ref in refs
                                     if ref.wire < len(bits)), tuple(net.outputs)
            if key in seen:
                continue
            seen.add(key)
            candidate = scheduler(physical, net)
            candidate.update(input_bits=bits, launch=graph["launch"].copy())
            yield candidate


def _advance(g, lead):
    """Remove private receiver relays, replacing each former load with one capture."""
    if not lead:
        return g
    nodes = {n["id"]: n for n in g["nodes"]}
    uses = Counter(g["outputs"])
    for n in nodes.values():
        uses.update(n["args"])
    outputs = g["outputs"].copy()
    signs = g["output_invert"].copy()
    for j, wire in enumerate(outputs):
        for _ in range(lead):
            n = nodes[wire]
            if n["op"] != "sbuf" or uses[wire] != 1 or n["level"] == 1:
                break
            del nodes[wire]
            wire = n["args"][0]
            outputs[j] = wire
            signs[j] ^= n["invert"][0]
    # Preserve the canonical graph digest if no private tail was removable.
    if len(nodes) == len(g["nodes"]):
        return g
    ids = {i: i for i in g["inputs"]}
    kept = []
    for i, n in nodes.items():
        ids[i] = len(ids)
        kept.append(dict(n, id=ids[i], args=[ids[a] for a in n["args"]]))
    return dict(g, nodes=kept, depth=kept[-1]["level"], capture_lead=lead,
                outputs=[ids[i] for i in outputs], output_invert=signs)


def duplicate(graph, *, capture_lead=0, score=None):
    """Compare legal partitions at no increase in depth, with optional early capture."""
    if type(capture_lead) is not int or capture_lead not in (0, 1, 2):
        raise ValueError("capture lead must be 0, 1 or 2")
    cost = sites if score is None else score
    return min((_advance(g, capture_lead) for g in candidates(graph)
                if g["depth"] <= graph["depth"]),
               key=lambda g: (cost(g), g["depth"], len(g["nodes"])))
