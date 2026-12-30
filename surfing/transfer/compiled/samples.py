"""Extract complete paired trajectories from the compiled SKY130 emitter."""

from hashlib import sha256

import numpy as np

from ..predict import load
from ..routed.portable import encode
from ..routed.signals import edges, events, payload_sha256, read_raw
from . import launch_groups

# isort: split
from surfing.compile import emit


def graph_hash(graph):
    return sha256(encode(graph)).hexdigest()


def check(graph, rows):
    emit.levels(graph)
    width = emit.launch_ids(graph)[-1] + 1
    if len(rows) < 2:
        raise ValueError("need at least two consecutive launches")
    for j, (w, target) in enumerate(rows):
        if (
            type(w) is not int
            or type(target) is not int
            or not 0 <= w < 1 << width
            or emit.evaluate(graph, w)[1] != target
        ):
            raise ValueError(f"input width or reference mismatch at launch {j}")


def physical_words(graph, words):
    """Pack checked logical launch values into the pulse engine's physical bit order."""
    if "input_bits" not in graph:
        return words
    mapping = emit.launch_ids(graph)
    return [sum(((w >> bit) & 1) << i for i, bit in enumerate(mapping)) for w in words]


def sample(g, folder):
    meta = load(folder / "meta.json")
    report = load(folder / "results.json")
    path = folder / "trace.raw"
    src = meta["source"]
    if (
        graph_hash(g) != meta["graph_sha256"]
        or payload_sha256(path) != meta["samples_sha256"]
        or any(
            meta[k] != report[k]
            for k in (
                "corner",
                "profile",
                "deck_sha256",
                "graph_sha256",
                "samples_sha256",
                "source",
            )
        )
        or sha256((folder / "run.sp").read_bytes()).hexdigest() != meta["deck_sha256"]
    ):
        raise ValueError("wrong graph, deck, metadata or raw samples")
    rows = list(zip(src["words"], meta["expected"], strict=True))
    check(g, rows)
    t, v = read_raw(path, src["stop_ps"])
    vdd = meta["supply_v"]

    def half(pin):
        return edges(t, v[pin], vdd / 2)

    roots = np.array(half("clk")["rise_ps"])
    if not np.array_equal(
        roots, src["rise_ps"] + np.arange(len(rows)) * src["period_ps"]
    ):
        raise ValueError("wrong root clocks")
    bits = np.array([emit.evaluate(g, w)[0] for w, _ in rows]).T
    data = np.zeros((*bits.shape, 2))
    clock = np.zeros_like(data)
    lows = np.zeros_like(bits[:, :-1], dtype=float)
    times = np.array(t)
    groups = launch_groups(g)
    if "input_bits" in g and (
        meta.get("groups") != groups
        or meta.get("tx_bits") != [g["input_bits"][ids[0]] for ids in groups]
        or meta["pins"]["leaves"][0] != [f"f{ids[0]}" for ids in groups]
    ):
        raise ValueError("transmitter timing assignment differs from the graph")
    fast = {pair:ids[0] for ids in groups for pair in ids}
    for i in range(len(bits)):
        h = half(f"f{fast.get(i, i)}")
        clock[i] = np.stack((h["rise_ps"], h["fall_ps"]), axis=1) - roots[:, None]
        rails = [f"t{i}", f"n{i}"]
        seq = events(rails, {k: half(k) for k in rails})
        if [k for _, _, k in seq] != bits[i].tolist():
            raise ValueError(f"incomplete pair {i}")
        data[i] = np.array([[a, a + b] for a, b, _ in seq]) - roots[:, None]
        both = np.maximum(v[rails[0]], v[rails[1]])
        for j, (a, b, _) in enumerate(seq[:-1]):
            first = times.searchsorted(a + b, side="right")
            end = times.searchsorted(seq[j + 1][0])
            lows[i, j] = both[first:end].min(initial=vdd / 2)
    rx = []
    for q, i in enumerate(g["outputs"]):
        desired = bits[i] ^ g["output_invert"][q]
        levels = [edges(t, v[f"q{q}"], x * vdd) for x in (0.1, 0.5, 0.9)]
        for key, delta in (("rise_ps", 1), ("fall_ps", -1)):
            changes = np.flatnonzero(np.diff(desired, prepend=0) == delta)
            before, middle, after = [level[key] for level in levels[::delta]]
            for j, m in zip(changes, middle, strict=True):
                a = max(x for x in before if x < m)
                b = min(x for x in after if x > m)
                rx.append((q, int(desired[j]), int(j), a - roots[j], b - roots[j]))
    return {
        "graph": g,
        "meta": meta,
        "bits": bits,
        "data": data,
        "clock": clock,
        "lows": lows,
        "rx": rx,
    }
