"""Bind the compiler graph and its output rail loads to each probe measurement."""

import argparse
import json
from pathlib import Path

from surfing.lower.pipeline import digest
from . import inventory, terminal_counts


def combine(graph, row, *, tx2_only=False):
    counts, chains = inventory(graph)
    if digest(graph) != row["graph_sha256"] or counts != row["counts"]:
        raise ValueError("probe run and graph differ")
    result = dict(row, terminals=terminal_counts(graph), spines=chains)
    if tx2_only:
        if not counts["surf_tx2"]:
            raise ValueError("transmitter fixture contains no TX2 cells")
        # The isolated TX bank extends the library without refitting the adder model.
        result["only"] = ["surf_tx2"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", nargs=2, type=Path, required=True,
                        metavar=("GRAPH", "PROBES"))
    parser.add_argument("--tx2", nargs=2, type=Path, metavar=("GRAPH", "PROBES"),
                        help="use only the transmitter coefficient from a TX2 fixture")
    args = parser.parse_args()
    rows = [combine(json.loads(g.read_text()), json.loads(p.read_text())) for g, p in args.run]
    if args.tx2:
        g, p = args.tx2
        rows.append(combine(json.loads(g.read_text()), json.loads(p.read_text()), tx2_only=True))
    print(json.dumps(rows, indent=2, sort_keys=True))
