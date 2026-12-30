"""Cover a continuum of affine timing constraints on the source period grid."""

from bisect import bisect_left, bisect_right
from fractions import Fraction
from itertools import pairwise


def check_floor(row, periods, delta, uncertainty):
    """Prove setup implies every lower-bound check throughout each segment."""
    if row["slew_or_cap_violations"]:
        raise ValueError("electrical violation at a measured endpoint")
    for t in periods:
        short = t - delta(t)
        half = t // 2 - delta(t // 2)
        # Express each slack in equivalent full-period fs. Differences
        # stay positive under any shared affine combination of two rows.
        setup = 500 * (2 * short - row["setup_ps"])
        others = (1000 * (short - row["internal_ps"]),
                  1000 * (2 * half - row["pulse_min_period_ps"]),
                  1000 * (short - uncertainty) - row["directional_threshold_fs"],
                  2 * (1000 * (half - delta(t)) - row["launch_setup_fs"]),
                  2 * (1000 * half - row["launch_hold_fs"]))
        if min(others) <= setup:
            raise ValueError("setup alone cannot bound this layout")


def windows(a, b, periods, setup, hold):
    """Return every distinct interval of legal codes along the segment."""
    s, h = a["setup_ps"], a["max_period_ps"]
    ds, dh = b["setup_ps"] - s, b["max_period_ps"] - h
    cuts = {Fraction(0), Fraction(1)}
    for origin, change, limits in ((s, ds, setup), (h, dh, hold)):
        if change:
            cuts.update(Fraction(limit - origin, change) for limit in limits
                        if min(origin, origin + change) < limit < max(origin, origin + change))
    # Every open piece has a constant code set. Equality passes both
    # constraints, so its endpoints also accept the chosen code.
    for left, right in pairwise(sorted(cuts)):
        f = (left + right) / 2
        lo = bisect_left(setup, s + f * ds)
        hi = bisect_right(hold, h + f * dh) - 1
        if lo > hi:
            raise ValueError("a modeled state has no passing period on the grid")
        yield periods[lo], periods[hi]


def minimum(windows, fixed=(), *, gap=None):
    """Choose the fewest periods hitting every closed interval."""
    if gap is not None and (fixed or gap <= 0):
        raise ValueError("a spacing limit requires a positive gap and a fresh set")
    added = []
    for lo, hi in sorted(windows, key=lambda pair: pair[1]):
        if any(lo <= p <= hi for p in fixed) or (added and added[-1] >= lo):
            continue
        if gap is None or not added:
            added.append(hi)
        else:
            # Move as far right as the spacing and earliest deadline allow.
            # A smaller choice cannot reach a later deadline in fewer steps.
            while added[-1] < lo:
                added.append(min(hi, added[-1] + gap))
    return added


def cover(tile, sweeps, selected, delta):
    step = tile["step_ps"]
    periods = range(step, 25601, step)
    setup = [2 * (p - delta(p)) for p in periods]
    hold = [p + delta(p) for p in periods]
    rows = tile["corners"]
    required = set()
    for names in sweeps:
        for name in names:
            check_floor(rows[name], periods, delta, tile["uncertainty_ps"])
            codes = rows[name]["grid_ps"]
            required.add((codes[0], codes[-1]))
        for a, b in pairwise(names):
            required.update(windows(rows[a], rows[b], periods, setup, hold))
    uniform = max(d for d in periods if all((lo + d - 1) // d <= hi // d for lo, hi in required))
    count = len(minimum(required))
    for gap in periods:
        choices = minimum(required, gap=gap)
        if len(choices) == count:
            break
    return dict(extra_periods_ps=minimum(required, selected), minimum_periods_ps=choices,
                minimum_max_gap_ps=gap,
                coarsest_uniform_step_ps=uniform,
                narrowest_grid_ps=min(required, key=lambda pair: (pair[1] - pair[0], pair)))
