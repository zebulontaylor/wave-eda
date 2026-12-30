"""Lower word-level sums and products to weighted two- and three-input counters."""

from collections import Counter, defaultdict
from graphlib import TopologicalSorter
from heapq import heapify, heappop, heappush

from frontend import check_wave
from . import Netlist, Rail


class UnsupportedArithmetic(ValueError):
    """The arithmetic mapper cannot cover the complete registered region."""


class _Words:
    """Resolve Q/D boundaries in the word-level view, which has its own bit IDs."""

    def __init__(self, region, *, extra=()):
        m = region.words()

        def bank(key, direction, order):
            labels = check_wave.port_bits(m, region.manifest[key], direction)
            if list(labels.values()) != order:
                raise ValueError(f"word-level {key} labels changed")
            return list(labels)

        launch = bank("launch", "input", region.launch)
        capture = bank("capture", "output", region.capture)
        clock = m["ports"][region.manifest["clock"]]["bits"]
        pins = {bit: i for i, bit in enumerate(launch)}
        registers = {}
        self.inputs = {}
        self.ops = {}
        self.driver = {}
        self.uses = Counter()
        self.signed = set()
        for name, cell in m["cells"].items():
            kind = cell["type"]
            p, c = cell["parameters"], cell["connections"]
            if kind == "$dff":
                if c["CLK"] != clock or int(p["CLK_POLARITY"], 2) != 1:
                    raise UnsupportedArithmetic("expected positive edge of the region clock")
                for q, d in zip(c["Q"], c["D"], strict=True):
                    registers[q] = d
                    if d in pins:
                        self.inputs[q] = pins[d]
                continue
            if kind not in ("$mul", "$add", *extra):
                raise UnsupportedArithmetic(f"unsupported word-level cell {kind}")
            unary = kind == "$not"
            for port in ("AY" if unary else "ABY"):
                if len(c[port]) != int(p[port + "_WIDTH"], 2):
                    raise ValueError(f"{name} has wrong {port} width")
            if int(p["A_SIGNED"], 2) and (unary or int(p["B_SIGNED"], 2)):
                self.signed.add(name)
            # The prefix mapper treats bitwise NOT as XNOR against zero.
            b = ["0"] if unary else c["B"]
            self.ops[name] = ("$xnor" if unary else kind, c["A"], b, c["Y"])
            for y in c["Y"]:
                self.driver[y] = name
            self.uses.update(c["A"] + b)
        if not self.ops or any(bit not in registers for bit in capture):
            raise UnsupportedArithmetic("expected arithmetic with registered outputs")
        self.roots = [registers[bit] for bit in capture]
        self.uses.update(self.roots)
        for bit in self.uses:
            if bit not in self.inputs and bit not in self.driver and bit != "0" and not (extra and bit == "1"):
                raise UnsupportedArithmetic("expected launch bits, arithmetic, or zero fill")

    def order(self):
        parents = {name: list(dict.fromkeys(self.driver[x] for x in a + b if x in self.driver))
                   for name, (_, a, b, _) in self.ops.items()}
        return TopologicalSorter(parents).static_order()


