#!/usr/bin/env python3
"""Select four-tap controller presets, refusing to publish a partial table."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration.pvt.probes import groups, minimum_periods, minimum_probes
from calibration.pvt.solve import DRIFT, JITTER, PPM, REFERENCE, choose, clock, count, inputs, run
from monitor.check import characterize
from timing.window import ceil_div

REF_CLOCK = clock(REFERENCE, JITTER, DRIFT)


def possible(limits, pulse, counts):
    """Reject a target if an edge must change earlier or later than that count."""
    short, long, width = REF_CLOCK
    if pulse > width or min(limit for limit, _ in limits) < 0:
        return True
    return all((k - 1) * short < required and k * long > limit
               for k, (limit, required) in zip(counts * 2, limits, strict=True))


def wrong_request(grids, samples, entries):
    """Nearest uniform sensor transit change giving a clean but illegal request."""
    short, long, _ = REF_CLOCK
    choices = []
    for name in grids:
        pins = {p["name"]: p for p in samples[name]["endpoints"]}
        for entry in entries:
            if entry["period_ps"] in grids[name]:
                continue
            # For an exact target count, the preceding sample must stay old
            # and the next one must see the transition on both probe edges.
            low, high = 1, None
            for i, k in enumerate(entry["counts"]):
                for edge in ("rise", "fall"):
                    pin = pins[f"sample{i}/D:{edge}"]
                    early = (k - 1) * long + pin["hold_ps"] + 20
                    late = k * short - pin["setup_ps"] - 20
                    low = max(low, ceil_div(early * PPM, pin["early_ps"]))
                    upper = late * PPM // pin["late_ps"]
                    high = upper if high is None else min(high, upper)
            if low <= high:
                shift = min(max(low, PPM), high) - PPM
                choices.append(dict(corner=name, shift_ppm=shift, range_ppm=[low - PPM, high - PPM],
                                    clk_code=entry["clk_code"], period_ps=entry["period_ps"],
                                    counts=entry["counts"]))
    return min(choices, key=lambda c: abs(c["shift_ppm"]), default=None)


def lookup(grids, supported, signatures, scores=None):
    """A signature must cover every matching case and exclude all negative controls."""
    active = {name: grids[name] for name in supported}
    rejected = sorted(grids.keys() - active.keys())
    conflicts, entries = [], []
    for code, (counts, names) in enumerate(sorted(groups(active, signatures).items()), 1):
        entry = dict(counts=list(counts), clk_code=code, **choose(grids, names, scores))
        overlap = [n for n in rejected if signatures[n] == counts]
        if not entry["grid_ps"] or overlap:
            conflicts.append(dict(entry, aliases_rejected=overlap))
        entries.append(entry)
    if len(entries) > 15:
        raise ValueError("more than 15 observations require a wider request bus")
    # A negative control can only select fault (code zero). A reduced set
    # of taps must still distinguish it from every supported observation.
    allowed = active | {n: {0} for n in rejected}
    probes = {i: (0, {n: signatures[n][i] for n in grids}) for i in range(4)}
    return dict(feasible=not conflicts, entries=[] if conflicts else entries, conflicts=conflicts,
                rejected=rejected, ideal_cover_ps=minimum_periods(active),
                sufficient_taps=minimum_probes(allowed, probes))


def build(datapath, taps, mismatch=0):
    return assemble(*inputs(datapath, taps, 4, mismatch))


def assemble(report, grids, supported, sensor, samples, scores=None):
    """Apply four-tap guards to a nominal or variation-qualified data grid."""
    signatures, corners, unstable = {}, {}, []
    for name, (limits, pulse) in sensor.items():
        row = samples[name]
        checked = characterize(row["endpoints"], row["pulse"], row["io"])
        if any(value != row[k] for k, value in checked.items()):
            raise ValueError(f"{name}: inconsistent sensor timing")
        signatures[name] = tuple(row["capture_cycles"])
        observed = count(limits, pulse, REF_CLOCK)
        if observed is None or observed[0] != signatures[name]:
            unstable.append(name)
        corners[name] = dict(counts=row["capture_cycles"], guarded_margin_ps=row["guarded_margin_ps"],
                             mismatch_limit_ppm=row["max_shift_ppm"])
    report.update(lookup(grids, supported, signatures, scores))
    report.update(corners=corners, unstable=unstable,
                  mismatch_limit_ppm=min(row["mismatch_limit_ppm"] for row in corners.values()),
                  supported_limit_ppm=min(corners[n]["mismatch_limit_ppm"] for n in supported))
    # A negative control can move between rejected histories. Require that
    # no resolution of its uncertain taps can match an approved history.
    report["possible_false_accepts"] = [
        dict(corner=n, clk_code=e["clk_code"]) for n in report["rejected"]
        for e in report["entries"] if possible(*sensor[n], e["counts"])]
    if set(unstable).intersection(supported) or report["possible_false_accepts"]:
        report.update(feasible=False, entries=[])
    if report["feasible"]:
        report["wrong_request"] = wrong_request({n: grids[n] for n in supported},
                                                samples, report["entries"])
    return report


if __name__ == "__main__":
    raise SystemExit(run(build, __doc__, require=True))
