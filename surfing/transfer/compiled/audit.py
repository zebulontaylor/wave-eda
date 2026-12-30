"""Keep new-operand, new-topology and new-period transfers separate."""

import json
from argparse import ArgumentParser
from pathlib import Path

import numpy as np
import torch

from ..metrics import errors
from ..predict import guarded, load
from . import HERE
from .samples import emit, graph_hash, sample
from .screen import Screen


def prediction(graph, rows, corner, period, training, cuda):
    forecasts = {}
    edges = {}
    for label, source in (("pooled", None), ("local", training)):
        if label == "local" and source is None:
            continue
        m = Screen(graph, corner, period, training=source)
        report, data = m.evaluate(rows)
        if report["same_calibration_words"]:
            raise ValueError("scoring the local calibration inputs")
        if cuda:
            other, reference = m.evaluate(rows, device="cuda")
            if np.max(np.abs(reference - data)) > 1e-7 or other != report:
                raise ValueError("different CUDA replay")
        forecasts[label] = report
        edges[label] = data
    return forecasts, edges


def compare(folder, graph, rows, forecast, pulses):
    measured = load(folder / "results.json")
    source = measured["source"]
    prior = forecast["pooled"]
    if (
        source["words"] != [w for w, _ in rows]
        or measured["expected"] != [o for _, o in rows]
        or measured["graph_sha256"] != graph_hash(graph)
        or source["period_ps"] != prior["period_ps"]
        or measured["corner"] != prior["corner"]
        or measured["profile"] != prior["profile"]
    ):
        raise ValueError("different electrical test")
    result = {
        k: measured[k]
        for k in (
            "samples_sha256",
            "deck_sha256",
            "common_q_bands_ps",
            "errors",
            "verdict",
        )
    }
    actual = measured["common_q_bands_ps"]
    result["guard_at_predicted_read"] = {
        key: any(guarded(band, report["read_ps"]) for band in actual)
        for key, report in forecast.items()
    }
    try:
        row = sample(graph, folder)
    except ValueError as exc:
        if measured["verdict"] != "fail" or "incomplete pair" not in str(exc):
            raise
        return result | {"missing": str(exc)}
    for k, data in pulses.items():
        delta = data - row["data"]
        result[k] = {
            "outputs": errors(delta[graph["outputs"]]),
            "gates": errors(delta[len(graph["inputs"]) :]),
        }
    return result


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--graphs", type=Path, default=Path("build/surf_lower"))
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument("--cuda", action="store_true")
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--freeze", action="store_true")
    action.add_argument("--score", action="store_true")
    action.add_argument("--check", action="store_true")
    args = p.parse_args()
    torch.set_num_threads(1)
    reports = {}
    edges = {}
    stimuli = {}
    for case, top, vectors, corner, period, training in load(HERE / "splits.json"):
        g = load(args.graphs / (top + ".json"))
        rows = emit.vectors(args.graphs / (vectors + ".hex"))
        reports[case], edges[case] = prediction(
            g,
            rows,
            corner,
            period,
            args.runs / training if training else None,
            args.cuda,
        )
        stimuli[case] = g, rows
        print(
            case,
            [(r["q_ps"], r["prediction"]) for r in reports[case].values()],
            flush=True,
        )

    def verify(name, content, save):
        path = HERE / name
        if save:
            with path.open("x") as f:
                json.dump(content, f, allow_nan=False, indent=2)
                f.write("\n")
        if load(path) != content:
            raise ValueError("changed " + name)

    verify("forecast.json", reports, args.freeze)
    if not args.freeze:
        observed = {
            k: compare(args.runs / k, *stimuli[k], r, edges[k])
            for k, r in reports.items()
        }
        verify("observed.json", observed, args.score)
