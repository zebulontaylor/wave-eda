"""Screen measured timing-chain sizes while holding the transmitter model fixed."""

import argparse
import json
from pathlib import Path

from ..model import PHYSICAL, arithmetic
from .__main__ import Experiment, save
from .archive import CORNERS
from .fanout import optimized
from .fitted import screen


TABLE = PHYSICAL / "pulses/widths.json"
TX = PHYSICAL / "io/tapered.json"


def alternatives(name, cells, widths=TABLE, tx=TX):
    profiles = json.loads(widths.read_bytes())
    for network, graph, source in (("fanout", optimized(name), tx),
                                   ("regular", arithmetic().build(name), None)):
        for width in sorted(profiles[network]):
            key = f"{network}/{width}"
            yield key, Experiment(graph, cells, widths, profile=key, tx=source)


def generate(corners):
    cases = []
    for corner in corners:
        cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
        for name in ("dot4", "tile"):
            for label, case in alternatives(name, cells):
                print(label, end="  ")
                cases.append(screen(case))
    return dict(cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corners", choices=CORNERS, nargs="+", default=CORNERS)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    save(options.output, generate(options.corners))
