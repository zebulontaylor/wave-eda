"""Read the routed drivers and the reduced timing-and-TX probe using the same thresholds."""

import re
from hashlib import sha256

import numpy as np

from ..model import truth
from ..predict import load
from .probe import reduce

# Loading inset.samples exposes the sibling physical package.
# isort: split
from surfing.tile.trace import edges, events, payload_sha256, read_raw


def stamps(design, folder, probe):
    d = reduce(design) if probe else design
    if (folder / "run.sp").read_text() != d["deck"]:
        raise ValueError(f"stale deck in {folder}")
    if any((folder / key).read_text() != text for key, text in d["cell_files"].items()):
        raise ValueError(f"stale cell in {folder}")
    raw = folder / "trace.raw"
    sample_hash = payload_sha256(raw)
    if not probe and sample_hash != load(folder / "results.json")["samples_sha256"]:
        raise ValueError(f"mismatched raw data in {folder}")
    src, g = d["source"], d["graph"]
    t, v = read_raw(raw, src["stop_ps"])
    half = d["supply_v"] / 2
    roots = np.array(edges(t, v["clk"], half)["rise_ps"])
    bits = truth(g, src["words"]).numpy()
    if not np.array_equal(
        roots, src["rise_ps"] + np.arange(len(src["words"])) * src["period_ps"]
    ):
        raise ValueError("unexpected root sequence")
    fast = np.empty((*bits.shape, 2))
    size = len(g["inputs"])
    data = np.empty((size if probe else len(bits), bits.shape[1], 2))
    tx = {i: f"f{group[0]}" for group in d["groups"] for i in group}
    weak = set()
    for i in range(len(bits)):
        name = tx.get(i, f"f{i}")
        f = edges(t, v[name], half)
        if min(f["peak_v"]) < 0.9 * d["supply_v"]:
            weak.add(name)
        fast[i] = np.array([f["rise_ps"], f["fall_ps"]]).T - roots[:, None]
        if i >= len(data):
            continue
        names = [f"t{i}", f"n{i}"]
        seq = events(names, {p: edges(t, v[p], half) for p in names})
        if [x[2] for x in seq] != bits[i].tolist():
            raise ValueError(f"missing or wrong pulse on pair {i} in {folder}")
        data[i] = np.array([[a, a + w] for a, w, _ in seq]) - roots[:, None]
    rx = []
    unmatched = {}
    if not probe:
        for pin, i in zip(d["pins"]["q"], g["outputs"], strict=True):
            levels = [edges(t, v[pin], d["supply_v"] * a) for a in (0.1, 0.5, 0.9)]
            for key, direction in (("rise_ps", 1), ("fall_ps", -1)):
                changes = np.flatnonzero(np.diff(bits[i], prepend=0) == direction)
                earlier, middle, later = [r[key] for r in levels[::direction]]
                # Coupling can add a 10% excursion before any useful data.
                # Associate a complete transition around each 50% crossing.
                for j, half_ps in zip(changes, middle, strict=True):
                    a = max(t for t in earlier if t < half_ps)
                    b = min(t for t in later if t > half_ps)
                    earlier.remove(a)
                    later.remove(b)
                    rx.append((i, j, a - roots[j], b - roots[j]))
                if earlier or later:
                    unmatched[f"{pin}_{key}"] = sorted(earlier + later)
    log = (folder / "run.log").read_text()
    seconds = float(re.search(r"Total analysis time .seconds. = ([0-9.]+)", log)[1])
    provenance = {
        "samples_sha256": sample_hash,
        "deck_sha256": sha256(d["deck"].encode()).hexdigest(),
        "analysis_seconds": seconds,
    }
    if unmatched:
        provenance["unmatched_q_edges_ps"] = unmatched
    provenance["weak_leaves"] = len(weak)
    return fast, data, rx, provenance
