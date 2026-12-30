"""Evaluate one matched 1.15 µm design at 850, 600 and 2600 ps."""

import argparse
from copy import deepcopy
import json
import sys

from surfing.native import freeze

from . import accelerated, cadence, fields, sense2, sizing, study, windows


TX = study.PHYSICAL / "io/fixed.json"
EXTRA = {"tt": 0.30, "ff": 0.20, "ss": 0.45}


def network(corner, revised=True):
    model, source = accelerated.matched(corner, sizing.SIZING, TX)
    if revised:
        model.io.update(json.loads(sense2.MEASURED.read_bytes())["envelope"][corner])
    return model, source


def widen(model):
    """Delay falls on buffers and XORs, charging reset for the largest extension per row."""
    cells = deepcopy(model.cells)
    extra = EXTRA[cells["corner"]]
    for row in cells["cells"]:
        if row["op"] not in ("sbuf", "sxor"):
            continue
        upper = max(row["unassisted_width_ps"], *row["width_ps"])
        if "skew_limit_ps" in row:
            upper += row["skew_limit_ps"] * sum(max(0, a) for a in row["width_per_ps"])
        row["recovery_ps"] += upper * extra
        row["unassisted_width_ps"] *= 1 + extra
        for key in ("width_ps", "width_per_ps"):
            if key in row:
                row[key] = [x * (1 + extra) for x in row[key]]
    return study.Network(model.graph, cells, model.spine, model.io, by_output=True)


def check(model, stream, gpu, start=0):
    return dict(runs=dict(cadence.batch(model, stream, list(study.tests(5)), gpu)),
                independent=accelerated.draws(model, stream, start, gpu))


def thresholds(model, stream, gpu):
    """Retain both signs and all magnitudes even after the first failure."""
    tests = [(name, mode, pct) for step in study.STEPS
             for name, mode, pct in study.tests(step) if pct]
    return {name: dict(sizing.compact(row), outside_table=row["outside_table"])
            for name, row in cadence.batch(model, stream, tests, gpu)}


def analyze(corner, gpu=False):
    sample = study.words(study.SHORT)
    rows = {}
    for name in ("original", "sense2"):
        model, source = network(corner, name == "sense2")
        print(f"{corner} {model.period} ps {name}", file=sys.stderr, flush=True)
        tests = list(study.tests(5))
        long = dict(cadence.batch(model, study.words(study.LONG), tests, gpu))
        detail = rows[name] = dict(sha256=cadence.hashes(model), period_ps=model.period,
                                   tx_sha256=source, tx_delay_ps=model.io["tx_delay_ps"],
                                   tx_width_ps=model.io["tx_width_ps"], long=long,
                                   sampling=windows.scan(long, model.period),
                                   transitions=dict(cadence.batch(model, sizing.pairs(), tests, gpu)),
                                   independent=accelerated.draws(model, sample, 0, gpu),
                                   holdout=check(model, fields.holdout(fields.FIXED_SEED), gpu, 2*study.DIES))
        if name == "sense2":
            timing, inputs, _ = study.schedule(model.graph, model.spine, model.io, sample)
            frozen = freeze(model.graph, model.cells, timing, inputs)
            detail["signed_prefix"] = thresholds(model, sample, gpu)
            detail["frozen"] = accelerated.draws(model, sample, 0, frozen=frozen)
            detail["off"] = study.summarize(model.run(sample, assist=False))
            detail["hypothetical"] = dict(extra_fraction=EXTRA[corner], **check(widen(model), sample, gpu))
    return study.clean(rows)


def report(corners):
    return accelerated.report(corners, fields.FIXED_SEED, 2*study.DIES)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    parser.add_argument("--gpu", action="store_true")
    args = parser.parse_args()
    rows = {c: analyze(c, args.gpu) for c in args.corner or study.CORNERS}
    print(json.dumps(report(rows), indent=2, allow_nan=False))
