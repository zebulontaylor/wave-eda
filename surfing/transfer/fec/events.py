"""Emit a cycle simulation profile from the training-only period projection."""

import argparse
from pathlib import Path

import numpy as np
import torch

from ..backannotate.fit import physical_words, restore
from ..backannotate.generic import transfer
from ..backannotate.profile import profile
from ..backannotate.replay import endpoints
from ..compiled import banks
from ..compiled.samples import graph_hash
from ..predict import digest, load
from . import BENCH, HERE, REFERENCE, fingerprint, fixture, save


def project(graph, train, reference, plan, period, *, latency=2, offset_ps=0):
    (trial,) = [t for t in plan["trials"] if t["period_ps"] == period]
    if (
        fingerprint(train) != plan["prefix_sha256"]
        or fingerprint(reference) != plan["reference_sha256"]
        or graph_hash(graph) != plan["graph_sha256"]
    ):
        raise ValueError("different prefix, reference or graph")
    cal = transfer(graph, reference, period)
    model = restore(graph, cal)
    words = [word for word, _, _ in train]
    bits, edges, _, _ = model.replay(physical_words(graph, words), "cpu")
    if digest(edges) != trial["edges_fs_sha256"]:
        raise ValueError("changed forecast")
    clock = model.clock[:, np.minimum(np.arange(len(words)), 1)]
    changes = endpoints(bits, edges, model)
    medians = np.array([np.median(edges[ids], axis=(0, 1)) for ids in banks(graph)])
    read = round(np.median([r[-1] for r in changes]))
    timing = None
    spans = None
    name = {
        "fec_chien_wave": "Chien",
        "fec_tx_tail_wave": "TX tail",
        "fec8x30_wave": "8x30",
    }[graph["name"]]
    root = latency * period + offset_ps
    if read < root < read + period:
        timing, spans = profile(
            {
                "graph": graph,
                "meta": {
                    **cal["settings"],
                    "source": {"period_ps": period},
                    "cycles": latency,
                },
                "clock": clock,
                "data": edges,
                "rx": changes,
                "inputs": cal["observed"]["input_ps"],
                "capture": cal["observed"]["capture_clock_ps"],
            },
            source=f"TT registered Folded boundary transferred to the {name} graph with nominal loads. Estimated timing only.",
            capture_offset_ps=offset_ps,
        )
    return {
        "period_ps": period,
        "capture_root_ps": root,
        "capture_clock_offset_ps": cal["observed"]["capture_clock_ps"],
        "plan_sha256": fingerprint(plan),
        "median_data_ps": np.round(medians, 3),
        "median_receiver_ps": read,
        "event_model": timing,
        "spans": spans,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--bench", type=Path, default=BENCH)
    parser.add_argument("--plan", type=Path, default=HERE / "plan.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(1)
    g = load(args.graph)
    frozen = load(args.plan)
    prefix = fixture(g, args.bench)[: frozen["prefix_length"]]
    for p in (frozen["k2_test_ps"], 720):
        save(
            args.out / f"event{p}.json", project(g, prefix, load(REFERENCE), frozen, p)
        )
