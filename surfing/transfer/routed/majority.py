"""Select repeated-rail majority gates for reduced or full SPICE checks."""

import json
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

import numpy as np
import torch

from ..predict import load
from .forecast import HERE, full_folder
from .holdout import gap, waveform_stats
from .portable import restore
from .probe import WORK
from .rail_state import CASES, MODES, data_words
from .signals import edges, events, payload_sha256, read_raw
from .stream import REFERENCES
from .stress import record

CRITERIA = ("short_gap", "wire", "loaded_gap", "input_reserve", "branches")
PLAN = HERE / "majority_plan.json"
OBSERVED = HERE / "majority_observed.json"


def rank(model, words):
    bits, data = model.replay(words)
    d = model.circuit
    fast = model.starts(bits)[0]
    gaps = gap(d, data)
    nodes = d["graph"]["nodes"]
    fanout = Counter(a for n in nodes for a in n["args"])
    scores = {}
    for node in nodes:
        if node["op"] != "smaj":
            continue
        i, args = node["id"], node["args"]
        for j in range(1, len(words)):
            bit = bits[i, j]
            if bit != bits[i, j - 1]:
                continue
            new = data[args, j, 0][bits[args, j] == bit]
            old = data[args, j - 1, 1][bits[args, j - 1] == bit]
            # Two same-polarity inputs can enable a majority path. The previous
            # pulse can be extended by a late data or assist fall.
            reserve = (
                d["source"]["period_ps"]
                + np.sort(new)[1]
                - max(old.max(), fast[i, j - 1, 1])
            )
            cap = model.cap_ff[i, bit]
            load_ff = cap + 10 + 3 * fanout[i]
            interval = gaps[i, j - 1]
            stress = load_ff / max(interval, 1e-3)
            scores[i, j] = (
                -interval,
                cap,
                stress,
                load_ff / max(reserve, 1e-3),
                len(new) * stress,
            )
    return {
        key: sorted(scores, key=lambda idx: -scores[idx][k])
        for k, key in enumerate(CRITERIA)
    }


def shortlist(ranks):
    return {key: [list(idx) for idx in rows[:2]] for key, rows in ranks.items()}


def case_ranks(case):
    ref = case.split("_", 1)[0]
    model = restore(ref)
    stream = data_words(case)
    ranks = rank(model, stream)
    return (
        model,
        ranks,
        {
            "reference_sha256": model.source,
            "eligible": len(ranks["branches"]),
            "first_two": shortlist(ranks),
        },
    )


def score(root, case, plan):
    model, ranks, expected = case_ranks(case)
    if plan != expected:
        raise ValueError("changed majority ranking")
    ref = load(HERE / "rail_state_observed.json")[case]
    folder = full_folder(case) if case.split("_", 1)[1] in MODES else root / case
    result = load(folder / "results.json")
    if (
        ref["samples_sha256"] != payload_sha256(folder / "trace.raw")
        or result["source"]["words"] != data_words(case)
        or result["deck_sha256"] != load(HERE / f"{case}_plan.json")["deck_sha256"]
    ):
        raise ValueError("wrong validation waveform")
    d = model.circuit | {"source": result["source"]}
    ids = sorted({i for i, _ in ranks["branches"]})
    lows = waveform_stats(d, folder, ids)
    measured = {idx: float(lows[idx[0], idx[1] - 1]) for idx in ranks["branches"]}
    target = max(measured, key=measured.get)
    data = {
        "samples_sha256": ref["samples_sha256"],
        "worst": list(target),
        "volts": round(measured[target], 5),
        "failed": [
            [i, j, round(v, 5)]
            for (i, j), v in measured.items()
            if v >= 0.1 * d["supply_v"]
        ],
        "worst_rank": {k: rows.index(target) + 1 for k, rows in ranks.items()},
        "first_two_v": {
            k: [round(measured[idx], 5) for idx in rows[:2]]
            for k, rows in ranks.items()
        },
    }
    return data


