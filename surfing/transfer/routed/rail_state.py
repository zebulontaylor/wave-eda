"""Estimate reset separately for each previous and current output polarity."""

import gzip
import json
from argparse import ArgumentParser
from pathlib import Path

import numpy as np
import torch

from ...native import digest, words
from ..predict import load
from .forecast import HERE, full_folder
from .holdout import gap, waveform_stats, worst
from .portable import encode, restore
from .probe import WORK
from .signals import payload_sha256
from .stream import MODES, REFERENCES

# isort: split
from surfing.compact_rc.holdout import COMPLEMENT, directed

ARCHIVE = HERE / "rail_state.json.gz"
CASES = [f"{name}_{mode}" for name in ("guide640", "tile680") for mode in MODES]
CASES += [f"{name}_extremes" for name in REFERENCES] + ["tile650_neighbor"]


def classes(bits):
    return 2 * bits[:, :-1] + bits[:, 1:]


def rates(name):
    model = restore(name)
    folder = full_folder(REFERENCES[name][0])
    reference = load(folder / "results.json")
    if (
        payload_sha256(folder / "trace.raw") != model.source
        or reference["samples_sha256"] != model.source
        or reference["annotation"]["spef_sha256"]
        != model.circuit["annotation"]["spef_sha256"]
    ):
        raise ValueError("wrong six-word calibration")
    d = model.circuit | {"source": reference["source"]}
    lows = waveform_stats(d, folder, range(len(model.tau)))
    return rate_table(model, reference["source"]["words"], lows)


def rate_table(model, stream, lows):
    d = model.circuit
    bits, predicted = model.replay(stream)
    # Comparing predicted gaps on both bursts cancels a systematic timing error.
    fraction = np.clip(lows / (0.5 * d["supply_v"]), 1e-5, 0.99999)
    tau = -gap(d, predicted) / np.log(fraction)
    state = classes(bits)
    values = np.stack([np.where(state == k, tau, 0).max(1) for k in range(4)], axis=-1)
    return {"reference_sha256": model.source, "tau_ps": values.tolist()}


def predictions(model, stream, parameters, replay=None):
    bits, data = model.replay(stream) if replay is None else replay
    d = model.circuit
    spacing = gap(d, data)
    prior = model.tau[:, None] * (model.capacitance(bits)[:, :-1] + 10)
    if parameters["reference_sha256"] != model.source:
        raise ValueError("state table has a different calibration")
    table = np.array(parameters["tau_ps"])
    seen = table[np.arange(len(bits))[:, None], classes(bits)]
    # Retain the original conservative estimate if that transition was not exercised.
    matched = np.where(seen > 0, seen, prior)
    levels = {}
    summary = {"unseen": int((seen == 0).sum())}
    for label, tau in (("pooled", prior), ("conditional", matched)):
        levels[label] = v = 0.5 * d["supply_v"] * np.exp(-spacing / tau)
        summary[label] = {
            "worst": worst(v, bits),
            "warnings": int((v >= 0.1 * d["supply_v"]).sum()),
        }
    return summary, levels


def data_words(case):
    _, mode = case.split("_", 1)
    if mode == "heldout":
        return directed("tile")[5:11]
    if mode == "directed":
        return directed("tile")
    if mode == "complement":
        return list(COMPLEMENT)
    plan = load(HERE / f"{case}_plan.json")
    return [int(w, 16) for w in plan["words_hex"]]


def forecast(case, parameters):
    name = case.split("_", 1)[0]
    model = restore(name)
    data = data_words(case)
    summary, levels = predictions(model, data, parameters[name])
    expected = load(HERE / f"{case}_plan.json")
    if (
        digest(data) != expected["word_sha256"]
        or summary["pooled"]["worst"] != expected["reset"]
        or summary["pooled"]["warnings"] != expected["warnings"]["reset"]
        or expected["reference_sha256"] != model.source
    ):
        raise ValueError(f"wrong stream or reference for {case}")
    return summary | {"deck_sha256": expected["deck_sha256"]}, levels, model


def score(case, parameters, plan, root):
    summary, levels, model = forecast(case, parameters)
    if summary != plan:
        raise ValueError(f"changed reset prediction for {case}")
    folder = full_folder(case) if case.split("_", 1)[1] in MODES else root / case
    result = load(folder / "results.json")
    raw = payload_sha256(folder / "trace.raw")
    d = model.circuit | {"source": result["source"]}
    if (
        result["deck_sha256"] != plan["deck_sha256"]
        or result["samples_sha256"] != raw
        or result["source"]["words"] != data_words(case)
    ):
        raise ValueError("wrong validation data")
    v = waveform_stats(d, folder, range(len(model.tau)))
    index = np.unravel_index(v.argmax(), v.shape)
    limit = 0.1 * d["supply_v"]
    bad = v >= limit
    record = {
        "samples_sha256": raw,
        "intervals": int(v.size),
        "failed": int(bad.sum()),
        "worst": result["quality"]["gates"]["max_reset"],
    }
    for key, y in levels.items():
        err = np.abs(y - v) * 1000
        flag = y >= limit
        record[key] = {
            "mae_mv": round(float(err.mean()), 3),
            "max_mv": round(float(err.max()), 3),
            "false_safe": int((bad & ~flag).sum()),
            "false_reject": int((~bad & flag).sum()),
            "at_worst_v": round(float(y[index]), 5),
            "worst_rank": int((y > y[index]).sum()) + 1,
        }
    return record


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    task = p.add_mutually_exclusive_group(required=True)
    task.add_argument("--calibrate", action="store_true")
    task.add_argument("--freeze", action="store_true")
    task.add_argument("--score", nargs="+", choices=CASES)
    task.add_argument("--replay", choices=REFERENCES)
    p.add_argument("--words", nargs="+", type=lambda s: int(s, 16))
    p.add_argument("--root", type=Path, default=WORK)
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    if args.words and not args.replay:
        p.error("--words requires --replay")
    torch.set_num_threads(1)
    if args.calibrate:
        data = encode({key: rates(key) for key in REFERENCES})
        if args.save:
            ARCHIVE.write_bytes(gzip.compress(data, mtime=0))
        elif data != gzip.decompress(ARCHIVE.read_bytes()):
            raise ValueError("changed state fit")
        print(ARCHIVE, ARCHIVE.stat().st_size)
        raise SystemExit(0)
    parameters = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    if args.replay:
        model = restore(args.replay)
        stream = args.words or words(model.circuit["graph"])
        report, _ = predictions(model, stream, parameters[args.replay])
        print(json.dumps(report, indent=2, allow_nan=False), flush=True)
        if not args.words:
            file = HERE / f"{args.replay}_state.json"
            if args.save:
                file.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
            elif report != load(file):
                raise ValueError("changed long state replay")
        raise SystemExit(0)
    file = HERE / "rail_state_plan.json"
    if args.freeze:
        plans = {key: forecast(key, parameters)[0] for key in CASES}
        with file.open("x") as f:
            json.dump(plans, f, indent=2, allow_nan=False)
            f.write("\n")
        for k, v in plans.items():
            print(k, v["conditional"], flush=True)
    else:
        plans = load(file)
        dest = HERE / "rail_state_observed.json"
        rows = load(dest) if dest.exists() else {}
        for case in args.score:
            row = score(case, parameters, plans[case], args.root)
            print(case, row, flush=True)
            if args.save and case not in rows:
                rows[case] = row
                dest.write_text(
                    json.dumps(rows, indent=2, allow_nan=False, sort_keys=True) + "\n"
                )
            elif rows[case] != row:
                raise ValueError("changed reset scores")
