"""Routed timing graphs for a tile with two waves on each side of a midpoint."""

import gzip
import json
from pathlib import Path

from balance.pareto.snapshot import decode
from balance.physical import CORNERS

HERE = Path(__file__).resolve().parent


def load(tag="tt"):
    """Return the graph, launch clock arrivals keyed by Q pin, and clock floor in ps."""
    names = {name[:2]: name for name in CORNERS}
    corner = names[tag]
    with gzip.open(HERE / (tag + ".json.gz"), "rt") as stream:
        data = json.load(stream)
    graph = decode(corner, data)
    clocks = data["clock_ps"]
    if data["corner"] != graph.name or clocks.keys() != {pin for pin, edge in graph.launch}:
        raise ValueError(f"Inconsistent launch data for {tag}")
    return graph, clocks, data["clock_floor_ps"]
