"""Swap only the receiver envelope at fixed Wn=1.15 µm and a 2T sample."""

import argparse
import json
import sys

from . import accelerated, cadence, fields, sizing, study, tapers


MEASURED = tapers.APERTURE.with_name("sense2.json")


def network(corner, alternate, *, ss2450=False):
    if ss2450:
        model, _ = accelerated.network(corner, ss2450=True)
    else:
        case = sizing.experiment("fanout", corner)
        chain = json.loads(sizing.SIZING.read_bytes())["fanout"]["1.15"][corner]
        model = study.Network(case.graph, case.cells, chain, case.io, by_output=True)
    if alternate:
        path = tapers.APERTURE if corner == "ss" else MEASURED
        model.io.update(json.loads(path.read_bytes())["envelope"][corner])
    return model


def analyze(corner, gpu=False, *, ss2450=False):
    tests = list(study.tests(5))
    cases = {}
    for key in ("original", "sense2"):
        model = network(corner, key == "sense2", ss2450=ss2450)
        print(f"{corner} {model.period} ps {key}", file=sys.stderr, flush=True)
        cases[key] = dict(sha256=cadence.hashes(model), period_ps=model.period,
                          long=dict(cadence.batch(model, study.words(study.LONG), tests, gpu)),
                          transitions=dict(cadence.batch(model, sizing.pairs(), tests, gpu)),
                          independent=accelerated.draws(model, study.words(study.SHORT), 0, gpu))
        if ss2450:
            holdout = fields.holdout()
            cases[key]["shifted"] = dict(phase_ps=300,
                runs=dict(cadence.batch(model, study.words(study.SHORT), tests, gpu, phase=300)),
                independent=accelerated.draws(model, study.words(study.SHORT), 0, gpu, phase=300))
            cases[key]["holdout"] = dict(runs=dict(cadence.batch(model, holdout, tests, gpu)),
                                         independent=accelerated.draws(model, holdout, study.DIES, gpu))
    return study.clean(cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--ss2450", action="store_true")
    args = parser.parse_args()
    if args.ss2450:
        payload = accelerated.report(dict(ss=analyze("ss", args.gpu, ss2450=True)))
    else:
        payload = cadence.report({c: analyze(c, args.gpu) for c in args.corner or study.CORNERS})
    print(json.dumps(payload, indent=2, allow_nan=False))
