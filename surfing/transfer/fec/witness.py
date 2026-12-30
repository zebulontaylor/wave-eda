"""Reduce a continuous limit to a vector file, retaining its complete model history."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import torch

from ..backannotate.generic import transfer
from ..compiled.samples import graph_hash
from ..predict import load
from . import BENCH, REFERENCE, fingerprint, fixture, save
from .stream import replay


def limits(report):
    stressed = report["stress"]["0.05"]
    return {
        "settle": stressed["latest_settle_ps_bit_launch"],
        "hold": stressed["first_contamination_ps_bit_launch"],
        **stressed["minimum_ps_pair_launch"],
    }


def extract(report, graph, stream, cal, key, path):
    if (
        report["graph_sha256"] != graph_hash(graph)
        or report["stream_sha256"] != fingerprint(stream)
        or report["calibration_sha256"] != fingerprint(cal)
    ):
        raise ValueError("different checkpoint, graph or stream")
    value, pin, launch = limits(report)[key]
    start = max(0, launch - graph["depth"] - 2)
    end = min(len(stream), launch + 2)
    window = stream[start:end]
    # Recompute the target and previous event in isolation. Earlier events in
    # this burst can have different timing due to the artificial startup.
    local, _ = replay(graph, cal, window)
    index = launch - start
    if limits(local)[key] != [value, pin, index]:
        raise ValueError("shortened stimulus does not reproduce this limiting event")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{x:x} {y:x}\n" for x, y, _ in window))
    return {
        "vector_sha256": sha256(path.read_bytes()).hexdigest(),
        "full_stream_sha256": fingerprint(stream),
        "model_sha256": fingerprint(cal),
        "metric": key,
        "value_ps": value,
        "output_bit" if key in ("settle", "hold") else "pair": pin,
        "full_launch": launch,
        "short_launch": index,
        "first_launch": start,
        "period_ps": report["period_ps"],
        "short_edges_fs_sha256": local["edges_fs_sha256"]["cpu"],
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("metric")
    parser.add_argument("--bench", type=Path, default=BENCH)
    parser.add_argument("--fit", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(1)
    g, result = load(args.graph), load(args.report)
    model = (
        load(args.fit)
        if args.fit
        else transfer(g, load(REFERENCE), result["period_ps"])
    )
    case = extract(result, g, fixture(g, args.bench), model, args.metric, args.out)
    save(args.out.with_suffix(".json"), case)