def context(model, folder, expected, gate, polarity):
    """Explain the prior and current rail histories at a measured failure."""
    report = load(folder / "results.json")
    src = report["source"]
    if payload_sha256(folder / "trace.raw") != expected:
        raise ValueError("wrong pin samples")
    t, v = read_raw(folder / "trace.raw", src["stop_ps"])
    bits, data = model.replay(src["words"])
    half = model.circuit["supply_v"] / 2

    def crossings(names):
        return events(names, {p: edges(t, v[p], half) for p in names})

    pulse = crossings([f"t{gate}", f"n{gate}"])
    inputs = [
        crossings([f"pin_xg{gate}_{pin}t", f"pin_xg{gate}_{pin}f"]) for pin in "abc"
    ]
    assist = edges(t, v[f"f{gate}"], half)["rise_ps"]
    measured = waveform_stats(model.circuit | {"source": src}, folder, [gate])[gate]
    rows = []
    for j in range(1, len(pulse)):
        if any(bits[gate, k] != polarity for k in (j - 1, j)):
            continue
        prior_fall = sum(pulse[j - 1][:2])
        predicted_from = (
            src["rise_ps"] + (j - 1) * src["period_ps"] + data[gate, j - 1, 1]
        )
        predicted_to = src["rise_ps"] + j * src["period_ps"] + data[gate, j, 0]
        rows.append(
            {
                "launch": j,
                "operands": ["".join(str(x[k][2]) for x in inputs) for k in (j - 1, j)],
                "input_lead_ps": [round(assist[j] - x[j][0], 3) for x in inputs],
                "predicted_gap_ps": round(float(predicted_to - predicted_from), 3),
                "measured_gap_ps": round(pulse[j][0] - prior_fall, 3),
                "early_rise_ps": round(float(predicted_to - pulse[j][0]), 3),
                "late_fall_ps": round(float(prior_fall - predicted_from), 3),
                "volts": round(float(measured[j - 1]), 5),
            }
        )
    return {"samples_sha256": expected, "rows": rows}


def explain(root):
    model = restore("guide640")
    case = "guide640_extremes"
    result = load(HERE / (case + "_observed.json"))
    pin = result["worst_reset"]["pin"]
    gate, bit = int(pin[1:]), "nt".index(pin[0])
    return {
        "pin": pin,
        "original_ff": float(restore("tile680").cap_ff[gate, bit]),
        "guide_ff": float(model.cap_ff[gate, bit]),
        "calibration": context(
            model, full_folder("guide640_coupled"), model.source, gate, bit
        ),
        "extremes": context(model, root / case, result["samples_sha256"], gate, bit),
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--reference", choices=REFERENCES)
    action.add_argument("--freeze", action="store_true")
    action.add_argument("--explain", action="store_true")
    action.add_argument("--score", nargs="+", choices=CASES)
    parser.add_argument("--root", type=Path, default=WORK)
    parser.add_argument("--words", nargs="+", type=lambda s: int(s, 16))
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    if bool(args.reference) != bool(args.words):
        parser.error("supply --reference and --words together")
    if args.reference:
        print(json.dumps(shortlist(rank(restore(args.reference), args.words))))
    elif args.explain:
        record(HERE / "guide640_context.json", explain(args.root), args.save)
    elif args.freeze:
        plans = {k: case_ranks(k)[2] for k in CASES}
        with PLAN.open("x") as out:
            json.dump(plans, out, indent=2, allow_nan=False)
            out.write("\n")
        for key, plan in plans.items():
            print(key, plan["eligible"], plan["first_two"]["branches"])
    else:
        plans = load(PLAN)
        rows = load(OBSERVED) if OBSERVED.exists() else {}
        for case in args.score:
            row = score(args.root, case, plans[case])
            if args.save and case not in rows:
                rows[case] = row
                OBSERVED.write_text(
                    json.dumps(rows, indent=2, allow_nan=False, sort_keys=True) + "\n"
                )
            elif row != rows[case]:
                raise ValueError("changed majority scores")
            print(case, row["worst"], row["volts"], row["worst_rank"], flush=True)
