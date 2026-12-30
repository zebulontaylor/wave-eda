"""Estimate a compiled pulse graph before full arithmetic simulation."""

import json
from collections import Counter
from functools import lru_cache
from itertools import groupby
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIBRARY = HERE / "fitted.json"


@lru_cache(maxsize=1)
def library():
    return json.loads(LIBRARY.read_bytes())


def banks(graph):
    layers = [graph["inputs"]] + [[] for _ in range(graph["depth"])]
    for node in graph["nodes"]:
        layers[node["level"]].append(node["id"])
    return layers


def degrees(graph):
    """Count sink loads separately on each physical output, including early receivers."""
    return Counter(i for row in graph["nodes"] for i in row["args"]) + Counter(
        graph["outputs"]
    )


def launch_groups(graph):
    """Match the emitter's shared timing pins without importing SPICE during lowering."""
    bits = graph.get("input_bits", graph["inputs"])
    groups = []
    for _, run in groupby(graph["inputs"], key=bits.__getitem__):
        pairs = list(run)
        groups.extend(pairs[j:j+2] for j in range(0, len(pairs), 2))
    return groups


def clock_rows(graph):
    """Describe each leaf's pruned branch, preceding spine and local occupancy."""
    layers = banks(graph)
    # A dual transmitter takes one timing pin, but drives two distinct pairs.
    tx = launch_groups(graph)
    layers[0] = [ids[0] for ids in tx]
    shared = {ids[0]:ids for ids in tx}
    chains = (max(2 * len(layers[0]), max(map(len, layers))) + 63) // 64
    for k in range(chains):
        prior = 0
        for level, bank in enumerate(layers):
            size = 2 if level == 0 else 1
            ids = bank[k * len(bank) // chains : (k + 1) * len(bank) // chains]
            slots = len(ids) * size
            for j, i in enumerate(ids):
                branch = j * size // 32
                leaf = j * size // 8
                leaves = min(4, (slots - 32 * branch + 7) // 8)
                occupied = min(8, slots - 8 * leaf)
                row = [
                    1.0,
                    *[int(level >= q) for q in range(1, 5)],
                    max(level - 4, 0),
                    int(slots > 32),
                    prior,
                    leaves - 4,
                    occupied - 8,
                    int(level == 0) * (occupied - 8),
                ]
                for pin in shared[i] if level == 0 else (i,):
                    yield pin, k, level, branch, leaf, row
            prior += int(slots > 32)


def graph_score(graph):
    """TT estimates in ps for ranking. Lower pulse occupancy, then latency, then cell count."""
    fit = library()["tt"]
    count = len(graph["inputs"]) + len(graph["nodes"])
    fanout = degrees(graph)
    clocks = [None] * count
    for i, _, _, _, _, row in clock_rows(graph):
        clocks[i] = [
            sum(a * b for a, b in zip(coeff, row, strict=True))
            for coeff in fit["clock"]
        ]
    values = [None] * count
    worst = 0
    for i in range(count):
        if i < len(graph["inputs"]):
            a, b = clocks[i]
            op = "tx"
        else:
            n = graph["nodes"][i - len(graph["inputs"])]
            op = n["op"]
            a = max(values[k][0] for k in n["args"])
            b = clocks[i][1]
            worst = max(
                worst,
                max(values[k][1] for k in n["args"])
                - min(values[k][0] for k in n["args"]),
            )
        key = "rx" if i in graph["outputs"] else str(fanout[i])
        delay = fit["typical"][op].get(key, fit["typical"][op]["all"])
        values[i] = a + delay[0], b + delay[1]
        worst = max(worst, values[i][1] - values[i][0])
    latency = max(values[i][0] for i in graph["outputs"]) + max(x[1] for x in fit["rx"])
    return round(worst, 3), round(latency, 3), count
