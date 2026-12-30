#!/usr/bin/env python3
"""Check the three-code controller and synthesize a counter-based alternative."""

import argparse
from itertools import product
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration import autotune, divider
from calibration.pvt.probes import common, groups, minimum_periods, minimum_probes, witness
from timing.window import ceil_div, integer

sys.path.insert(0, str(autotune.PHYSICAL / "pvt"))
from datapath.grid import grid, STEP, JITTER, DRIFT

REFERENCE = 10000
REFERENCE_GRID = range(100, 25601, 100)
PPM = 1_000_000


def bounds(row, uncertainty, mismatch, size=2):
    """Bound the last edge guaranteed old and the first guaranteed new in ps."""
    names = [f"sample{i}/D:{edge}" for edge in ("rise", "fall") for i in range(size)]
    pins = {pin["name"]: pin for pin in row["endpoints"]}
    if len(row["endpoints"]) != len(names) or pins.keys() != set(names):
        raise ValueError("need rising and falling timing for every tap")
    result = []
    for name in names:
        pin = pins[name]
        for key in ("early_ps", "late_ps", "setup_ps", "hold_ps"):
            integer(pin[key], key)
        early, late = pin["early_ps"], pin["late_ps"]
        hold, setup = pin["hold_ps"], pin["setup_ps"]
        if not 0 < early <= late or row["tap_bounds_ps"][name] != [early - hold, late + setup]:
            raise ValueError(f"{name}: invalid tap timing")
        limit = early * (PPM - mismatch) // PPM - hold - uncertainty
        required = ceil_div(late * (PPM + mismatch), PPM) + setup + uncertainty
        result.append((limit, required))
    return result


