"""Compare TX2 driver and receiver predictions to a separate held-out burst."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

import torch

from ..metrics import COLUMNS, errors
from ..predict import load
from . import LIBRARY
from .samples import sample
from .screen import Screen


def compare(graph, training, holdout):
    measured = sample(graph, holdout)
    meta = measured["meta"]
    report = load(holdout / "results.json")
    rows = list(zip(meta["source"]["words"], meta["expected"], strict=True))
    if not meta["annotation"].get("ideal") or report["verdict"] != "pass":
        raise ValueError("expected an intact pre-route burst")
    result = {
        "library_sha256": sha256(LIBRARY.read_bytes()).hexdigest(),
        "measured": {
            key: report[key] for key in (
                "samples_sha256", "deck_sha256", "graph_sha256", "read_ps", "common_q_bands_ps"
            )
        },
    }
    for key, source in (("pooled", None), ("local", training)):
        model = Screen(graph, meta["corner"], meta["source"]["period_ps"], training=source)
        if model.words and set(model.words).intersection(meta["source"]["words"]):
            raise ValueError("training and held-out bursts share input values")
        forecast, data = model.evaluate(rows, report["read_ps"])
        if not forecast["topology"]["dual_transmitters"]:
            raise ValueError("no TX2 in the graph")
        delta = data - measured["data"]
        result[key] = {
            "forecast": forecast,
            "errors_ps": {
                bank: dict(zip(COLUMNS, errors(delta[ids]), strict=True))
                for bank, ids in (("launch", graph["inputs"]), ("receiver", graph["outputs"]))
            },
        }
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("training", type=Path)
    parser.add_argument("holdout", type=Path)
    args = parser.parse_args()
    torch.set_num_threads(1)
    data = compare(load(args.graph), args.training, args.holdout)
    print(json.dumps(data, indent=2, allow_nan=False))
