"""Screen optimized dot and tile graphs with loaded multi-output transmitters."""

import argparse
import importlib
import json
from pathlib import Path
import sys

from ..model import ARRAY, PHYSICAL
from .__main__ import Experiment, save
from .archive import CORNERS
from .fitted import screen


def optimized(name, variant="fanout"):
    sys.path.insert(0, str(ARRAY.parent))
    try:
        return importlib.import_module("optimized").build(name, variant)
    finally:
        sys.path.pop(0)


def generate(corners, tx, timing, profile, *, pair_label=None):
    cases, pairs = [], []
    for corner in corners:
        cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
        for name in ("dot4", "tile"):
            case = Experiment(optimized(name), cells, timing, profile=profile, tx=tx)
            result = screen(case)
            cases.append(result)
            if pair_label:
                from .transitions import supplemental
                pairs.append(supplemental(case, pair_label))
    return dict(cases=cases, transitions=pairs) if pair_label else dict(cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--tx", type=Path, required=True)
    parser.add_argument("--timing", type=Path, default=PHYSICAL / "pulses/fanout.json")
    parser.add_argument("--profile", default="tapered")
    parser.add_argument("--pair-label", help="also run the 324-word pair stream with this label")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate(args.corners, args.tx, args.timing, args.profile, pair_label=args.pair_label))