def _plans(columns, levels):
    """Keep alternative carry arrivals, bounded even on tall partial-product columns."""
    # The cost of aligning output bits is n*depth - sum(arrivals). Charge
    # each arrival here and restore the common depth when ranking prefixes.
    states = {(0, ()): (0, ())}
    for index, column in enumerate(columns, 1):
        fresh = tuple(levels[r.wire] for r in column)
        choices = {}
        for (depth, incoming), (cost, plan) in states.items():
            n = len(fresh) + len(incoming)
            # An even height needs one half adder. Sample its position
            # uniformly when a column has more than eight possible slots.
            last = n // 2 - 1
            if n < 2 or n % 2:
                slots = (-1,)
            elif last < 8:
                slots = range(last + 1)
            else:
                slots = [i * last // 7 for i in range(8)]
            for half in slots:
                arrivals = list(fresh + incoming)
                heapify(arrivals)
                carries = []
                extra = 0
                while len(arrivals) > 1:
                    pins = [heappop(arrivals) for _ in range(2 if len(carries) == half else 3)]
                    extra += len(pins) * pins[-1] - sum(pins)
                    carries.append(pins[-1] + 1)
                    heappush(arrivals, pins[-1] + 1)
                arrival = arrivals[0] if arrivals else 0
                key = max(depth, arrival), tuple(carries)
                candidate = cost + extra - arrival, plan + (half,)
                if key not in choices or candidate < choices[key]:
                    choices[key] = candidate

        def score(key):
            height, carries = key
            return height, choices[key][0] + index * height, carries

        states = {key: choices[key] for key in sorted(choices, key=score)[:8]}
    return states[min(states, key=score)][1]


def mapper(region):
    """Build a deterministic Netlist. Materialize any word that must wrap before reuse."""
    words = _Words(region)
    levels = [0] * len(region.launch)
    gates = {}
    bits = {bit: Rail(i) for bit, i in words.inputs.items()}
    bits["0"] = None
    pending = {}

    def gate(op, args):
        wire = len(levels)
        gates[wire] = op, args
        levels.append(1 + max(levels[a.wire] for a in args))
        return Rail(wire)

    def materialize(name):
        cols = pending.pop(name)
        result = words.ops[name][3]
        incoming = []
        for index, half in enumerate(_plans(cols, levels)):
            heap = [(levels[x.wire], x) for x in cols[index] + incoming]
            heapify(heap)
            incoming = []
            while len(heap) > 1:
                pair = len(incoming) == half
                pins = tuple(heappop(heap)[1] for _ in range(2 if pair else 3))
                total = gate("sxor" if pair else "sxor3", pins)
                # The carry out of the most significant bit has weight 0
                # modulo 2**width. Keep a slot so the half index still advances.
                carry = gate("sand" if pair else "smaj", pins) if index+1 < len(cols) else None
                incoming.append(carry)
                heappush(heap, (levels[total.wire], total))
            bits[result[index]] = heap[0][1] if heap else None

    def read(bit):
        if bit not in bits:
            materialize(words.driver[bit])
        return bits[bit]

    def add_term(port, cols):
        source = words.driver.get(port[0])
        if source in pending:
            y = words.ops[source][3]
            size = min(len(port), len(y))
            packed = y[:size] == port[:size] and all(x == "0" for x in port[size:])
            # A reused producer is cheaper to convert once. A truncated
            # producer can only be lifted if no discarded carry is visible.
            if packed and all(words.uses[x] <= 1 for x in y):
                raw = pending[source]
                bound = sum(len(c) << i for i, c in enumerate(raw))
                if len(cols) <= size or bound < 1 << size:
                    for out, terms in zip(cols, raw):
                        out.extend(terms)
                    del pending[source]
                    return
        for out, bit in zip(cols, port):
            ref = read(bit)
            if ref is not None:
                out.append(ref)

    for name in words.order():
        kind, a, b, y = words.ops[name]
        width = len(y)
        cols = [[] for _ in y]
        if name in words.signed:
            # Two's-complement add and multiply agree with unsigned
            # arithmetic modulo 2**width after extending both operands.
            a = a + [a[-1]] * (width - len(a))
            b = b + [b[-1]] * (width - len(b))
        if kind == "$add":
            add_term(a, cols)
            add_term(b, cols)
        else:
            left = [read(x) for x in a[:width]]
            right = [read(x) for x in b[:width]]
            for i, x in enumerate(left):
                if x is not None:
                    for j, z in enumerate(right[:width-i]):
                        if z is not None:
                            cols[i+j].append(gate("sand", (x, z)))
        pending[name] = cols
    result = [read(x) for x in words.roots]
    if None in result:
        raise UnsupportedArithmetic("constant receiver lacks a pulsed source")
    return Netlist(gates, result)


def _spec(words):
    """Interpret complete RTL operands as nonnegative polynomials in launch bits.

    Each key is a monomial, e.g. (2, 5) means input 2 AND input 5. Use
    integer coefficients throughout and reject observable intermediate
    wrap. Only a receiver word may discard an unchecked high carry.
    """
    polys = {}

    def operand(port):
        if all(x in words.inputs or x == "0" for x in port):
            result = Counter()
            for i, bit in enumerate(port):
                if bit != "0":
                    result[words.inputs[bit],] += 1 << i
            return result
        source = words.driver.get(port[0])
        if source in polys:
            y = words.ops[source][3]
            n = min(len(port), len(y))
            if (port[:n] == y[:n] and all(bit == "0" for bit in port[n:])
                    and sum(polys[source].values()) < 1 << n):
                return polys[source]
        raise UnsupportedArithmetic("operand requires a bit-level proof")

    for name in words.order():
        kind, a, b, y = words.ops[name]
        if name in words.signed:
            def extend(port):
                return [port[min(i, len(port)-1)] for i in range(len(y))]
            left, right = operand(extend(a)), operand(extend(b))
        else:
            left, right = operand(a), operand(b)
        if kind == "$add":
            polys[name] = left + right
        else:
            if any(len(k) > 1 for k in (*left, *right)):
                raise UnsupportedArithmetic("higher-degree product")
            terms = Counter()
            for x, p in left.items():
                for z, q in right.items():
                    terms[tuple(sorted(x + z))] += p * q
            polys[name] = terms

    offset = 0
    while offset < len(words.roots):
        name = words.driver.get(words.roots[offset])
        if name is None:
            raise UnsupportedArithmetic("receiver lacks arithmetic word")
        width = 0
        for bit, y in zip(words.roots[offset:], words.ops[name][3]):
            if bit != y:
                break
            width += 1
        if not width:
            raise UnsupportedArithmetic("receiver is not a low prefix")
        yield offset, width, polys[name]
        offset += width


def terms(region):
    """Yield capture offset, width and integer monomial weights for each supported word."""
    yield from _spec(_Words(region))


def _substitute(graph, weighted, width):
    """Reverse the actual scheduled DAG using parity + 2*carry = sum(inputs)."""
    roots = list(graph["inputs"])
    groups = defaultdict(list)
    for node in graph["nodes"]:
        args = tuple(sorted(roots[x] for x in node["args"]))
        if node["op"] == "sbuf":
            roots.append(args[0])
        else:
            roots.append(node["id"])
            groups[args].append((node["id"], node["op"]))

    weights = Counter()
    for i, output in weighted:
        weights[roots[output]] += 1 << i
    poly = Counter()
    limit = len(graph["inputs"])
    # The first gate of a group follows all its operands, even after
    # rescheduling, so reverse insertion order visits every use first.
    for args in reversed(groups):
        total = carry = 0
        for wire, op in groups[args]:
            if op in ("sxor", "sxor3"):
                total += weights[wire]
            elif op in ("sand", "smaj"):
                carry += weights[wire]
            else:
                raise ValueError(f"unknown counter output {op}")
        for arg in args:
            weights[arg] += total
        residue = (carry - 2 * total) % (1 << width)
        if residue:
            if len(args) != 2 or args[-1] >= limit:
                raise UnsupportedArithmetic("unmatched internal carry")
            poly[args] += residue
    for i in graph["inputs"]:
        poly[i,] += weights[i]
    return poly


def certify(region, graph):
    """Prove all captured words by weighted identities, or request the RTL SAT miter."""
    from .prove import validate

    validate(graph, region)
    if "input_bits" in graph:
        return False
    try:
        expected = list(terms(region))
        if any(graph["output_invert"]) or any(any(g["invert"]) for g in graph["nodes"]):
            return False
        for start, width, spec in expected:
            actual = _substitute(graph, enumerate(graph["outputs"][start:start+width]), width)
            for term in set(spec) | set(actual):
                if (spec[term] - actual[term]) % (1 << width):
                    raise ValueError(f"arithmetic mismatch at output {start}, term {term}")
    except UnsupportedArithmetic:
        return False
    return True
