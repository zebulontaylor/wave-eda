"""Retest the narrowest measured 680 ps reset interval on the same tile at 650 ps."""

from argparse import ArgumentParser
from hashlib import sha256
from math import exp
from pathlib import Path

import torch

from ..predict import load
from .forecast import HERE
from .holdout import gap
from .portable import restore
from .probe import WORK, simulate, stage, trial
from .stress import record
from .witness import compare, holdout


def context():
    ref = load(HERE / "tile680_extremes_plan.json")
    actual = load(HERE / "tile680_extremes_observed.json")
    if actual["deck_sha256"] != ref["deck_sha256"]:
        raise ValueError("wrong reference deck")
    prior = actual["worst_reset"]
    i, j = int(prior["pin"][1:]), prior["pulse_index"]
    stream = [int(w, 16) for w in ref["words_hex"]]
    baseline = trial("cut2_tx2", 650)
    burst = baseline["source"]["words"][:2] + stream[j - 3 : j + 1]
    target = holdout.submit(baseline, burst)
    model = restore("tile650")
    old = restore("tile680")
    bits, data = model.replay(burst)
    _, previous = old.replay(stream)
    old_gap = gap(old.circuit, previous)[i, j - 1]
    new_gap = gap(model.circuit, data)[i, 4]
    # Reuse the measured 680 ps residual at the same ordered transition.
    # No new wire correction is needed because both periods use the same SPEF.
    estimate = 0.9 * (prior["volts"] / 0.9) ** (new_gap / old_gap)
    old_cap = model.capacitance(bits)[i, 4]
    direct = 0.9 * exp(-new_gap / (model.tau[i] * (old_cap + 10)))
    plan = model.assess(burst, bits, data)
    plan.update(
        words_hex=[f"{w:016x}" for w in burst],
        contexts={
            "reset": {
                "gate": i,
                "reference_index": j,
                "burst_index": 5,
                "burst_edges_ps": data[i, 5].round(3).tolist(),
            }
        },
        deck_sha256=sha256(target["deck"].encode()).hexdigest(),
        transfer={
            "reference_sha256": actual["samples_sha256"],
            "reference_v": prior["volts"],
            "old_gap_ps": round(float(old_gap), 3),
            "new_gap_ps": round(float(new_gap), 3),
            "direct_v": round(direct, 5),
            "transferred_v": round(float(estimate), 5),
            "reset": bool(estimate < 0.18),
        },
    )
    return target, data, plan


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=WORK)
    p.add_argument("--freeze", action="store_true")
    p.add_argument("--simulate", action="store_true")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    torch.set_num_threads(1)
    d, data, plan = context()
    record(HERE / "tile650_neighbor_plan.json", plan, args.freeze)
    if not args.freeze:
        work = args.root / "tile650_neighbor"
        if args.simulate:
            stage(d, work)
            simulate(work)
        score = compare(d, work, data, plan, "tile650")
        record(HERE / "tile650_neighbor_observed.json", score, args.save)
