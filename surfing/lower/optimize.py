"""Reduce parity gates and the number of relays between logic levels."""

from collections import Counter, defaultdict
from heapq import heapify, heappop, heappush

from . import Rail, pack


def carry_chain(a, b, drivers):
    """Expand G | P & cin as majority cells, including multi-bit prefixes."""
    def pins(wire, op):
        kind, args = drivers.get(wire, (None, ()))
        return args if kind == op else ()

    def segments(g, p):
        # (Gh | Ph & Gl, Ph & Pl) composes high and low carry groups.
        if pins(g, "AND") and sorted(pins(g, "AND")) == sorted(pins(p, "XOR")):
            return [pins(g, "AND")]
        group = pins(g, "OR")
        prop = pins(p, "AND")
        for i, term in enumerate(group):
            pair = pins(term, "AND")
            for j, ph in enumerate(pair):
                if ph in prop:
                    low = segments(pair[1-j], prop[1-prop.index(ph)])
                    high = segments(group[1-i], ph)
                    if low and high:
                        return low + high
        return []

    for g, term in ((a, b), (b, a)):
        pair = pins(term, "AND")
        for i, p in enumerate(pair):
            chain = segments(g, p)
            if chain:
                return chain, pair[1-i]
    return (), None


def fuse_xor(gates, result, *, reduce=None):
    """Rebuild single-use parity trees with two or three inputs per cell."""
    uses = Counter(a.wire for a in result)
    absorb = set()
    for wire in reversed(gates):
        op, args = gates[wire]
        if uses[wire]:
            uses.update(a.wire for a in args)
            if op == "sxor":
                absorb.update(a.wire for a in args)
    depth = defaultdict(int)
    mapping = {}
    trees = {}
    fused = {}

    def emit(op, args):
        wire = min_id + len(fused)
        fused[wire] = op, args
        depth[wire] = 1 + max(depth[a.wire] for a in args)
        return Rail(wire)

    min_id = min(gates, default=0)
    for wire, (op, args) in gates.items():
        if not uses[wire]:
            continue
        terms = []
        for a in args:
            if a.wire in trees:
                terms.extend(trees.pop(a.wire))
            else:
                terms.append(mapping.get(a.wire, Rail(a.wire)))
            if a.invert:
                terms[-1] = ~terms[-1]
        if op != "sxor":
            mapping[wire] = emit(op, terms)
        elif uses[wire] == 1 and wire in absorb:
            trees[wire] = terms
        elif reduce:
            mapping[wire] = reduce(terms, emit)
        else:
            queue = [(depth[a.wire], a) for a in terms]
            heapify(queue)
            while len(queue) > 1:
                fanin = 2 + len(queue) % 2
                args = [heappop(queue)[1] for _ in range(fanin)]
                y = emit("sxor" if fanin == 2 else "sxor3", args)
                heappush(queue, (depth[y.wire], y))
            mapping[wire] = queue[0][1]
    return fused, [Rail(mapping.get(a.wire, a).wire, a.invert) for a in result]


def share(graph):
    """Move gates within slack and use the fewest relays for the chosen levels."""
    depth = graph["depth"]
    level = dict.fromkeys(graph["inputs"], 0)
    origin = {i: Rail(i) for i in graph["inputs"]}
    sinks = defaultdict(list)
    gates = {}
    for n in graph["nodes"]:
        i = n["id"]
        refs = [~origin[a] if inv else origin[a] for a, inv in zip(n["args"], n["invert"])]
        if n["op"] == "sbuf":
            origin[i] = refs[0]
            continue
        origin[i] = Rail(i)
        level[i] = n["level"]
        args = [a.wire for a in refs]
        gates[i] = dict(n, args=args, invert=[a.invert for a in refs])
        for k, a in enumerate(args):
            sinks[a].append((i, k))
    end = len(graph["inputs"]) + len(graph["nodes"])
    level[end] = depth + 1
    outputs = [origin[a].wire for a in graph["outputs"]]
    swaps = [origin[a].invert ^ inv for a, inv in zip(graph["outputs"], graph["output_invert"])]
    for k, a in enumerate(outputs):
        sinks[a].append((end, k))

    # At a given level, two loads can share a relay. A third needs
    # another one, including when those loads are themselves relays.
    def cost(wire):
        counts = Counter(level[j] for j, _ in sinks[wire])
        relays = count = 0
        for k in range(max(counts), level[wire]+1, -1):
            count = (count + counts[k] + 1) // 2
            relays += count
        return relays if count + counts[level[wire]+1] <= 2 else float("inf")

    # A move changes the relay cost only for the gate and its inputs.
    # Keep ties in place, so every accepted move removes at least one relay.
    changed = True
    while changed:
        changed = False
        for i in reversed(gates):
            inputs = set(gates[i]["args"])
            low = 1 + max(level[a] for a in inputs)
            high = min(level[j] for j, _ in sinks[i])
            if high == low + 1:
                continue
            old = level[i]

            def score(candidate):
                level[i] = candidate
                return sum(cost(a) for a in inputs) + cost(i), candidate != old

            level[i] = min(range(low, high), key=score)
            gates[i]["level"] = level[i]
            changed |= old != level[i]

    # Walk each tree back toward its source. Swap masks remain on the
    # original consumers, so one relay can feed both signs of a value.
    next_id = end + 1
    for wire, users in sinks.items():
        waiting = defaultdict(list)
        for j, pin in users:
            waiting[level[j]].append((outputs if j == end else gates[j]["args"], pin))
        for k in range(max(waiting), level[wire]+1, -1):
            for start in range(0, len(waiting[k]), 2):
                args = [wire]
                gates[next_id] = dict(id=next_id, op="sbuf", args=args, invert=[False], level=k-1)
                for pins, pin in waiting[k][start:start+2]:
                    pins[pin] = next_id
                waiting[k-1].append((args, 0))
                next_id += 1
    result = [Rail(i, swap) for i, swap in zip(outputs, swaps)]
    return pack(graph["name"], graph["launch"], graph["capture"], list(gates.values()), depth, result)
