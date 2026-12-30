"""Measure transfer under a changed cell view, evaluation thresholds and PVT."""

import json
from argparse import ArgumentParser
from unittest.mock import patch

import numpy as np
import torch

from ..inset.samples import CASES, PHYSICAL, circuit, crossings
from .model import groups, inputs
from .predict import HERE, load, taps
from .study import evaluate, prepare, summarize

# Loading inset.samples exposes the sibling physical package.
# isort: split
from surfing.lean_ocv import run as ocv
from surfing.lean_ocv.offsets import by_row
from surfing.lean_pvt import run as pvt

ARCHIVE = HERE / "corners.json"


def offsets(graph):
    """Use the midpoint of each measured delay shift range in the isolated tests."""
    rows = load(PHYSICAL / "lean_ocv/screen.json")["results"]
    doses = by_row(graph)
    shift = np.zeros(len(graph["inputs"]) + len(graph["nodes"]))
    for n in graph["nodes"]:
        if n["op"] != "sbuf":
            trial = 25 if doses[n["id"]] == 0 else -25
            ranges = [
                r["delta_ps"]
                for r in rows
                if r["op"] == n["op"] and r["mv"] == trial and r["phase_ps"] is not None
            ]
            if len(ranges) != 4:
                raise ValueError("missing isolated threshold sweep")
            shift[n["id"]] = np.mean(ranges)
    return shift


def snapshot(name):
    folder = PHYSICAL.parent / "build/surfing"
    if name in ("ff_w095", "ss_w095"):
        _, design = pvt.circuit(name)
        profile, folder = "inset_gds", folder / "trim" / name
        read = pvt.CASES[name][3]
    else:
        profile, design, read = ocv.circuit("strong_gds" if name == "strong" else name)
        if name == "strong":
            folder = folder / "lean/cut2_strong_gds_tt_480_d70"
        else:
            design["deck"] = ocv.alter(
                design["deck"], ocv.tile_offsets(design["graph"], profile)
            )
            folder = folder / "lean_ocv" / name / "split"
    spec = (
        ("tail3" if name in ocv.TAIL3 else "cut2"),
        design["source"]["period_ps"],
        design["wn"],
        str(folder),
        read,
    )
    with patch.dict(CASES, {name: spec}):
        return design, crossings(name, design, folder, profile=profile)


def explain_misses(graph, row, model, fast, shift, misses):
    """Separate final cell error from upstream arrival error using observed pins."""
    period = row["period_ps"]
    bits, estimate, margin = model.replay(graph, fast, row["words"], period, shift)
    actual = np.array(row["data_fs"]) / 1000
    clock = np.array(row["fast_fs"]) / 1000
    traces = []
    for gate, j in misses:
        for op, ids, pins, loads, classes in groups(graph):
            if gate not in ids:
                continue
            sample = inputs(pins, ids, loads, bits, actual, clock, period)
            features, base, _ = sample.features(op, classes)
            k = ids.index(gate)
            isolated = (
                base[k, j, 0] + features[0][k, j] @ model.coeff[op][0] + shift[gate]
            )
            traces.append(
                {
                    "gate": gate,
                    "launch": j,
                    "predicted_rise_ps": round(float(estimate[gate, j, 0]), 3),
                    "predicted_margin_ps": round(float(margin[gate, j]), 3),
                    "observed_rise_ps": float(actual[gate, j, 0]),
                    "with_measured_inputs_ps": round(float(isolated), 3),
                    "pin_lateness_ps": {
                        str(pin): round(
                            float(actual[pin, j, 0] - estimate[pin, j, 0]), 3
                        )
                        for pin in pins[k]
                    },
                }
            )
    return traces


def study():
    torch.set_num_threads(1)
    nominal, train, new, old, tx = prepare(6)
    report = {}
    for name in (
        "strong",
        "inset_gds",
        "strong_gds",
        "tt_w095",
        "tt460_tail3_w095",
        "ff_w095",
        "ss_w095",
    ):
        design, record = snapshot(name)
        case = "trim520" if design["wn"] == 0.95 else "tt480"
        if name in ocv.TAIL3:
            case = "tail" + str(design["source"]["period_ps"])
        graph = design["graph"]
        measured = np.array(record["fast_fs"]) / 1000
        proxy = taps(circuit(case), load(HERE / "probes.json")[case], nominal, train)
        shift = offsets(graph) if name in ocv.CASES else None
        if design["corner"] == "tt":
            scale, fast = 1.0, proxy
        else:
            # Both predictors see the same connected timing boundary. Scale
            # the whole time axis by its median delay ratio to a TT probe.
            scale = float(np.median(measured[:, :, 0] / proxy[:, :, 0]))
            fast = measured
        scores, edges, _ = evaluate(
            graph, record, 0, new, old, tx, fast, shift=shift, scale=scale
        )
        if name == "tt460_tail3_w095":
            expected = load(HERE / "split460_forecast.json")
            if edges != expected["edges_fs_sha256"]:
                raise ValueError("split forecast changed")
        scores["scale"] = round(scale, 6)
        scores["samples_sha256"] = record["samples_sha256"]
        scores["clock"] = "probe" if design["corner"] == "tt" else "measured"
        if shift is not None:
            base, _, _ = evaluate(graph, record, 0, new, old, tx, fast)
            scores["without_offsets"] = base["transfer"]
            misses = scores["transfer"]["misses"]
            if misses:
                scores["diagnostic"] = explain_misses(
                    graph, record, new, fast, shift, misses
                )
        report[name] = scores
        summarize(name, scores)
    return report


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    results = study()
    if args.save:
        ARCHIVE.write_text(
            json.dumps(results, separators=(",", ":"), allow_nan=False) + "\n"
        )
    elif load(ARCHIVE) != results:
        raise SystemExit("corner results changed")
