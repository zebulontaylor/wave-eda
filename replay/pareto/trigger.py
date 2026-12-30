"""Reproduce two inertial losses and adjacent controls using only five words each."""

import argparse
from pathlib import Path

from .compare import WITNESSES, cancellation
from .workload import Tile, save


def trigger(tile):
    launch, bit, cell = WITNESSES[tile.name]
    k, phase, periods = ((3, 0, (2028, 2029, 2030)) if tile.name == "tile_k3"
                         else (4, -530, (1477, 1478)))
    if tile.phase:
        raise ValueError("Use the unmodified SDF and supply the ideal phase at sampling")
    for stream in (tile.words, tile.answers):
        stream["bench"] = stream["bench"][launch-2:launch+3]
    rows = []
    for t in periods:
        q, stats = tile.simulate(t, ["bench"], probes=(cell+"/A", cell+"/X"), verify_cpu=True)
        result = tile.score(t, q["bench"], "bench", k=k, phase_ps=phase)
        pulse = cancellation(tile, t, k, q["bench"], offset=launch-2, phase_ps=phase)
        good = t == periods[-1]
        error = result.get("first_sample_error")
        if (pulse["emitted"] != good or result["sample_errors"] != int(not good)
                or result["aperture_errors"] or stats["overflow"]
                or error and (error["launch"] != 2 or error["pin"] != tile.pins[bit])):
            raise ValueError(f"Unexpected mini-burst result at {t} ps: {result}")
        print(tile.name, t, pulse["margin_fs"], result["sample_errors"])
        rows.append(dict(period_ps=t, pulse=pulse, sample_errors=result["sample_errors"],
                         aperture_errors=result["aperture_errors"], overflow=stats["overflow"]))
    return dict(trial=tile.name, route_sha256=tile.hashes, k=k, ideal_phase_ps=phase,
                bench_center=launch, cpu_cuda_verified=True, periods=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, [trigger(Tile(args.gate / name)) for name in WITNESSES])
