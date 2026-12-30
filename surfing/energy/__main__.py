"""Estimate TT720 burst energy with nominal, placement or global-guide wiring."""

import argparse
import json
from pathlib import Path

from surfing.lower.pipeline import digest
from . import estimate
from .wires import placement


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("graph", type=Path)
    p.add_argument("--weak", action="store_true", help="use the measured Weak arithmetic model")
    p.add_argument("--placed", type=Path, help="compile_route preflight directory")
    p.add_argument("--guide", help="guide filename under the placement directory")
    a = p.parse_args()
    if a.guide and not a.placed:
        p.error("--guide requires --placed")
    g = json.loads(a.graph.read_text())
    ff = placement(a.graph, a.placed, a.guide, weak=a.weak) if a.placed else None
    print(json.dumps(dict(estimate(g, wire_ff=ff, weak=a.weak), graph_sha256=digest(g),
                          wires="guide" if a.guide else "placement" if a.placed else "nominal"),
                     indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
