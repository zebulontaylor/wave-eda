"""Check the largest 650 ps reset projection on a local cone and a coupled tile."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import torch

from ...native import digest, words
from ..predict import load
from .forecast import HERE
from .holdout import waveform_stats, worst
from .probe import DOT, WORK, simulate, stage, trial
from .reset import cone
from .signals import payload_sha256, truth
from .stream import train
from .witness import compare, holdout


def context(model):
    report = load(HERE / "tile650_stream.json")
    d = model.circuit
    stream = words(d["graph"], report["launches"])
    if (
        report["word_sha256"] != digest(stream)
        or report["reference_sha256"] != model.source
    ):
        raise ValueError("wrong continuous replay")
    reset = report["reset"]
    i, j = reset["gate"], reset["pulse_index"]
    burst = stream[:2] + stream[j - 3 : j + 1]
    target = holdout.submit(d, burst)
    bits, data = model.replay(burst)
    plan = model.assess(burst, bits, data)
    if plan["reset"] != reset | {"pulse_index": 5}:
        raise ValueError("six-word burst lost its predicted reset extreme")
    plan.update(
        words_hex=[f"{v:016x}" for v in burst],
        contexts={
            "reset": {
                "gate": i,
                "long_index": j,
                "burst_index": 5,
                "burst_edges_ps": data[i, 5].round(3).tolist(),
            }
        },
        deck_sha256=sha256(target["deck"].encode()).hexdigest(),
    )
    return target, data, plan


def local(work, d, gate, run):
    cut = cone(
        d, load(DOT.parent / "cut2_tx2/graph.json"), [gate], d["source"]["stop_ps"]
    )
    if run:
        stage(cut, work)
        simulate(work)
    if cut["deck"] != (work / "run.sp").read_text() or any(
        (work / key).read_text() != value for key, value in cut["cell_files"].items()
    ):
        raise ValueError("critical cut changed")
    lows = waveform_stats(d, work, [gate])
    return {
        "active_cells": cut["active_cells"],
        "load_cells": cut["load_cells"],
        "samples_sha256": payload_sha256(work / "trace.raw"),
        "worst": worst(lows, truth(d["graph"], d["source"]["words"]).numpy()),
        "troughs_v": lows[gate].round(5).tolist(),
    }


def record(file, data, save):
    if save and not file.exists():
        with file.open("x") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.write("\n")
    if load(file) != data:
        raise ValueError(f"changed {file}")
    print(data, flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=("cut", "full"))
    parser.add_argument("--root", type=Path, default=WORK)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    d, prediction, plan = context(train("tile650"))
    record(HERE / "tile650_extremes_plan.json", plan, args.simulate)
    if args.scope == "cut":
        base = trial("cut2_tx2", 650, coupled=False)
        targets = {
            "control": base,
            "stress": holdout.submit(base, d["source"]["words"]),
        }
        result = {
            key: local(
                args.root / ("tile650_" + key),
                design,
                plan["reset"]["gate"],
                args.simulate,
            )
            for key, design in targets.items()
        }
        record(HERE / "tile650_extremes_cut.json", result, args.save)
    else:
        work = args.root / "tile650_extremes"
        if args.simulate:
            stage(d, work)
            simulate(work)
        result = compare(d, work, prediction, plan, "tile650")
        record(HERE / "tile650_extremes_observed.json", result, args.save)
