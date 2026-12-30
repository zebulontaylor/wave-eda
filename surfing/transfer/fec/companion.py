"""Apply the frozen syndrome period to another affine Ethernet graph."""

from argparse import ArgumentParser
from pathlib import Path
from random import Random

import torch

from ..compiled.samples import emit, graph_hash
from ..predict import load
from . import HERE, REFERENCE, fingerprint, save
from .events import project
from .plan import screen


def companion(graph, reference, plan):
    if (
        graph["name"] not in ("fec_chien_wave", "fec_tx_tail_wave")
        or fingerprint(reference) != plan["reference_sha256"]
    ):
        raise ValueError(
            "expected Ethernet Chien or TX tail with the registered timing reference"
        )
    width = emit.launch_ids(graph)[-1] + 1
    mask = (1 << width) - 1
    rng = Random(0x544514)
    words = [0, mask, mask, 0]
    words.extend(1 << (i * width // 16) for i in range(16))
    words.extend(rng.getrandbits(width) for _ in range(28))
    # These are timing probes. The independent RTL tests check the function.
    train = [(x, emit.evaluate(graph, x)[1], True) for x in words]
    period = plan["k2_test_ps"]
    trial = screen(graph, train, reference, period)
    local = {
        "syndrome_plan_sha256": fingerprint(plan),
        "graph_sha256": graph_hash(graph),
        "reference_sha256": fingerprint(reference),
        "prefix_sha256": fingerprint(train),
        "trials": [trial],
    }
    return {**project(graph, train, reference, local, period), "probe_plan": local}


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("graph", type=Path)
    p.add_argument("--plan", type=Path, default=HERE / "plan.json")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(1)
    save(args.out, companion(load(args.graph), load(REFERENCE), load(args.plan)))
