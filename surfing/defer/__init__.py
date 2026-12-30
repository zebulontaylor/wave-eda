"""Delay groups of transmitters in place of private input relay chains."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

from surfing.lower.launch import SITES
from surfing.lower.pipeline import digest
from surfing.lower.prove import validate


@dataclass(frozen=True)
class Timing:
    period_ps: int
    width_ps: int
    pitch_ps: int
    stable_ps: int | list[int]
    guard_ps: int

    def deadlines(self, width):
        """Earliest input replacement relative to the original TX opening."""
        values = [self.period_ps, self.width_ps, self.pitch_ps, self.guard_ps]
        if any(type(x) is not int or x <= 0 for x in values):
            raise ValueError("period, width, pitch and guard must be positive integer ps")
        if min(self.width_ps, self.period_ps-self.width_ps) <= self.pitch_ps:
            raise ValueError("inertial stage delay must be shorter than the pulse and spacer")
        holds = self.stable_ps
        if type(holds) is int:
            holds = [holds]*width
        if not isinstance(holds, list) or len(holds) != width:
            raise ValueError("supply one stability limit or one per logical launch bit")
        if any(type(t) is not int or min(t, self.period_ps) < self.width_ps+self.guard_ps
               for t in holds):
            raise ValueError("unshifted TX lacks its pulse and post-pulse guard")
        return [min(t, self.period_ps) for t in holds]


def _prefixes(g):
    users = defaultdict(list)
    for node in g["nodes"]:
        for wire in node["args"]:
            users[wire].append(node)
    for wire in g["outputs"]:
        users[wire].append(None)
    paths = []
    for wire in g["inputs"]:
        path = []
        while len(users[wire]) == 1:
            node, = users[wire]
            if not node or node["op"] != "sbuf":
                break
            path.append(node)
            wire = node["id"]
        paths.append(path)
    return paths


def _limits(g, timing, paths):
    deadlines = timing.deadlines(len(g["launch"]))
    caps = [(t-timing.width_ps-timing.guard_ps)//timing.pitch_ps for t in deadlines]
    # All copies of a logical input use one tap, including paired TX2 outputs.
    bits = g.get("input_bits", g["inputs"])
    for bit, path in zip(bits, paths, strict=True):
        caps[bit] = min(caps[bit], len(path))
    return caps, Counter(bits)


def driver_sites(level, tx):
    """Reserve a separate chain and a double-load launch tree per 32 transmitters."""
    chains = (tx+31)//32
    taps = level+1
    cost = chains*(9*taps + 4*(2*(taps+2)+4))
    small, extra = divmod(tx, chains)
    for count, copies in ((small, chains-extra), (small+1, extra)):
        loads = 2*count
        cost += copies*5*((loads+31)//32 + (loads+7)//8)
    return cost


def _choose(caps, copies, banks):
    """Optimize breakpoints for groups assigned the latest permitted selected tap."""
    sizes = defaultdict(Counter)
    for bit, cap in enumerate(caps):
        if cap:
            sizes[cap].update(pairs=copies[bit], tx=(copies[bit]+1)//2)
    choices = sorted(sizes)
    n = len(choices)
    # Each nonzero tap serves a contiguous suffix segment of the remaining
    # limits. The unshifted prefix can be arbitrarily long, including all bits.
    prev = {n: (0, ())}
    best = (0, ())
    rank = lambda pair: (-pair[0], len(pair[1]), pair[1])
    for _ in range(min(n, banks)):
        current = {}
        for i, level in enumerate(choices):
            tx = pairs = 0
            for j in range(i, n):
                group = sizes[choices[j]]
                tx += group["tx"]
                pairs += group["pairs"]
                if j+1 not in prev:
                    continue
                gain, suffix = prev[j+1]
                net = SITES["sbuf"]*pairs*level - driver_sites(level, tx)
                candidate = (net+gain, (level, *suffix))
                current[i] = min(current.get(i, candidate), candidate, key=rank)
        best = min(best, *current.values(), key=rank)
        prev = current
    return [max((x for x in best[1] if x <= cap), default=0) for cap in caps]


def schedule(g, timing, banks=3):
    """Return a deterministic sidecar plan. The original graph stays unchanged."""
    validate(g)
    if type(banks) is not int or banks < 0:
        raise ValueError("banks must be a nonnegative integer")
    caps, copies = _limits(g, timing, _prefixes(g))
    levels = _choose(caps, copies, banks)
    tx = Counter()
    for bit, level in enumerate(levels):
        tx[level] += (copies[bit]+1)//2
    removed = sum(copies[i]*d for i, d in enumerate(levels))
    extra = sum(driver_sites(d, count) for d, count in tx.items() if d)
    deadlines = timing.deadlines(len(levels))
    margin = min(t-d*timing.pitch_ps-timing.width_ps for t, d in zip(deadlines, levels))
    return dict(source_sha256=digest(g), timing=asdict(timing), banks=banks,
                levels=levels, tx_per_level={str(d): tx[d] for d in sorted(tx)},
                removed=removed, remaining=len(g["nodes"])-removed,
                extra_driver_sites=extra, net_sites=removed*SITES["sbuf"]-extra,
                min_hold_ps=margin)


def materialize(g, plan):
    """Return the shifted transmitters and retained nodes with their original IDs."""
    timing = Timing(**plan["timing"])
    if digest(plan) != digest(schedule(g, timing, plan["banks"])):
        raise ValueError("graph or plan changed, regenerate the launch schedule")
    bits = g.get("input_bits", g["inputs"])
    tx = []
    deleted = set()
    for i, path in enumerate(_prefixes(g)):
        level = plan["levels"][bits[i]]
        drive, invert = i, False
        for node in path[:level]:
            deleted.add(node["id"])
            invert ^= node["invert"][0]
            drive = node["id"]
        tx.append(dict(id=drive, bit=bits[i], invert=invert, level=level))
    if len(deleted) != plan["removed"]:
        raise ValueError("relay count disagrees with plan")
    remaining = [n for n in g["nodes"] if n["id"] not in deleted]
    levels = {x["id"]: x["level"] for x in tx}
    loads = Counter(g["outputs"])
    for node in remaining:
        if any(levels.get(w) != node["level"]-1 for w in node["args"]):
            raise ValueError("shifted source broke unit-distance connection")
        levels[node["id"]] = node["level"]
        loads.update(node["args"])
    if levels.keys() != loads.keys() or any(n not in (1, 2) for n in loads.values()):
        raise ValueError("missing load or bad fanout in shifted graph")
    return tx, remaining
