"""Generate one multiplier per physical instance, reused for the entire stream."""

from dataclasses import dataclass
from hashlib import sha256
import math
from random import Random

from replay import cases

SEED = 9421
WORD_SEED = 0xd1b54a32d192ed03
DIES = 32
HOLDOUT_SEED = 0x7f4a7c159e3779b9
FIXED_SEED = 0x243f6a8885a308d3
SHORT = 512
LONG = 10_000
FIELDS = ("common", "differential", "x", "y", "split")
STEPS = (1, 2, 3, 5, 7, 10)


@dataclass(frozen=True)
class Site:
    x: float
    y: float
    timing: bool = False

    def __post_init__(self):
        if not (0 <= self.x <= 1 and 0 <= self.y <= 1):
            raise ValueError("expected normalized coordinates")


def factors(sites, mode, percent, die=0):
    """Positive differential stress slows data and speeds timing distribution."""
    if not sites or not 0 <= die < 3*DIES or not abs(percent) < 100:
        raise ValueError("invalid stress specification")
    if mode not in (*FIELDS, "independent"):
        raise ValueError(f"unknown field {mode}")
    rng = Random(SEED + die)
    result = {}
    for name, site in sorted(sites.items()):
        if mode == "common":
            sign = 1
        elif mode == "differential":
            sign = -1 if site.timing else 1
        elif mode == "x":
            sign = 2 * site.x - 1
        elif mode == "y":
            sign = 2 * site.y - 1
        elif mode == "split":
            sign = 1 if site.y > .5 else -1
        else:
            sign = rng.gauss(0, 1)
        value = 1 + sign * percent / 100
        if not 0 < value < math.inf:
            raise ValueError(f"invalid delay factor at {name}")
        result[name] = value
    return result


def words(count):
    return cases._words("tiledcompact_wave", 64, count, WORD_SEED)


def holdout(seed=HOLDOUT_SEED):
    """An independent xorshift sequence without the shared directed prefix."""
    return cases._words("tiledcompact_wave", 64, SHORT, seed, benchmark=True)


def stimulus(count):
    packed = b"".join(w.to_bytes(8, "little") for w in words(count))
    return dict(count=count, seed=hex(WORD_SEED), sha256=sha256(packed).hexdigest())
