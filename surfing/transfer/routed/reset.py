"""Check joint rail return on the highest-capacitance repeating net in a routed dot."""

import json
from argparse import ArgumentParser
from pathlib import Path

import numpy as np

from .model import loads
from .probe import DOT, WORK, design, dot_design, simulate, stage
from .signals import edges, events, load, payload_sha256, read_raw, truth

# Loading inset.samples exposes the sibling physical package.
# isort: split
from surfing.extracted.cone import cone

CASES = [
    "dot720_coupled",
    "dot640_coupled",
    "dot620_coupled",
    "dot630_coupled",
    "auto640_coupled",
    "auto720_coupled",
    "tight640_coupled",
    "tight600_coupled",
    "tile640_coupled",
    "tile680_coupled",
]
ARCHIVE = Path(__file__).with_name("reset.json")


def select(d):
    g = d["graph"]
    bits = truth(g, d["source"]["words"]).numpy()
    cap = loads(d, bits)
    repeated = bits[:, 1:] == bits[:, :-1]
    repeated[: len(g["inputs"])] = False
    active = np.where(repeated, cap[:, 1:], -np.inf)
    if not np.isfinite(active.max()):
        raise ValueError("no repeating active driver")
    i, j = np.unravel_index(active.argmax(), active.shape)
    return int(i), int(j), float(active[i, j])


def measure(case, simulate_cut):
    target = design(case)
    i, j, ff = select(target)
    src = target["source"]
    route = DOT.parent / target["annotation"]["route"]
    grounded = dot_design(route, src["period_ps"], 70, (55, 55, 80, 95, 115))
    cut = cone(grounded, load(route / "graph.json"), [i], src["stop_ps"])
    dest = WORK / (case + "_cut")
    if simulate_cut:
        stage(cut, dest)
        simulate(dest)
    if cut["deck"] != (dest / "run.sp").read_text():
        raise ValueError("changed cut deck")
    if any(
        (dest / file).read_text() != body for file, body in cut["cell_files"].items()
    ):
        raise ValueError("changed cut cell")
    raw = dest / "trace.raw"
    t, v = read_raw(raw, src["stop_ps"])
    rail = [f"t{i}", f"n{i}"]
    pulses = events(rail, {k: edges(t, v[k], 0.5 * cut["supply_v"]) for k in rail})
    if [bit for a, b, bit in pulses] != truth(cut["graph"], src["words"])[i].tolist():
        raise ValueError("incomplete pulses in the selected cone")
    t = np.array(t)
    mask = (t > sum(pulses[j][:2])) & (t < pulses[j + 1][0])
    trough = float(np.maximum(v[rail[0]], v[rail[1]])[mask].min())
    return {
        "gate": i,
        "after_launch": j,
        "cap_ff": ff,
        "active_cells": cut["active_cells"],
        "load_cells": cut["load_cells"],
        "samples_sha256": payload_sha256(raw),
        "trough_v": round(trough, 5),
        "reset": trough < 0.1 * cut["supply_v"],
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--simulate", action="store_true")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    report = {}
    for key in CASES:
        report[key] = measure(
            key, args.simulate and not (WORK / (key + "_cut") / "trace.raw").exists()
        )
        print(key, report[key], flush=True)
    if args.save:
        ARCHIVE.write_text(json.dumps(report, indent=2) + "\n")
    elif load(ARCHIVE) != report:
        raise SystemExit("cut measurements changed")
