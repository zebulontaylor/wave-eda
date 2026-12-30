"""Test conditional measurements using the same routed four taps."""

from calibration.pvt import solve
from calibration.pvt.probes import common, groups


def gaps(samples, fast, slow):
    """Positive gaps allow a common old/new sample on both probe polarities."""
    def joint(name):
        edges = solve.bounds(samples[name], 20, 0, 4)
        return [(min(a[0], b[0]), max(a[1], b[1])) for a, b in zip(edges[:4], edges[4:])]

    return [old - new for (_, new), (old, _) in zip(joint(fast), joint(slow))]


def split(samples, names, grids, ppm):
    """Maximize the least residual ps on a second rising transition.

    The controller first measures both directions at 10 ns, then lengthens
    only the reference for the extra rise. So the original reference
    remains the tightest for clock width, external drive and tap readout.
    """
    sensor = {n: (solve.bounds(samples[n], 20, ppm, 4)[:4],
                  samples[n]["pulse"]["min_period_ps"]) for n in names}
    best = None
    for ref in range(solve.REFERENCE, 25601, 100):
        clock = solve.clock(ref, solve.JITTER, solve.DRIFT)
        # count compares matched directions. Duplicate the rise so that
        # only its own last-old and first-new apertures enter this check.
        hits = {n: solve.count(edge * 2, pulse, clock) for n, (edge, pulse) in sensor.items()}
        if any(not h or h[0][-1] > 10 for h in hits.values()):
            continue
        parts = groups(names, {n: h[0] for n, h in hits.items()})
        margin = min(h[1] for h in hits.values())
        if best and best["guard_ps"] >= margin:
            continue
        if all(common(grids, part) for part in parts.values()):
            entries = [dict(rise=list(sig), corners=list(part), grid_ps=sorted(common(grids, part)))
                       for sig, part in sorted(parts.items())]
            best = dict(reference_ps=ref, guard_ps=margin, entries=entries)
    return best
