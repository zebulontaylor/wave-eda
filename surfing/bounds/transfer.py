"""Enclose all trigger orders and all linear segments of one gate's phase curve."""

from bisect import bisect_left, bisect_right
from decimal import Decimal
from itertools import permutations
from typing import NamedTuple


UNIT = 1_000_000  # integer time ticks per ps, also the unit for gain and skew slopes


def fixed(value):
    x = Decimal(str(value)) * UNIT
    if not x.is_finite() or int(x) != x:
        raise ValueError(f"expected at most six decimals, got {value}")
    return int(x)


def floor(x, scale):
    return x * scale // UNIT


def ceil(x, scale):
    return -floor(-x, scale)


class Box(NamedTuple):
    early: int
    late: int
    narrow: int
    wide: int
    fall_lo: int
    fall_hi: int

    def hull(self, other):
        return Box(min(self.early, other.early), max(self.late, other.late),
                   min(self.narrow, other.narrow), max(self.wide, other.wide),
                   min(self.fall_lo, other.fall_lo), max(self.fall_hi, other.fall_hi))


def branches(op, pattern):
    """Yield the output rail, triggering pin, earlier pins and remaining agreeing pins."""
    if op == "smaj":
        bit = int(sum(pattern) >= 2)
        agree = [p for p, v in enumerate(pattern) if v == bit]
        for i, j in permutations(agree, 2):
            yield bit, i, (j,), tuple(k for k in agree if k != i and k != j)
    else:
        bit = int(all(pattern)) if op == "sand" else sum(pattern) % 2
        for i in range(len(pattern)):
            yield bit, i, tuple(j for j in range(len(pattern)) if j != i), ()


def triple(delay, width):
    d, w = fixed(delay), fixed(width)
    return d, w, d + w


class Curve:
    def __init__(self, row):
        self.knots = list(map(fixed, row["phase_ps"]))
        self.values = list(map(triple, row["delay_ps"], row["width_ps"]))
        self.fallback = triple(row["unassisted_ps"], row["unassisted_width_ps"])
        self.clip = fixed(row.get("skew_limit_ps", 0))
        zeros = [0] * len(row["pattern"])
        self.slope = list(map(triple, row.get("delay_per_ps", zeros), row.get("width_per_ps", zeros)))
        self.overlap = fixed(row["min_overlap_ps"])
        self.recovery = fixed(row["recovery_ps"])
        self.width = tuple(map(fixed, row.get("width_range", ())))

    def values_at(self, lo, hi, domain):
        """Interpolate the three responses, keeping both sides of a table edge."""
        x = self.knots
        if (lo <= x[0] and domain[0] < x[0]) or (hi >= x[-1] and domain[1] > x[-1]):
            yield self.fallback, 1
        for k in range(bisect_left(x, lo), bisect_right(x, hi)):
            yield self.values[k], 1
        for phase in {lo, hi}:
            i = bisect_left(x, phase)
            if i == 0 or i == len(x) or x[i] == phase:
                continue
            a, b = x[i] - phase, phase - x[i-1]
            yield tuple(a*y + b*z for y, z in zip(self.values[i-1], self.values[i])), a+b

    def response(self, low, high, earlier, pins, tap, gain, hop=(0, 0)):
        """Return an outward-rounded box for the chosen triggering pin.

        At fixed trigger t, the extremes of a clipped head start come from
        the earliest and latest feasible pin arrivals. The resulting sums
        are affine in (t, phase) between the clip knees and phase knots.
        """
        fast, slow = tap
        # t is in the current tap frame. At fixed t the trigger in
        # the input frame is between max(low, t+h0) and min(high, t+h1).
        h0, h1 = hop
        start, end = low - h1, high - h0
        domain = start - slow, end - fast
        times = {start, end}
        for edge in set(tap):
            for x in self.knots:
                if start < x + edge < end:
                    times.add(x + edge)
        if self.clip:
            for j in earlier:
                p = pins[j]
                for t in (p.early + self.clip - h1, p.late - h0, p.late + self.clip - h0,
                          low - h0, high - h1):
                    if start < t < end:
                        times.add(t)
        lower = [None] * 3
        upper = [None] * 3
        for t in times:
            left, right = [0]*3, [0]*3
            if self.clip:
                for j in earlier:
                    p = pins[j]
                    lead_lo = min(self.clip, max(0, max(low, t+h0) - p.late))
                    lead_hi = min(self.clip, min(high, t+h1) - p.early)
                    for k, m in enumerate(self.slope[j]):
                        left[k] += m * (lead_lo if m >= 0 else lead_hi)
                        right[k] += m * (lead_hi if m >= 0 else lead_lo)
            for values, den in self.values_at(t - slow, t - fast, domain):
                for k, v in enumerate(values):
                    # Width is a duration. Rise and fall are in the current frame.
                    base = 0 if k == 1 else t
                    a, b = v * UNIT + left[k] * den, v * UNIT + right[k] * den
                    if a <= 0:
                        raise ValueError("cannot enclose a positive skew-adjusted response")
                    div = den * UNIT * UNIT
                    lo = base + a * gain[0] // div
                    hi = base - (-b * gain[1] // div)
                    if lower[k] is None or lo < lower[k]:
                        lower[k] = lo
                    if upper[k] is None or hi > upper[k]:
                        upper[k] = hi
        return Box(lower[0], upper[0], lower[1], upper[1], lower[2], upper[2])
