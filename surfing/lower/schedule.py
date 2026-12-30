"""Schedule dual-rail logic for minimum depth and shared two-load relays."""

from collections import Counter, defaultdict
from heapq import heapify, heappop, heappush
from itertools import chain, product

from . import Rail, pack


def _live(net):
    """Bypass logical buffers, retaining their swaps on each consumer."""
    alias = {}
    gates = {}

    def resolve(a):
        base = alias.get(a.wire)
        if base is None:
            return a
        return ~base if a.invert else base

    for i, (op, refs) in net.gates.items():
        if op == "sbuf":
            alias[i] = resolve(refs[0])
        else:
            gates[i] = op, [resolve(r) for r in refs]
    outputs = [resolve(r) for r in net.outputs]
    needed = {r.wire for r in outputs}
    for i in reversed(gates):
        if i in needed:
            needed.update(r.wire for r in gates[i][1])
    return {i: gates[i] for i in gates if i in needed}, outputs


class _Plan:
    """Measure distance backwards from the receiver bank at age zero."""

    def __init__(self, region, net):
        self.region = region
        self.gates, self.outputs = _live(net)
        self.rx = len(region.launch) + len(net.gates)
        self.sinks = defaultdict(list)
        self.parents = {}
        for i, (_, refs) in self.gates.items():
            self.parents[i] = tuple(sorted(a.wire for a in refs))
            for pin, ref in enumerate(refs):
                self.sinks[ref.wire].append((i, pin))
        for pin, ref in enumerate(self.outputs):
            self.sinks[ref.wire].append((self.rx, pin))
        self.inputs = range(len(region.launch))
        for i in self.inputs:
            if not self.sinks[i]:
                raise ValueError(f"{region.launch[i]} has no load after mapping")

        self.age = {self.rx: 0}
        # Count demand in units of the latest sink's initial weight.
        # On deep chains this keeps masks local to each tree.
        self.base = {}
        self.weights = {}
        for i in chain(reversed(self.gates), self.inputs):
            if len(self.sinks[i]) > 2:
                self.base[i] = min(self.age[j] for j, _ in self.sinks[i])
                self.weights[i] = self.demand(i)
            self.age[i] = self.min_age(i)
        self.span = max(2, max(self.age[i] for i in self.inputs))
        self.age.update(dict.fromkeys(self.inputs, self.span))

    def demand(self, i):
        return sum(1 << (self.age[j]-self.base[i]) for j, _ in self.sinks[i])

    def min_age(self, i):
        if i in self.weights:
            # Every sink reserves a leaf at its own level. A single
            # driver at age a has exactly 2**a units of leaf capacity.
            return self.base[i] + (self.weights[i]-1).bit_length()
        return 1 + max(self.age[j] for j, _ in self.sinks[i])

    def relays(self, i):
        """Exact number of intermediate relays for this fixed set of sink levels."""
        if i not in self.weights:
            return self.age[i] - 1 - min(self.age[j] for j, _ in self.sinks[i])
        return self.age[i]-self.base[i] + len(self.sinks[i])-2 - (self.weights[i]-1).bit_count()

    def cost(self):
        return sum(self.relays(i) for i in self.sinks)

    def exact(self):
        """Search every assignment when the product of slack ranges is small."""
        upper = dict.fromkeys(self.inputs, self.span)
        ranges = {}
        visits = len(self.sinks) + sum(map(len, self.sinks.values()))
        for i, parents in self.parents.items():
            upper[i] = min(upper[p] for p in parents)-1
            for p in parents:
                if p in self.weights:
                    # Other users consume at least their latest demand.
                    base = self.base[p]
                    spare = (1 << (upper[p]-base)) - self.weights[p]
                    limit = (1 << (self.age[i]-base)) + spare//parents.count(p)
                    upper[i] = min(upper[i], base+limit.bit_length()-1)
            if upper[i] > self.age[i]:
                ranges[i] = range(self.age[i], upper[i]+1)
                visits *= len(ranges[i])
                if visits > 65536:
                    return None
        best = self.cost()
        chosen = self.age.copy()
        if not ranges:
            return chosen, best
        for values in product(*ranges.values()):
            self.age.update(zip(ranges, values))
            for i in self.weights:
                self.weights[i] = self.demand(i)
            if all(self.min_age(i) <= self.age[i] for i in self.sinks):
                cost = self.cost()
                if cost < best:
                    best, chosen = cost, self.age.copy()
        return chosen, best

    def move(self, group, early=False):
        """Move parallel gates together when moving either alone would cost more."""
        age = self.age
        old = age[group[0]]
        if any(age[i] != old for i in group):
            return False
        parents = Counter(p for i in group for p in self.parents[i])
        high = min(age[p] for p in parents) - 1
        low = max(self.min_age(i) for i in group)
        # Reserve all loads outside this group, including repeated arguments.
        heavy = [(p, n, self.base[p]) for p, n in parents.items() if p in self.weights]
        for p, n, base in heavy:
            budget = (1 << (age[p]-base)) - self.weights[p] + (n << (old-base))
            high = min(high, base+(budget//n).bit_length()-1)
        if low == high:
            return False

        best = high
        if not early:
            # Only incoming trees can offset one extra relay for each
            # moved driver. Remove the moving users from each tree once.
            moving = set(group)
            alone = 0
            peer = []
            for p in parents:
                if p not in self.weights:
                    other = [age[j] for j, _ in self.sinks[p] if j not in moving]
                    if other:
                        peer.extend(other)
                    else:
                        alone += 1
            fixed = [(self.weights[p] - (n << (old-b)), n, b) for p, n, b in heavy]

            def score(new):
                return ((len(group)-alone)*new - sum(min(new, b) for b in peer)
                        - sum((w+(n << (new-b))-1).bit_count() for w, n, b in fixed))

            if high-low <= 12:
                choices = range(low, high+1)
            else:
                # Test the bends of all two-sink trees, plus the endpoints
                # and adjacent levels. Do not scan a whole long delay chain.
                choices = {low, high, old, max(low, old-1), min(high, old+1)}
                choices.update(b for b in peer if low <= b <= high)
                choices = sorted(choices)
            best = min(choices, key=lambda x: (score(x), x != old))

        if best == old:
            return False
        for i in group:
            age[i] = best
        for p, n, base in heavy:
            self.weights[p] += (n << (best-base)) - (n << (old-base))
        return True

    def groups(self):
        # Preserve sum/carry pairing even when a net also drives other cells.
        siblings = defaultdict(list)
        for i, args in self.parents.items():
            siblings[args].append(i)
        pairs = {tuple(v) for v in siblings.values() if len(v) > 1}
        for users in self.sinks.values():
            if len(users) > 1:
                children = tuple(sorted({j for j, _ in users if j != self.rx}))
                if len(children) > 1:
                    pairs.add(children)
        return sorted(pairs)

    def spread(self):
        """Allocate the shortest fanout branches to the most critical sinks."""
        # Keep a temporary split tree only for this source. Pairing the
        # two least urgent users first gives a feasible branch length for
        # every sink without expanding long unary runs.
        ages = self.age
        limit = dict.fromkeys(self.inputs, self.span)
        for i in chain(self.inputs, self.gates):
            branches = {}
            loads = [(ages[j], j) for j, _ in self.sinks[i]]
            heapify(loads)
            while len(loads) > 2:
                _, a = heappop(loads)
                due, b = heappop(loads)
                parent = self.rx+1+len(branches)
                branches[parent] = a, b
                heappush(loads, (due+1, parent))
            stack = [(j, limit[i]-1) for _, j in loads]
            while stack:
                j, age = stack.pop()
                if j > self.rx:
                    stack.extend((k, age-1) for k in branches[j])
                elif j != self.rx:
                    limit[j] = min(age, limit.get(j, age))
        ages.update(limit)
        for i in self.weights:
            self.weights[i] = self.demand(i)

    def optimize(self):
        exact = self.exact()
        if exact is not None:
            return exact
        late = self.age.copy(), self.weights.copy()
        groups = self.groups()
        best = self.cost()
        chosen = self.age.copy()
        for seed in ("late", "early", "spread"):
            if seed != "late":
                self.age, self.weights = late[0].copy(), late[1].copy()
            if seed == "early":
                for i in self.gates:
                    self.move((i,), early=True)
            if seed == "spread":
                self.spread()
            for sweep in range(8):
                changed = False
                for group in groups:
                    changed |= self.move(group)
                for i in (reversed(self.gates) if sweep % 2 == 0 else self.gates):
                    changed |= self.move((i,))
                if not changed:
                    break
            cost = self.cost()
            if cost < best:
                best = cost
                chosen = self.age.copy()
        return chosen, best

    def emit(self, age, count):
        """Pair loads at each layer, adding exactly ceil(loads/2) relays."""
        nodes = {i: dict(id=i, op=op, args=[r.wire for r in refs],
                         invert=[r.invert for r in refs], level=self.span-age[i])
                 for i, (op, refs) in self.gates.items()}
        out = [r.wire for r in self.outputs]
        next_id = self.rx + 1
        for wire, users in self.sinks.items():
            waiting = defaultdict(list)
            # Keep same-layer compressor outputs together even when an
            # unrelated pin would otherwise break the pair.
            pending = {}
            for j, pin in users:
                key = age[j], self.parents.get(j)
                load = out if j == self.rx else nodes[j]["args"], pin
                if key in pending:
                    waiting[age[j]].extend((pending.pop(key), load))
                else:
                    pending[key] = load
            for (k, _), load in pending.items():
                waiting[k].append(load)
            for k in range(min(waiting), age[wire]-1):
                loads = waiting.pop(k)
                for start in range(0, len(loads), 2):
                    args = [wire]
                    nodes[next_id] = dict(id=next_id, op="sbuf", args=args,
                                          invert=[False], level=self.span-k-1)
                    for pins, pin in loads[start:start+2]:
                        pins[pin] = next_id
                    waiting[k+1].append((args, 0))
                    next_id += 1
            if len(waiting[age[wire]-1]) > 2:
                raise ValueError("relay tree exceeds driver capacity")
        if len(nodes) != len(self.gates)+count:
            raise ValueError("relay count disagrees with scheduled tree cost")
        region = self.region
        result = [Rail(w, a.invert) for w, a in zip(out, self.outputs, strict=True)]
        return pack(region.manifest["top"], region.launch, region.capture,
                    list(nodes.values()), self.span-1, result)


def scheduler(region, netlist):
    """Return a minimum-depth, level-balanced graph for a typed Boolean network."""
    plan = _Plan(region, netlist)
    return plan.emit(*plan.optimize())
