"""Compare timing-spine assignment and sizing at fixed launch and capture clocks."""

import json
from math import ceil
import sys

from surfing.model import arithmetic
from surfing.native import digest
from surfing.operating import BOUNDARY, CHAIN, PHYSICAL, schedule

from .controls import GUARDED
from .fields import DIES, FIELDS, LONG, SEED, SHORT, STEPS, stimulus, words
from .network import Network, capture_interval


CORNERS = ("tt", "ff", "ss")
VARIANTS = {"short": ("short", False), "grouped": ("short", True),
            "faster": ("faster", False), "grouped_faster": ("faster", True)}
SIGMA_PCT = 5
GUARD_PS = 40
GRID_PS = 100


def profiles(load_faster=True):
    chain = json.loads(CHAIN.read_bytes())
    if load_faster:
        # The uniform .95 chain failed the TX amplitude check.
        chain["faster"] = json.loads(CHAIN.with_name("sizing.json").read_bytes())["tapered"]
    return chain


def summarize(result):
    errors = {k: n for k, n in result["errors"].items() if n}
    fields = ("passed", "good", "first_error", "margins_ps", "latency_ps", "phase_ps",
              "capture_phase_ps", "outside_table", "fast_width_ps", "fast_gap_ps", "tx_width_ps",
              "skew_ps")
    return dict({key: result[key] for key in fields}, errors=errors)


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [clean(x) for x in value]
    return round(value, 6) if isinstance(value, float) else value


def tests(percent):
    yield "nominal", "common", 0
    for mode in FIELDS:
        for p in (-percent, percent):
            yield f"{mode}{p:+d}", mode, p


def sweep(model, stream, **options):
    def first(*args):
        error = model.run(stream, *args, **options)["first_error"]
        return error["launch"] if error else None

    bad = {m: {str(p): first(m, p) for size in STEPS for p in (-size, size)} for m in FIELDS}
    bad["independent"] = [first("independent", SIGMA_PCT, die) for die in range(DIES)]
    return bad


def interval(windows, period):
    """Common phase and grid codes over a finite set of runs."""
    if not windows or any(w is None for w in windows):
        return None
    lo = max(-period/2, max(x for x, _ in windows))
    hi = min(period/2, min(y for _, y in windows))
    if lo > hi:
        return None
    end = (period // GRID_PS) * GRID_PS
    codes = [t for t in range(-end, end+1, GRID_PS) if lo <= t <= hi]
    return dict(phase_ps=[lo, hi], codes_ps=codes)


def calibration(model, stream, percent):
    """Check both clock-source limits without trying new controller settings."""
    t = model.period
    delta = 5 + ceil(t/1000)
    observed = {}
    for label, mode, p in tests(percent):
        windows = []
        for period in (t - delta, t + delta):
            row = model.run(stream, mode, p, period=period)
            windows.append(capture_interval(row["margins_ps"], 0, GUARD_PS))
        observed[label] = interval(windows, t)
    joint = interval([w["phase_ps"] if w else None for w in observed.values()], t)
    return dict(period_error_ps=delta, by_field=observed, joint=joint)


def stress(model, stream, **options):
    return {label: summarize(model.run(stream, mode, p, **options)) for label, mode, p in tests(5)}


def variants(graph, cells, chain, io, select):
    tag = cells["corner"]
    sample = words(SHORT)
    full = words(LONG)
    variants = {}
    for name, (key, grouped) in VARIANTS.items():
        if name not in select:
            continue
        print(f"{tag} {name}", file=sys.stderr, flush=True)
        model = Network(graph, cells, chain[key][tag], io, by_output=grouped)
        variants[name] = dict(period_ps=model.period, by_output=grouped, chain=key,
                              short=sweep(model, sample), long=stress(model, full))
    return variants


def correction(model):
    """Compare grounded assist and event-by-event frozen nominal responses."""
    from surfing.native import freeze

    sample = words(SHORT)
    timing, inputs, _ = schedule(model.graph, model.spine, model.io, sample)
    frozen = freeze(model.graph, model.cells, timing, inputs)
    rows = {"active": dict(at_5pct=stress(model, sample))}
    for label, opts in (("off", dict(assist=False)), ("frozen", dict(frozen=frozen))):
        rows[label] = dict(short=sweep(model, sample, **opts), at_5pct=stress(model, sample, **opts))
    rows["off"]["long"] = summarize(model.run(words(LONG), assist=False))
    return rows


def analyze(corner, select=VARIANTS, diagnostics=True):
    chain = profiles(diagnostics or any(VARIANTS[n][0] == "faster" for n in select))
    io = json.loads(BOUNDARY.read_bytes())["envelope"][corner]
    cells = json.loads((PHYSICAL / "cells" / f"{corner}.json").read_bytes())
    graph = arithmetic().build("tile")
    hashes = {k: digest(chain[k][corner]) for k in sorted({VARIANTS[n][0] for n in select})}
    hashes.update(cells=digest(cells), io=digest(io), graph=digest(graph))
    results = variants(graph, cells, chain, io, select)
    report = dict(sha256=hashes, variants=results, characterized_width_ps=cells["fast_width_ps"])
    if diagnostics:
        model = Network(graph, cells, chain["faster"][corner], io, by_output=True)
        report["correction"] = correction(model)
        standard = Network(graph, cells, chain["short"][corner], io, by_output=True)
        report["correction_standard"] = correction(standard)
        matched = GUARDED["compact_cut15"][corner]
        report["same_rate"] = dict(period_ps=matched)
        for cycles in (1, 2):
            report["same_rate"][str(cycles)] = stress(model, words(SHORT), period=matched, capture_cycles=cycles)
        report["calibration"] = {str(p): calibration(model, words(SHORT), p) for p in (2, 5)}
        report["tx_width_pct"] = {str(p): summarize(model.run(words(SHORT), tx_width=p/100))
                                  for p in (70, 90, 110, 130)}
        report["leaf_skew_ps"] = {str(t): summarize(model.run(words(SHORT), leaf_skew=t))
                                  for t in (-40, -20, -10, 10, 20, 40)}
    return clean(report)


def report(corners):
    return dict(seed=SEED, sigma_pct=SIGMA_PCT, dies=DIES, long=stimulus(LONG), short=stimulus(SHORT),
                guard_ps=GUARD_PS, phase_grid_ps=GRID_PS, corners=corners)
