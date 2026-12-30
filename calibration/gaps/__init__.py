"""Test how four-tap period selection depends on the sampled voltages."""

from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from calibration.autotune import compare, read
from calibration.divider import error
from calibration.pvt.solve import bounds, choose, count
from calibration.pvt.table import REF_CLOCK, build
from .coverage import cover


HERE = Path(__file__).resolve().parent
PHYSICAL = HERE.parents[2] / "wave-physical/pvt"


def holdout(row, name, entry, grids, delta):
    """Refit only the period for this signature, keeping the monitor fixed."""
    others = [n for n in entry["corners"] if n != name]
    result = dict(counts=entry["counts"], full_period_ps=entry["period_ps"],
                  fit_corners=others)
    if not others:
        return dict(result, status="unmapped")
    period = choose({n: grids[n] for n in others}, others)["period_ps"]
    d = delta(period)
    return dict(result, period_ps=period,
                status="pass" if period in grids[name] else "outside_grid",
                setup_slack_ps=2 * (period - d) - row["setup_ps"],
                hold_slack_ps=row["max_period_ps"] - period - d)


def crossings(a, b, periods, delta):
    """Find mandatory transitions across adjacent presets with the same limiting pins."""
    if any(a["limiting"][key] != b["limiting"][key] for key in ("setup", "hold")):
        return
    slow, fast = sorted((a, b), key=lambda row: row["setup_ps"], reverse=True)
    for p, q in zip(periods, periods[1:]):
        x, y = p - delta(p), q + delta(q)
        # Setup excludes every preset <= p at one endpoint. At the other,
        # hold excludes every preset >= q. No sensor can avoid the switch.
        if not (fast["setup_ps"] <= 2 * x < slow["setup_ps"]
                and fast["max_period_ps"] < y <= slow["max_period_ps"]):
            continue
        # Move each limiting constraint the same fraction from fast to slow.
        # The falling setup slack and rising hold slack intersect where their
        # maximum is smallest. A negative maximum excludes every preset.
        s, h = fast["setup_ps"], fast["max_period_ps"]
        ds, dh = slow["setup_ps"] - s, slow["max_period_ps"] - h
        f = Fraction(2 * x + y - s - h, ds + dh)
        slack = 2 * x - s - f * ds
        yield dict(presets_ps=[p, q], short_ps=x, long_ps=y, required_ratio=y / x,
                   setup_pin=a["limiting"]["setup"], hold_pin=a["limiting"]["hold"],
                   model=dict(fraction_from_fast=str(f), setup_ps=float(s + f * ds),
                              max_period_ps=float(h + f * dh), common_slack_ps=float(slack)))


def observe(monitor, fast, slow, fraction, periods):
    """Apply the same fraction to each polarity's old and new capture bounds."""
    samples = [monitor["corners"][name] for name in (fast, slow)]
    lo, hi = [bounds(row, monitor["uncertainty_ps"], 0, 4) for row in samples]
    taps = [tuple(x + fraction * (y - x) for x, y in zip(a, b)) for a, b in zip(lo, hi)]
    pulse = max(row["pulse"]["min_period_ps"] for row in samples)
    result = count(taps, pulse, REF_CLOCK)
    if not result:
        return dict(status="ambiguous")
    counts, margin = result
    period = periods.get(counts)
    return dict(status="request" if period else "unmapped", counts=list(counts),
                margin_ps=float(margin), period_ps=period)


def alias_example(rows, monitor, lookup):
    """Two well-separated states within a single unassigned tap history."""
    fast, slow = "ss_n40C_1v76", "ss_n40C_1v60"
    states = []
    for f in (Fraction(3, 8), Fraction(7, 8)):
        def interpolate(key):
            return rows[fast][key] + f * (rows[slow][key] - rows[fast][key])
        states.append(dict(fraction_from_fast=str(f), setup_floor_ps=float(interpolate("setup_ps") / 2),
                           hold_limit_ps=float(interpolate("max_period_ps")),
                           monitor=observe(monitor, fast, slow, f, lookup)))
    return dict(corners=[fast, slow], states=states)


def analyze(table, tile, libraries, monitor):
    if tile["cycles"] != 2 or tile["phase_ps"] != 0:
        raise ValueError("expected two-cycle zero-phase timing")

    def delta(period):
        return error(period, tile["jitter_ps"], tile["drift_ppm"])

    sweeps = defaultdict(list)
    grids = {}
    rows = tile["corners"]
    for name, lib in libraries.items():
        if not lib["in_range"]:
            continue
        row = rows[name]
        if row["lib_sha256"] != lib["sha256"] or not row["in_range"]:
            raise ValueError(f"{name}: timing and library disagree")
        grids[name] = dict(zip(row["grid_ps"], row["margins_fs"], strict=True))
        sweeps[lib["process"], lib["temperature_c"]].append(name)

    entries = table["entries"]
    assigned = {name: entry for entry in entries for name in entry["corners"]}
    if assigned.keys() != grids.keys() or len(grids) != sum(len(e["corners"]) for e in entries):
        raise ValueError("each in-range corner must have exactly one table entry")
    options = sorted({period for entry in entries for period in entry["grid_ps"]})
    lookup = {tuple(e["counts"]): e["period_ps"] for e in entries}
    periods = sorted(set(lookup.values()))
    fits, transitions, gaps = {}, [], []
    for names in sweeps.values():
        names.sort(key=lambda n: libraries[n]["voltage_v"])
        for name in names[1:-1]:
            fits[name] = holdout(rows[name], name, assigned[name], grids, delta)
        for a, b in zip(names, names[1:]):
            fast, slow = sorted((a, b), key=lambda n: rows[n]["setup_ps"])
            for bound in crossings(rows[a], rows[b], periods, delta):
                model = bound["model"]
                if model["common_slack_ps"] < 0:
                    f = Fraction(model["fraction_from_fast"])
                    model["monitor"] = observe(monitor, fast, slow, f, lookup)
                transitions.append(dict(corners=[a, b], **bound))
            # Even an ideal observer cannot use a period outside this union
            # while retaining one setting per signature and all measured points.
            for bound in crossings(rows[a], rows[b], options, delta):
                if bound["model"]["common_slack_ps"] < 0:
                    gaps.append(dict(corners=[a, b], **bound))
    ratios = {n: 2 * rows[n]["max_period_ps"] / rows[n]["setup_ps"] for n in grids}
    return dict(held_out=fits, max_measured_ratio=max(ratios.values()),
                widest_measured_corner=max(ratios, key=ratios.get),
                same_pin_transitions=transitions, modeled_gaps_after_retuning=gaps,
                modeled_alias=alias_example(rows, monitor, lookup),
                modeled_ideal_observer=cover(tile, sweeps.values(), periods, delta))


def report():
    tile = PHYSICAL / "datapath/tile_cm3100.json"
    monitor = PHYSICAL / "monitor/bounds.json"
    table = build(tile, monitor)
    compare(HERE.parent / "pvt/table.json", table)
    return analyze(table, read(tile), read(PHYSICAL / "lib/manifest.json")["corners"], read(monitor))
