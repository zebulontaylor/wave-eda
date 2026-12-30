"""Build data, assist and capture times from a loaded transmitter-to-tap chain."""

import json
from math import isfinite
from pathlib import Path
from statistics import fmean


PHYSICAL = Path(__file__).resolve().parents[2] / "wave-physical/surfing"
CHAIN = PHYSICAL / "pulses/results.json"
SIZING = PHYSICAL / "pulses/sizing.json"
WIDTHS = PHYSICAL / "pulses/widths.json"
PROFILES = {"short": CHAIN, "tapered": SIZING, "faster": SIZING, "repair": WIDTHS}
BOUNDARY = PHYSICAL / "io/results.json"


def schedule(graph, chain, io, words, *, period_ps=None, capture_cycles=2, phase_ps=0):
    """Retain measured pulse insertions, optionally change launch spacing only."""
    if "rejected" in chain:
        raise ValueError(f"invalid timing source: {chain['rejected']}")
    period = chain["period_ps"] if period_ps is None else period_ps
    if not 0 < period < float("inf") or not isfinite(phase_ps) or capture_cycles < 1:
        raise ValueError("invalid capture schedule")
    n = graph["depth"] + 1
    roots, taps, events, tx, delays = [], [], [], [], []
    reset = {}
    for i, (root, tap, leaf) in enumerate(zip(chain["root_ps"], chain["pulses"],
                                               chain["leaves"], strict=True)):
        if any(len(row[key]) < n for row in (tap, leaf) for key in ("rise_ps", "width_ps")):
            raise ValueError(f"need transmitter and {n-1} logic timing taps")
        shift = chain["root_ps"][0] + i * period - root
        for label, row in (("tap", tap), ("leaf", leaf)):
            for j in range(n):
                rise = row["rise_ps"][j] + shift
                width = row["width_ps"][j]
                if (not isfinite(rise) or not 0 < width < period
                        or rise <= reset.get((label, j), -float("inf"))):
                    raise ValueError(f"invalid timing pulse at {label} {j} launch {i}")
                reset[label, j] = rise + width
        if any(leaf["rise_ps"][j] <= tap["rise_ps"][j] for j in range(n)):
            raise ValueError("timing leaf must follow its tap")
        roots.append(root + shift)
        taps.append([t + shift for t in tap["rise_ps"][:n]])
        delays.append([t - b for t, b in zip(leaf["rise_ps"][:n], tap["rise_ps"][:n])])
        tx.append(leaf["rise_ps"][0] + shift + io["tx_delay_ps"])
        events.append(dict(rise_ps=[t + shift for t in leaf["rise_ps"][1:n]],
                           width_ps=leaf["width_ps"][1:n]))
    if not events:
        raise ValueError("empty timing chain")
    inputs = [dict(word=w, rise_ps=tx[min(i, len(tx)-1)] + max(0, i+1-len(tx)) * period,
                   width_ps=io["tx_width_ps"]) for i, w in enumerate(words)]
    timing = dict(corner=chain["corner"], period_ps=period, pulses=events, root_ps=roots,
                  backbone_ps=taps, measured_period_ps=chain["period_ps"],
                  tree_ps=dict(tx_ps=fmean(d[0] for d in delays),
                               gate_ps=fmean(x for d in delays for x in d[1:])),
                  tx_delay_ps=io["tx_delay_ps"])
    rx = {k: io[k] for k in ("min_width_ps", "min_gap_ps", "max_settle_ps", "min_contamination_ps")}
    rx["capture_ps"] = roots[0] + capture_cycles * period + phase_ps
    return timing, inputs, rx


def measured(profile, corner):
    source = PROFILES[profile].read_bytes()
    records = json.loads(source)
    bank = records["regular"]["1.15"] if profile == "repair" else records[profile]
    return source, bank[corner]


def nominal(graph, corner, words, *, profile="short", **kwargs):
    _, chain = measured(profile, corner)
    io = json.loads(BOUNDARY.read_bytes())["envelope"][corner]
    return schedule(graph, chain, io, words, **kwargs)
