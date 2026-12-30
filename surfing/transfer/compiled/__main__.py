"""Screen a compiled pulse graph. A completed estimate exits zero, including warnings."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import torch

from .samples import emit, load
from .screen import Screen


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("graph", type=Path)
    p.add_argument("vectors", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--corner", choices=emit.PERIOD_PS, default="tt")
    p.add_argument("--period", type=int)
    p.add_argument("--read", type=float)
    p.add_argument("--tight", action="store_true")
    p.add_argument("--route", type=Path)
    p.add_argument("--guide")
    p.add_argument("--estimated", action="store_true")
    p.add_argument("--training", type=Path)
    p.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    a = p.parse_args()
    torch.set_num_threads(1)
    try:
        model = Screen(
            load(a.graph),
            a.corner,
            a.period,
            route=a.route,
            estimated=a.estimated,
            guide=a.guide,
            tight=a.tight,
            lower_sha256=sha256(a.graph.read_bytes()).hexdigest(),
            training=a.training,
        )
        report, _ = model.evaluate(emit.vectors(a.vectors), a.read, a.device)
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if a.out:
            if a.out.resolve() in (a.graph.resolve(), a.vectors.resolve()):
                raise ValueError("choose a separate output file")
            a.out.parent.mkdir(exist_ok=True, parents=True)
            a.out.write_text(payload)
        print(payload, end="")
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
