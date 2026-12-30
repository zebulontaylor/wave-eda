"""Check the 1.15 µm chain with TX4 measurements at the same period."""

import argparse
from hashlib import sha256
import json
from statistics import fmean
import sys

from surfing.native import freeze

from . import cadence, fields, sizing, study


TX = study.PHYSICAL / "io/accelerated.json"


def network(corner, *, ss2450=False):
    if ss2450 and corner != "ss":
        raise ValueError("only SS has a 2450 ps measurement")
    source = cadence.SOURCE.with_name("fanout_ss_2450_1_15.json") if ss2450 else cadence.SOURCE
    path = TX.with_name("ss2450.json") if ss2450 else TX
    return matched(corner, source, path)


def matched(corner, source, path):
    measured = json.loads(path.read_bytes())
    if (measured["source_sha256"][f"pulses/{source.name}"] != sha256(source.read_bytes()).hexdigest()
            or measured["wn_um"] != 1.15):
        raise ValueError("TX4 measurements refer to a different timing network")
    case = sizing.experiment("fanout", corner)
    chain = json.loads(source.read_bytes())["fanout"]["1.15"][corner]
    model = study.Network(case.graph, case.cells, chain, case.io, by_output=True)
    tx, = (r for r in measured["cases"] if r["corner"] == corner and
           r["pairs"] == 4 and r["shared"] and not r.get("extracted") and r["wire_um"] == 0)
    if tx["period_ps"] != model.period:
        raise ValueError("TX4 period does not match assist source")
    model.io.update(tx_delay_ps=fmean(tx["launch_to_data_ps"]), tx_width_ps=fmean(tx["data"]["width_ps"]))
    return model, study.digest(tx)


def draws(model, stream, start, gpu=False, **options):
    jobs = [(i, "independent", study.SIGMA_PCT, start+i) for i in range(study.DIES)]
    return [dict(sizing.compact(row), outside_table=row["outside_table"])
            for _, row in cadence.batch(model, stream, jobs, gpu, **options)]


def analyze(corner, gpu=False):
    model, tx_hash = network(corner)
    print(f"Measured TX4 {corner} {model.period} ps", file=sys.stderr, flush=True)
    sample, holdout = study.words(study.SHORT), fields.holdout()
    timing, inputs, _ = study.schedule(model.graph, model.spine, model.io, sample)
    frozen = freeze(model.graph, model.cells, timing, inputs)
    return study.clean(dict(sha256=cadence.hashes(model), period_ps=model.period, tx_sha256=tx_hash,
                            tx_delay_ps=model.io["tx_delay_ps"], tx_width_ps=model.io["tx_width_ps"],
                            long=dict(cadence.batch(model, study.words(study.LONG), list(study.tests(5)), gpu)),
                            transitions=study.stress(model, sizing.pairs()), runs=study.stress(model, sample),
                            independent=draws(model, sample, 0, gpu),
                            frozen=dict(runs=study.stress(model, sample, frozen=frozen),
                                        independent=draws(model, sample, 0, frozen=frozen)),
                            off=study.summarize(model.run(sample, assist=False)),
                            holdout=dict(runs=study.stress(model, holdout),
                                         independent=draws(model, holdout, study.DIES, gpu))))


def report(corners, seed=fields.HOLDOUT_SEED, start=study.DIES):
    payload = cadence.report(corners)
    packed = b"".join(w.to_bytes(8, "little") for w in fields.holdout(seed))
    payload["holdout"] = dict(count=study.SHORT, seed=hex(seed),
                              sha256=sha256(packed).hexdigest(), first_draw=start)
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    parser.add_argument("--gpu", action="store_true", help="use CUDA for 10,000 launches")
    args = parser.parse_args()
    results = {c: analyze(c, args.gpu) for c in args.corner or study.CORNERS}
    print(json.dumps(report(results), indent=2, allow_nan=False))
