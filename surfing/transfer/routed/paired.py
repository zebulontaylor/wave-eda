"""Transfer the guide's previous measured reset at 640 ps to the same burst at 660 ps."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import torch

from ..predict import guarded, load
from .forecast import HERE, observed_q
from .holdout import waveform_stats
from .probe import DOT, WORK, simulate, stage, trial
from .signals import payload_sha256, stamps
from .stress import record
from .triage import cone, preserve_coupling
from .witness import holdout

REFERENCE = "guide640_extremes"
TARGET = "guide660_extremes"
CENTERS = (1940, 1950, 1960)


def circuit(period, coupled=True):
    words = [int(w, 16) for w in load(HERE / f"{REFERENCE}_plan.json")["words_hex"]]
    return holdout.submit(trial("cut2_guide", period, coupled=coupled), words)


def sample(period, gate, root, run):
    dest = root / f"guide{period}_local"
    d = circuit(period)
    cut = cone(
        circuit(period, False),
        load(DOT.parent / "cut2_guide/graph.json"),
        [gate],
        d["source"]["stop_ps"],
    )
    net = preserve_coupling(cut, d)
    if run:
        stage(net, dest)
        simulate(dest)
    if net["deck"] != (dest / "run.sp").read_text() or any(
        text != (dest / k).read_text() for k, text in net["cell_files"].items()
    ):
        raise ValueError("mismatched coupled cone")
    return {
        "samples_sha256": payload_sha256(dest / "trace.raw"),
        "active_cells": net["active_cells"],
        "load_cells": net["load_cells"],
        "coupling_caps": net["coupling_caps"],
        "volts": waveform_stats(d, dest, [gate])[gate].round(5).tolist(),
    }


def forecast(root, run):
    baseline = load(HERE / f"{REFERENCE}_observed.json")
    risk = baseline["worst_reset"]
    gate = int(risk["pin"][1:])
    before = sample(640, gate, root, run)
    after = sample(660, gate, root, run)
    d = circuit(660)
    idx = risk["pulse_index"] - 1
    v0, v1 = before["volts"][idx], after["volts"][idx]
    additive = risk["volts"] + v1 - v0
    ratio = risk["volts"] * v1 / v0
    q = [baseline["q_ps"][0], round(baseline["q_ps"][1] + 20, 3)]
    return {
        "case": TARGET,
        "deck_sha256": sha256(d["deck"].encode()).hexdigest(),
        "words_hex": load(HERE / f"{REFERENCE}_plan.json")["words_hex"],
        "reference_sha256": baseline["samples_sha256"],
        "reference_reset": risk,
        "before": before,
        "after": after,
        "additive_v": round(additive, 5),
        "ratio_v": round(ratio, 5),
        "reset": max(additive, ratio, max(after["volts"])) < 0.18,
        "q_ps": q,
        "q_guard": {str(c): guarded(q, c) for c in CENTERS},
    }


def score(root, plan, run):
    d = circuit(660)
    work = root / TARGET
    if run:
        stage(d, work)
        simulate(work)
    report = holdout.check(d, work, REFERENCE, CENTERS[0])
    if report["deck_sha256"] != plan["deck_sha256"]:
        raise ValueError("wrong target deck")
    (work / "results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    t, values = holdout.read_raw(work / "trace.raw", d["source"]["stop_ps"])
    gate = int(plan["reference_reset"]["pin"][1:])
    drivers = waveform_stats(
        d, work, range(len(d["graph"]["inputs"]) + len(d["graph"]["nodes"]))
    )
    _, _, rx, source = stamps(d, work, False)
    result = {
        "samples_sha256": source["samples_sha256"],
        "deck_sha256": source["deck_sha256"],
        "source": report["source"],
        "spef_sha256": d["annotation"]["spef_sha256"],
        "verdict": report["verdict"],
        "errors": report["errors"],
        "q_ps": observed_q(d, rx),
        "sampled_q_ps": report["common_q_bands_ps"],
        "worst_reset": report["quality"]["gates"]["max_reset"],
        "quality": report["quality"],
        "coverage": report["coverage"],
        "observed_v": drivers[gate].round(5).tolist(),
        "capture": report["fixed_capture"],
        "alternates": {},
    }
    for center in CENTERS[1:]:
        fixed = holdout.capture(report, t, values, REFERENCE, center)
        bad = {k: n for k, n in report["errors"].items() if k != "fixed_read"}
        if not fixed["inside"] or any(
            row["bad_bits"] or "failure" in row for row in fixed["trials"]
        ):
            bad["fixed_read"] = 1
        result["alternates"][str(center)] = {
            "capture": fixed,
            "errors": bad,
            "verdict": "fail" if bad else "pass",
        }
    return result


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=WORK)
    p.add_argument("--simulate-local", action="store_true")
    p.add_argument("--simulate-full", action="store_true")
    p.add_argument("--score", action="store_true")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    torch.set_num_threads(1)
    plan = forecast(args.root, args.simulate_local)
    record(HERE / f"{TARGET}_plan.json", plan, args.simulate_local)
    if args.score or args.simulate_full:
        result = score(args.root, plan, args.simulate_full)
        record(HERE / f"{TARGET}_observed.json", result, args.save)
