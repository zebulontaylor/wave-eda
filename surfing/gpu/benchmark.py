"""Time repeated packing and replay of the same 43 measured tile scenarios."""

import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from .. import model, operating
from ..variation import fields
from . import DEFAULT_BUDGET, _solve
from .__main__ import cpu, measure, variation


def benchmark(repeats, numpy):
    import numpy as np

    name = "ocv_tapered_tt"
    archive = json.loads(Path(__file__).with_name("results.json").read_bytes())
    reference = archive["batches"][name]
    start = perf_counter()
    graph = model.arithmetic().build("tile")
    cells = json.loads((operating.PHYSICAL / "cells/tt.json").read_bytes())
    jobs = variation(graph, cells, fields.SHORT, "tapered", fields.DIES, numpy=numpy)
    setup_ms = 1000*(perf_counter()-start)
    if list(jobs) != reference["cases"]:
        raise ValueError("Variation inputs differ from the saved comparison")

    def cuda(batch):
        return _solve(batch, DEFAULT_BUDGET)

    warmup = dict(list(jobs.items())[:2])
    start = perf_counter()
    if measure(warmup, cpu)[0] != measure(warmup, cuda)[0]:
        raise ValueError("Warmup mismatch")
    warmup_ms = 1000*(perf_counter()-start)

    # Rebuild the native arrays and allocate device memory every time. Alternate
    # execution order so neither backend always runs immediately after warmup.
    order = [("cpu", cpu), ("gpu", cuda)]
    times = {"cpu": [], "gpu": []}
    for trial in range(repeats):
        for backend, solve in order:
            hashes, _, timing = measure(jobs, solve)
            if hashes != reference[f"{backend}_sha256"]:
                raise ValueError(f"{backend} differed from the saved comparison")
            times[backend].append(timing)
            print(f"{trial+1} {backend} {timing['pack_ms']:.1f} ms pack, "
                  f"{timing['wall_ms']:.1f} ms total, matching hashes", flush=True)
        order.reverse()
    medians = {backend: {k: median(item[k] for item in runs) for k in runs[0] if k.endswith("_ms")}
               for backend, runs in times.items()}
    return dict(batch=name, sha256=hashes, samples=len(jobs), launches=fields.SHORT,
                numpy=np.__version__, numpy_source=numpy, setup_ms=setup_ms, warmup_ms=warmup_ms,
                medians=medians,
                trials=times)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--numpy-source", action="store_true", help="vectorize TX waveform generation")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("positive repeat count required")
    report = benchmark(args.repeats, args.numpy_source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
