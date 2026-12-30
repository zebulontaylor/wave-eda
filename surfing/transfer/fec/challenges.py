"""Replay independent frame vectors and deliberately unsuitable clock choices."""

import runpy
import sys
from argparse import ArgumentParser
from pathlib import Path

import torch

from ..backannotate.generic import transfer
from ..predict import load
from . import BENCH, GRAPHS, HERE, PHYSICAL, REFERENCE, WORKSPACE, fixture, save
from .stream import replay

SOURCES = WORKSPACE / "wave-array/surfing/fec"


def annex():
    """Concatenate the four published Ethernet codewords, without an idle interval."""
    sys.path.insert(0, str(SOURCES))
    try:
        from reference.annex import examples
        from reference.rs544 import alpha, mul, syndromes

        stream = []
        for _, _, digits in examples():
            if any(syndromes(digits)):
                raise ValueError("invalid published codeword")
            for j in range(0, len(digits), 8):
                group = digits[j : j + 8]
                word = sum(v << (10 * i) for i, v in enumerate(group))
                result = 0
                for root in range(30):
                    value = 0
                    for v in group:
                        value = mul(value, alpha(root)) ^ v
                    result |= value << (10 * root)
                stream.append((word, result, True))
    finally:
        sys.path.pop(0)
    if len(stream) != 272:
        raise ValueError("expected 4 complete codewords")
    return stream


def products(tag):
    """Check lane-zero products against the two 15-error codeword fixtures."""
    root = SOURCES / "eval/products"
    sys.path[:0] = [str(root), str(SOURCES)]
    try:
        module = runpy.run_path(str(root / "run.py"))
        _, events = module["vectors"]()
    finally:
        del sys.path[:2]
    values = {
        (kind, int(j)): int(x, 16) for kind, j, x in (line.split() for line in events)
    }
    return [(values["D", j], values[tag, j + 2], True) for j in range(134, 134 + 136)]


def cases(top, root, bench, fit):
    graph = load(
        root / top / f"{top}.json"
        if top in ("fec8_wave", "fec8x30_wave")
        else PHYSICAL / top / "graph.json"
    )
    if top == "fec8x30_wave":
        words = annex()
        for period in (950, 850, 720, 750, 1506):
            yield (
                f"annex{period}",
                graph,
                transfer(graph, load(REFERENCE), period),
                words,
            )
    elif top == "fec8_wave":
        yield (
            "full8",
            graph,
            transfer(graph, load(REFERENCE), 720),
            fixture(graph, bench),
        )
    elif top == "fec4_wave":
        yield (
            "full4",
            graph,
            load(fit or HERE / "estimated4/fit.json"),
            fixture(graph, bench),
        )
    else:
        tag = {"fec_pow3_wave": "P3", "fec_pow15_wave": "P15"}[top]
        yield (
            top,
            graph,
            load(fit or HERE / f"estimatedPow{tag[1:]}/fit.json"),
            products(tag),
        )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "top",
        choices=(
            "fec4_wave",
            "fec8_wave",
            "fec8x30_wave",
            "fec_pow3_wave",
            "fec_pow15_wave",
        ),
    )
    parser.add_argument("--graphs", type=Path, default=GRAPHS)
    parser.add_argument("--bench", type=Path, default=BENCH)
    parser.add_argument("--fit", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cuda", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    for name, graph, cal, stream in cases(args.top, args.graphs, args.bench, args.fit):
        result, _ = replay(
            graph,
            cal,
            stream,
            chunk=192 if len(graph["nodes"]) > 1000 else 1024,
            cuda=args.cuda,
        )
        save(args.out / f"{name}.json", result)
