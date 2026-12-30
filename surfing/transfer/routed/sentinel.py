"""Rank registered majority intervals using output and input release timing."""

from argparse import ArgumentParser
from pathlib import Path

import torch

from ..predict import load
from .forecast import HERE
from .holdout import waveform_stats
from .majority import rank, shortlist
from .rail_state import predictions
from .registered import calibrated
from .signals import payload_sha256
from .stress import record


def inspect(model, params, case, folder=None):
    plan = load(HERE / f"registered624_{case}_plan.json")
    words = [int(w, 16) for w in plan["words_hex"]]
    order = rank(model, words)
    probes = shortlist(order)
    _, levels = predictions(model, words, params["rates"])
    answer = {
        "deck_sha256": plan["deck_sha256"],
        "eligible": len(order["branches"]),
        "first_two": probes,
    }
    if folder is None:
        return answer
    result = load(folder / "results.json")
    if (
        payload_sha256(folder / "trace.raw") != result["samples_sha256"]
        or result["deck_sha256"] != plan["deck_sha256"]
    ):
        raise ValueError("changed registered burst")
    circuit = model.circuit | {"source": result["source"]}
    low = waveform_stats(circuit, folder, sorted({i for i, _ in order["branches"]}))
    worst = max(order["branches"], key=lambda pair: low[pair[0], pair[1] - 1])
    i, j = worst
    answer.update(
        {
            "samples_sha256": result["samples_sha256"],
            "worst": list(worst),
            "volts": round(float(low[i, j - 1]), 5),
            "predicted_v": {
                k: round(float(row[i, j - 1]), 5) for k, row in levels.items()
            },
            "worst_rank": {k: v.index(worst) + 1 for k, v in order.items()},
            "worst_gate_rank": {
                k: list(dict.fromkeys(g for g, _ in v)).index(i) + 1
                for k, v in order.items()
            },
            "first_two_v": {
                k: [round(float(low[g, h - 1]), 5) for g, h in pairs]
                for k, pairs in probes.items()
            },
            "failures": [
                [g, h, round(float(low[g, h - 1]), 5)]
                for g, h in order["branches"]
                if low[g, h - 1] >= 0.18
            ],
        }
    )
    return answer


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("case", choices=("stress", "extremes"))
    p.add_argument("--save", action="store_true")
    p.add_argument("--score", type=Path)
    args = p.parse_args()
    torch.set_num_threads(1)
    m, params = calibrated()
    prefix = HERE / f"registered624_{args.case}_majority"
    record(
        prefix.with_suffix(".json"),
        inspect(m, params, args.case),
        args.save and not args.score,
    )
    if args.score:
        record(
            prefix.with_name(prefix.name + "_observed.json"),
            inspect(m, params, args.case, args.score),
            args.save,
        )