def clock(period, jitter, drift):
    delta = divider.error(period, jitter, drift)
    width = period - 2 * divider.error(period // 2, jitter, drift)
    return period - delta, period + delta, width


def controller(taps, pulse, reference):
    """Enumerate conservative resolutions of first and fifth capture apertures."""
    short, long, width = reference

    def states(limit, required, k):
        if short * k >= required and long * k <= limit:
            raise ValueError("inconsistent old and new sample bounds")
        if short * k >= required:
            return (1,)
        if long * k <= limit:
            return (0,)
        return (0, 1)

    first = [states(*tap, 1) for tap in taps]
    last = [states(*tap, 5) for tap in taps]
    readings = sorted({(a + 2 * b, 3 - c - 2 * d) for a, b, c, d in product(*first)})
    pulse_ok = width >= pulse
    can_settle = all(1 in possible for possible in last)
    codes = {autotune.PRESET[r] for r, f in readings if r in autotune.PRESET and r + f == 3}
    if not can_settle:
        codes.clear()
    clean = all(len(states(*tap, k)) == 1 for k in range(2, 5) for tap in taps)
    if not pulse_ok or min(t[0] for t in taps) < 0:
        # With bad clock pulses or launch-edge hold, trust no sample.
        codes = set(autotune.PRESET.values())
        decision = "unresolved"
    elif not codes:
        decision = "fault"
    elif len(readings) != 1 or any(0 in possible for possible in last):
        decision = "unresolved"
    else:
        decision = "request"
    rise, fall = (values[0] if len(set(values)) == 1 else None for values in zip(*readings))
    return dict(rise=rise, fall=fall, decision=decision, possible_codes=sorted(codes),
                clk_code=next(iter(codes)) if decision == "request" else None,
                first_pairs=[list(pair) for pair in readings], pulse_ok=pulse_ok, interior_clear=clean,
                settled_margin_ps=min(5 * short - req for _, req in taps))


def count(taps, pulse, reference):
    """Both probe directions must agree at every edge, including the last old one."""
    short, long, width = reference
    margin = width - pulse
    if margin < 0 or short <= 0:
        return None
    reading = []
    size = len(taps) // 2
    for rise, fall in zip(taps[:size], taps[size:]):
        limit = min(rise[0], fall[0])
        required = max(rise[1], fall[1])
        k = max(1, ceil_div(required, short))
        margin = min(margin, limit - (k - 1) * long, k * short - required)
        if margin < 0:
            return None
        reading.append(k)
    return (tuple(reading), margin) if reading == sorted(reading) else None


def choose(grids, names, scores=None):
    """Maximize the group's worst score, using timing reserve by default."""
    legal = sorted(common(grids, names))
    worst = {p: min(grids[n][p] for n in names) for p in legal}
    rank = worst if scores is None else {p: min(scores[n][p] for n in names) for p in legal}
    period = max(legal, key=rank.get, default=None)
    return dict(corners=list(names), grid_ps=legal, period_ps=period, margin_fs=worst.get(period),
                conflict=[] if legal else witness(grids, names))


def counters(grids, sensor, jitter, drift, references=REFERENCE_GRID, max_index=None):
    """Probe the same two taps using one or more programmable reference periods."""
    candidates = {}
    for period in references:
        reference = clock(period, jitter, drift)
        samples = {n: count(*sensor[n], reference) for n in grids}
        if all(samples.values()) and (not max_index or all(r[0][-1] <= max_index for r in samples.values())):
            candidates[period] = (min(margin for _, margin in samples.values()),
                                  {n: row[0] for n, row in samples.items()})
    selected = minimum_probes(grids, candidates)
    result = dict(feasible=selected is not None, candidates=len(candidates), entries=[])
    if selected is None:
        # If even the complete signature aliases, no subset can work.
        signatures = {n: tuple(r[n] for _, r in candidates.values()) for n in grids}
        result["conflicts"] = [witness(grids, names) for names in groups(grids, signatures).values()
                               if not common(grids, names)]
        return result
    signatures = {n: tuple(candidates[p][1][n] for p in selected) for n in grids}
    for sig, names in sorted(groups(grids, signatures).items()):
        result["entries"].append(dict(counts=[list(pair) for pair in sig], **choose(grids, names)))
    result["reference_ps"] = selected
    result["margin_ps"] = [candidates[p][0] for p in selected]
    result["hold_cycles"] = [3 + max(r[-1] for r in candidates[p][1].values()) for p in selected]
    return result


def inputs(datapath, taps, size, mismatch):
    """Bind the monitor and two-cycle grids to one set of Liberty files."""
    tile, monitor = autotune.read(datapath), autotune.read(taps)
    if (tile["step_ps"], tile["jitter_ps"], tile["drift_ppm"], tile["cycles"], tile["phase_ps"],
            tile["uncertainty_ps"], tile["guard_ps"]) != (STEP, JITTER, DRIFT, 2, 0, 20, 20):
        raise ValueError("unexpected data clock or constraint model")
    if (monitor["reference_ps"], monitor["period_error_ps"], monitor["half_error_ps"],
            monitor["hold_cycles"], monitor["uncertainty_ps"]) != (REFERENCE, 15, 10, {2: 8, 4: 13}[size], 20):
        raise ValueError("unexpected sensor protocol")
    manifest = autotune.PHYSICAL / "pvt/lib/manifest.json"
    libs = autotune.read(manifest)["corners"]
    if (tile["corners"].keys() != libs.keys() or monitor["corners"].keys() != libs.keys()
            or monitor["lib_manifest_sha256"] != autotune.digest(manifest)):
        raise ValueError("need all characterized libraries on both routes")
    integer(mismatch, "mismatch_ppm", 0)
    if mismatch >= PPM:
        raise ValueError("sensor mismatch must be below 1000000 ppm")
    grids, sensor, supported = {}, {}, []
    for name in sorted(tile["corners"]):
        row, sample = tile["corners"][name], monitor["corners"][name]
        if not row["lib_sha256"] == sample["lib_sha256"] == libs[name]["sha256"]:
            raise ValueError(f"{name}: incompatible Liberty hashes")
        if (row["in_range"] is not libs[name]["in_range"]
                or sample.get("in_range", row["in_range"]) is not row["in_range"]):
            raise ValueError(f"{name}: inconsistent operating range")
        if row["in_range"]:
            supported.append(name)
        floor = row["directional_threshold_fs"] // 1000 + 1 + tile["uncertainty_ps"]
        if (row["directional_min_period_ps"] != floor
                or any(value != row[k] for k, value in grid(row).items())):
            raise ValueError(f"{name}: period grid disagrees with timing")
        grids[name] = dict(zip(row["grid_ps"], row["margins_fs"], strict=True))
        pulse = sample["pulse"]
        if pulse["checks"] != 2 * (size + 1) or pulse["min_period_ps"] <= 0:
            raise ValueError(f"{name}: incomplete sensor pulse checks")
        sensor[name] = bounds(sample, tile["uncertainty_ps"], mismatch, size), pulse["min_period_ps"]
    if not supported:
        raise ValueError("no in-range scenarios")
    header = dict(design=tile["design"], reference_ps=REFERENCE, hold_cycles=monitor["hold_cycles"],
                  mismatch_ppm=mismatch, step_ps=STEP, jitter_ps=JITTER, drift_ppm=DRIFT,
                  sha256=dict(datapath=autotune.digest(datapath), taps=autotune.digest(taps)))
    return header, grids, supported, sensor, monitor["corners"]


def study(grids, sensor):
    corners = {n: controller(*sensor[n], clock(REFERENCE, JITTER, DRIFT)) for n in grids}
    failed = [n for n, c in corners.items() if c["decision"] != "request" or not c["interior_clear"]]
    observations = {}
    for rise, code in autotune.PRESET.items():
        names = [n for n in grids if code in corners[n]["possible_codes"]]
        if names:
            observations[str(code)] = dict(rise=rise, fall=3 - rise, **choose(grids, names))
    feasible = not failed and all(row["grid_ps"] for row in observations.values())
    entries = [dict(clk_code=int(code), period_ps=row["period_ps"]) for code, row in observations.items()]
    return dict(feasible=feasible, entries=entries if feasible else [], corners=corners,
                unclassified=failed, observations=observations, ideal_cover_ps=minimum_periods(grids),
                alternatives=counters(grids, sensor, JITTER, DRIFT))


def solve(datapath, taps, mismatch=0):
    result, grids, supported, sensor, samples = inputs(datapath, taps, 2, mismatch)
    subset = {n: grids[n] for n in supported}
    result.update(study(subset, sensor))
    result["all_cases"] = study(grids, sensor)
    if mismatch == 0:
        for n, row in result["all_cases"]["corners"].items():
            keys = ("rise", "fall", "decision", "clk_code", "settled_margin_ps")
            if any(row[key] != samples[n][key] for key in keys):
                raise ValueError(f"{n}: controller reading differs from routed report")
        # Compare slower sensor clocks with the same five capture slots as
        # the original controller. Each stress point reoptimizes the clocks.
        result["constrained_reference"] = []
        for ppm in (0, 10000, 20000, 30000, 50000):
            stressed = {n: (bounds(samples[n], 20, ppm), sensor[n][1]) for n in subset}
            alternative = counters(subset, stressed, JITTER, DRIFT, range(9000, 25601, STEP), 5)
            periods = sorted({row["period_ps"] for row in alternative.pop("entries")})
            result["constrained_reference"].append(dict(mismatch_ppm=ppm, period_ps=periods, **alternative))
    return result


def run(build, description, require=False):
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    parser.add_argument("datapath", type=Path)
    parser.add_argument("taps", type=Path)
    parser.add_argument("--mismatch-ppm", default=0, type=int,
                        help="shorten early and lengthen late sensor transit by this fraction")
    parser.add_argument("--check", type=Path, help="verify a saved report instead of printing")
    if not require:
        parser.add_argument("--require-controller", action="store_true",
                            help="exit 1 if the original controller has no total lookup")
    args = parser.parse_args()
    try:
        report = build(args.datapath, args.taps, args.mismatch_ppm)
        if args.check:
            autotune.compare(args.check, report)
        else:
            print(json.dumps(report, indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(str(error))
    return int((require or args.require_controller) and not report["feasible"])


if __name__ == "__main__":
    raise SystemExit(run(solve, __doc__))
