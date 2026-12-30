"""Check a shorter fixed-period source on the tile with four-pair transmitters."""

import argparse
import json
import sys

from . import sizing, study
from .network import capture_interval


SOURCE = study.PHYSICAL / "pulses/cadence.json"


def model(corner):
    case = sizing.experiment("fanout", corner)
    chain = json.loads(SOURCE.read_bytes())["fanout"]["1.15"][corner]
    return study.Network(case.graph, case.cells, chain, case.io, by_output=True)


def hashes(network):
    return {k: study.digest(getattr(network, k)) for k in ("graph", "cells", "io", "spine")}


def batch(network, stream, tests, gpu, **options):
    """Keep each burst intact. Compare one stressed CUDA case to native per schedule."""
    from surfing.native import replay

    width = (4 if len(stream) > study.SHORT else 16) if gpu else 1
    for start in range(0, len(tests), width):
        block = tests[start:start+width]
        packed = [network.prepare(stream, *args, numpy=gpu, **options) for _, *args in block]
        if gpu:
            from surfing.gpu import replay_batch
            runs, _ = replay_batch([case for case, _ in packed])
        else:
            runs = [replay(**case) for case, _ in packed]
        for (name, *args), (_, info), run in zip(block, packed, runs, strict=True):
            if gpu and (name == "differential-5" or name == 0):
                reference = replay(**network.prepare(stream, *args, **options)[0])
                for key, value in reference.items():
                    if key not in ("pack_ms", "solve_ms") and run[key] != value:
                        raise AssertionError(f"CPU and CUDA disagree on {key}")
            run.update(info, capture_phase_ps=capture_interval(run["margins_ps"], options.get("phase", 0)))
            yield name, study.summarize(run)


def analyze(corner, gpu=False):
    network = model(corner)
    print(f"TX4 {corner} {network.period} ps", file=sys.stderr, flush=True)
    sample = study.words(study.SHORT)
    fields = {}
    for p in (2, 5):
        for name, mode, percent in study.tests(p):
            if name not in fields:
                fields[name] = study.summarize(network.run(sample, mode, percent))
    independent = []
    for i in range(study.DIES):
        result = network.run(sample, "independent", study.SIGMA_PCT, i)
        independent.append(dict(sizing.compact(result), outside_table=result["outside_table"]))
    case = sizing.experiment("fanout", corner)
    matched = study.Network(case.graph, case.cells, case.chain, case.io, by_output=True)
    full = study.words(study.LONG)
    signed = list(study.tests(5))
    return study.clean(dict(sha256=hashes(network), period_ps=network.period,
                            tx_period_ps=case.source["tx_period_ps"],
                            matched_spine_sha256=study.digest(case.chain),
                            runs=fields, independent=independent,
                            transitions=study.stress(network, sizing.pairs()),
                            off=study.summarize(network.run(sample, assist=False)),
                            long=dict(batch(network, full, signed, gpu)),
                            matched=dict(batch(matched, full, signed, gpu))))


def report(corners):
    return dict(seed=study.SEED, sigma_pct=study.SIGMA_PCT, dies=study.DIES,
                short=study.stimulus(study.SHORT), long=study.stimulus(study.LONG),
                transitions=dict(count=len(sizing.pairs()), sha256=study.digest(sizing.pairs())),
                corners=corners)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    parser.add_argument("--gpu", action="store_true", help="use CUDA for the 10,000-launch cases")
    args = parser.parse_args()
    results = {c: analyze(c, args.gpu) for c in args.corner or study.CORNERS}
    print(json.dumps(report(results), indent=2, allow_nan=False))
