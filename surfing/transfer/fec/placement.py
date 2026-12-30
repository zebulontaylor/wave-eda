"""Screen the paired data and timing wires of a registered placement before routing."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from ..backannotate.generic import transfer
from ..compiled import clock_rows, launch_groups
from ..compiled.samples import graph_hash
from ..predict import load
from . import BENCH, HERE, REFERENCE, fingerprint, fixture, save
from .stream import replay

# isort: split
from surfing.compile_io.pressure import planned
from surfing.compile_rc import estimate_net


def project(layout, graph, source, lower_sha256):
    """Estimate only the core wires. Hold the HD trees and D pins at the reference boundary."""
    pins = planned(layout)
    if pins.graph["profile"] != "weak" or pins.graph["lower_sha256"] != lower_sha256:
        raise ValueError("expected the matching Weak registered layout")
    nets = pins.graph["nets"]
    estimates = {}

    def wire(name):
        if name not in estimates:
            estimates[name] = estimate_net(pins, name)
        return estimates[name]

    def cap(name):
        return wire(name)["cap_ff"]

    if source["settings"]["graph_sha256"] != graph_hash(graph):
        raise ValueError("different reference graph")
    count = len(graph["inputs"]) + len(graph["nodes"])
    data_ff = np.array([[cap(f"{rail}{i}") for rail in "nt"] for i in range(count)])
    nominal = np.ones_like(data_ff)
    nominal[graph["outputs"]] = 3
    clock = np.zeros_like(data_ff)
    tx = {i: k for k, pairs in enumerate(launch_groups(graph)) for i in pairs}
    for i, k, level, branch, leaf, _ in clock_rows(graph):
        bank = f"p{k}_{level}_b{branch}"
        output = f"p{k}_{level}_l{leaf}"
        pin = f"xg{i}:fast" if level else f"xtx{tx[i]}:launch"
        if nets[output].get(pin) != "input":
            raise ValueError("placement changed the timing tree")
        # The calibrated HD insertion precedes this ladder. Only add wire increments.
        prior = sum(
            cap(f"b{k}_neg{j}") + cap(f"b{k}_clk{j + 1}") - 2 for j in range(level)
        )
        tap = cap(f"b{k}_{level}") - 1
        line = wire(output)
        sink_ps = np.log(2) * line["sink_r"][pin] * (0.5 * line["cap_ff"] + 3) / 1000
        clock[i] = prior + tap + 0.4 * cap(bank) + 0.55 * cap(output) + sink_ps
    top = sorted(estimates, key=lambda n: (-cap(n), n))
    return {
        **source,
        "wire": {
            "cap_ff": data_ff - nominal,
            "clock_ps": clock,
            "rx_ps": np.zeros(len(graph["outputs"])),
        },
    }, {
        "preflight_sha256": sha256(
            (layout / "preflight.json").read_bytes()
        ).hexdigest(),
        "nets": len(estimates),
        "capacitance_sha256": fingerprint({n: cap(n) for n in estimates}),
        "largest_ff": [[name, round(cap(name), 4)] for name in top[:5]],
        "data_ff_range": [
            round(float(data_ff.min()), 4),
            round(float(data_ff.max()), 4),
        ],
        "clock_delta_ps": [round(float(clock.min()), 4), round(float(clock.max()), 4)],
        "boundary": "fixed estimated-load HD insertion and D pin delays",
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("layout", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fit", type=Path)
    mode.add_argument("--period", type=int)
    parser.add_argument("--bench", type=Path, default=BENCH)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cuda", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    g = load(args.graph)
    if args.fit:
        base = load(args.fit)
    else:
        base = transfer(
            g,
            load(REFERENCE),
            args.period
            if args.period is not None
            else load(HERE / "plan.json")["k2_test_ps"],
        )
    cal, info = project(
        args.layout, g, base, sha256(args.graph.read_bytes()).hexdigest()
    )
    prefix = fixture(g, args.bench)[:192]
    result, _ = replay(g, cal, prefix, cuda=args.cuda)
    save(args.out, {**info, "forecast": result})
