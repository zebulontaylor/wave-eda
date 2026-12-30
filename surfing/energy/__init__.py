"""Rank leveled Folded or Weak graphs by TT supply energy per launch."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from math import fsum, isfinite
from pathlib import Path

from surfing.lower.prove import ARITY, validate

PROBES = Path(__file__).with_name("probes.json")
WEAK_PROBES = PROBES.with_name("weak_probes.json")
VDD = 1.8


def inventory(graph):
    """Count the actual pruned branches, including empty banks on full-length chains."""
    validate(graph)
    banks = Counter(n["level"] for n in graph["nodes"])
    pairs = len(graph["inputs"])
    doubles = sum(n//2 for n in Counter(graph.get("input_bits", [])).values())
    banks[0] = pairs - doubles
    chains = (max(2 * banks[0], max(banks.values())) + 63) // 64
    taps = len(banks) * chains
    # Each chain has two extra inverter pairs and four boundary loads.
    counts = Counter(n["op"] for n in graph["nodes"])
    counts.update(surf_tx=pairs-2*doubles, surf_tx2=doubles,
                  surf_rx=len(graph["outputs"]), surf_tap_240=taps,
                  spine=2*taps + 8*chains)
    for level, width in banks.items():
        # Banks split evenly. At most one pin separates the two group sizes.
        size, larger = divmod(width, chains)
        for n, groups in ((size, chains-larger), (size+1, larger)):
            slots = n if level else 2*n
            counts["branch"] += groups * ((slots+31)//32)
            counts["leaf"] += groups * ((slots+7)//8)
    return +counts, chains


def nominal_ff(counts, chains, terminals):
    """Switched wire fF per family in the schematic deck, excluding each 6 fF Q load."""
    # Only one data rail charges per launch. Final pairs use 3 fF instead of 1 fF.
    data = {k: counts[k] + 2*terminals.get(k, 0) for k in counts
            if k in ARITY or k in ("surf_tx", "surf_tx2")}
    if "surf_tx2" in data:
        data["surf_tx2"] *= 2
    return dict(data, spine=counts["spine"] - 4*chains, surf_tap_240=counts["surf_tap_240"],
                branch=25*.148128*counts["leaf"], leaf=10*.136233*sum(counts[k] for k in data))


def terminal_counts(graph):
    cells = graph["nodes"]
    ni = len(graph["inputs"])
    return Counter(cells[i-ni]["op"] for i in set(graph["outputs"]))


@lru_cache(maxsize=2)
def calibration(*, weak=False):
    """Pool cell launches. Remove charging of the nominal wires before replacing them."""
    raw = (WEAK_PROBES if weak else PROBES).read_bytes()
    logic = "weak.spice" if weak else "folded.spice"
    draws, samples, assist = Counter(), Counter(), Counter()
    records = json.loads(raw)
    models = records[0]["includes_sha256"]
    if logic not in models or any(row["includes_sha256"] != models for row in records):
        raise ValueError("probe files do not match the selected arithmetic library")
    for row in records:
        n = row["launches"]
        counts = row["counts"]
        selected = row.get("only", counts)
        for key, fj in row["sensor_fj"].items():
            family = key if key in counts else key.split("_")[0]
            if family not in counts:
                raise ValueError(f"unrecognized supply sensor {key}")
            if family not in selected:
                continue
            draws[family] += fj*n
            if key.endswith("_assist"):
                assist[family] += fj*n
        for key, ff in nominal_ff(counts, row["spines"], row["terminals"]).items():
            if key in selected:
                draws[key] -= ff * VDD**2 * n
        for key in selected:
            samples[key] += counts[key]*n
    cells = {key: draws[key]/n for key, n in samples.items()}
    boosts = {key: fj/samples[key] for key, fj in assist.items()}
    return cells, boosts, sha256(raw).hexdigest()


def estimate(graph, *, wire_ff=None, weak=False):
    """Estimate fJ per launch. A placement's switched wire fF replaces the nominal load."""
    counts, chains = inventory(graph)
    cells, boosts, digest = calibration(weak=weak)
    if wire_ff is None:
        wire_ff = fsum(nominal_ff(counts, chains, terminal_counts(graph)).values())
    if type(wire_ff) not in (int, float) or not isfinite(wire_ff) or wire_ff <= 0:
        raise ValueError("expected a positive finite switched wire capacitance")
    parts = Counter()
    for key, n in counts.items():
        group = ("relays" if key == "sbuf" else "logic" if key in ARITY else
                 key if key in ("surf_tx", "surf_tx2", "surf_rx") else "timing")
        parts[group] += n * (cells[key] - boosts.get(key, 0))
        parts["assist"] += n * boosts.get(key, 0)
    parts["wire"] = VDD**2 * wire_ff
    return dict(estimated_fj=round(fsum(parts.values()), 6),
                components_fj={k: round(v, 6) for k, v in parts.items()},
                wire_ff=wire_ff, spines=chains, counts=counts, model_sha256=digest)


def graph_score(graph, *, weak=False):
    """Minimize estimated fJ per launch, then depth and data gate count."""
    return estimate(graph, weak=weak)["estimated_fj"], graph["depth"], len(graph["nodes"])
