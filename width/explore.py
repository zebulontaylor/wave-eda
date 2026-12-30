"""Search for wide isolated waves and early or late receiver transitions."""

from itertools import islice
from random import Random

from .measure import measure

BATCH = 4096


def all_words(bits):
    """A cyclic order-two de Bruijn sequence, with the first word repeated."""
    for i in range(1 << bits):
        yield i
        for j in range(i + 1, 1 << bits):
            yield i
            yield j
    yield 0


def pair(row):
    return int(row["from_hex"], 16), int(row["to_hex"], 16)


def ranked(rows, top):
    """Deduplicate input pairs, keeping the earliest diagnostic for each tie."""
    unique = {}
    for row in rows:
        if row["transitions"]:
            unique.setdefault(pair(row), row)
    cases = list(unique.values())
    widest = sorted(cases, key=lambda x: -x["width_fs"])[:top]
    first = min(cases, key=lambda x: x["first_fs"], default=None)
    last = max(cases, key=lambda x: x["last_fs"], default=None)
    return widest, first, last


def neighbors(rng, bits, seeds):
    """Mutate either side of a launch, with random restarts for new cones."""
    mask = (1 << bits) - 1
    yield rng.getrandbits(bits)
    for i in range(BATCH // 2):
        if not seeds or i % 5 == 0:
            a, b = rng.getrandbits(bits), rng.getrandbits(bits)
        else:
            a, b = rng.choice(seeds)
            if i % 5 == 1:
                # Cross a transition that was early with one that finished late.
                other_a, other_b = rng.choice(seeds)
                keep = rng.getrandbits(bits)
                a = (a & keep) | (other_a & ~keep)
                b = (b & keep) | (other_b & ~keep)
            changes = rng.randint(1, min(4, bits))
            for bit in rng.sample(range(bits), changes):
                side = rng.randrange(3)
                if side != 1:
                    a ^= 1 << bit
                if side != 0:
                    b ^= 1 << bit
        yield a & mask
        yield b & mask


def search(circuit, ports, words, result, explore, top):
    """Test at most explore × BATCH additional ordered input transitions.

    The incumbent pairs are always retained. The exhaustive case tests each
    ordered pair independently of the initial stream, including quiet launches.
    """
    bits = len(ports)
    if not 1 <= bits <= 64 or min(explore, top) < 1:
        raise ValueError("expected 1–64 input bits and positive batch and witness counts")
    space = 1 << (2 * bits)
    exhaustive = space <= BATCH * explore
    rng = Random(1)
    if exhaustive:
        stream = all_words(bits)
        previous = next(stream)
    pool = [dict(row, batch=0) for row in result["witnesses"]]
    pool.extend(dict(row, batch=0) for row in (result["earliest"], result["latest"]) if row)
    count = 0
    widest, first, last = ranked(pool, top)
    for i in range(1, explore + 1):
        if exhaustive:
            trials = [previous, *islice(stream, BATCH)]
            previous = trials[-1]
        else:
            seeds = [pair(r) for r in widest]
            if first:
                seeds.extend([pair(first), pair(last)])
            trials = list(neighbors(rng, bits, seeds))
        # Include transitions between neighboring proposals. These are valid
        # ordered pairs too and occasionally improve the maximum.
        screen = measure(circuit, ports, trials)
        count += len(trials) - 1
        pool.extend(dict(row, batch=i) for row in screen["launches"] if row["transitions"])
        widest, first, last = ranked(pool, top)
        pool = widest + ([first, last] if first else [])
        if exhaustive and count == space:
            break
    width = widest[0]["width_fs"] if widest else 0
    pooled = last["last_fs"] - first["first_fs"] if first else 0
    if width < result["observed_width_fs"] or pooled < result["pooled_width_fs"]:
        raise ValueError("search lost a measured extreme")
    return dict(exhaustive=exhaustive, input_bits=bits, ordered_pairs=space,
                additional_transitions=count, initial_words=len(words), seed=None if exhaustive else 1,
                observed_width_fs=width, pooled_width_fs=pooled, earliest=first, latest=last,
                witnesses=widest)
