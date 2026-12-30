"""Pool timing by level, transition and cell. Never fit an individual bit."""

from collections import defaultdict
from hashlib import sha256

import numpy as np

from ..compiled import LIBRARY, banks, degrees
from ..compiled.samples import emit, graph_hash
from ..compiled.samples import physical_words as expand
from ..compiled.screen import Screen
from ..model import previous
from ..routed.portable import encode
from .profile import profile


def identity(meta):
    return {
        **{
            k: meta[k]
            for k in (
                "graph_sha256",
                "corner",
                "supply_v",
                "profile",
                "annotation",
                "cycles",
                "data_offset_ps",
                "step_ps",
            )
        },
        **{k: meta["source"][k] for k in ("period_ps", "high_ps", "rise_ps")},
        "library_sha256": sha256(LIBRARY.read_bytes()).hexdigest(),
    }


def labels(graph):
    return np.array(
        ["tx"] * len(graph["inputs"]) + [node["op"] for node in graph["nodes"]]
    )


def physical_words(graph, words):
    """Expand repeated transmitter pairs before calling the pulse engine."""
    inputs = emit.launch_ids(graph)
    if any(type(w) is not int or not 0 <= w < 1 << (inputs[-1] + 1) for w in words):
        raise ValueError("input outside the graph launch width")
    return expand(graph, words)


def classes(graph):
    """Partition each level by cell and number of downstream loads."""
    fan = degrees(graph)
    cell = labels(graph)
    for level, ids in enumerate(banks(graph)[1:], 1):
        groups = defaultdict(list)
        for i in ids:
            groups[str(cell[i]), fan[i]].append(i)
        yield level, groups


def refine(graph, calibration, data, words):
    """Fit each stage against the edges produced by the preceding fitted stages."""
    model = restore(graph, calibration)
    model.adjust[:] = 0
    pools = []
    for level, groups in classes(graph):
        _, prediction, _, _ = model.replay(physical_words(graph, words), "cpu")
        for (op, fanout), ids in sorted(groups.items()):
            members = ids
            if len(members) < 4:
                members = [
                    i
                    for (kind, _), nodes in groups.items()
                    if kind == op
                    for i in nodes
                ]
            if len(members) < 4:
                continue
            shift = np.median(data[members] - prediction[members], axis=(0, 1))
            model.adjust[ids] = shift
            pools.append([level, op, fanout, len(members), shift])
    return pools


def fit(row, *, pooled=False):
    """Calibrate only on a full registered transient of the reference graph."""
    g, m = row["graph"], row["meta"]
    timing, spans = profile(row)
    words = m["source"]["words"]
    period = m["source"]["period_ps"]
    model = Screen(g, m["corner"], period)
    data, bits, clock = row["data"], row["bits"], row["clock"]
    # Preserve the pruned clock tree's predicted skew within each stage.
    shifts, adjust = [], []
    _, teacher, _, _ = model.replay(physical_words(g, words), "cpu", row)
    for ids in banks(g):
        pulses = np.stack((clock[ids, 0], np.median(clock[ids, 1:], axis=1)), axis=1)
        shifts.append(np.median(pulses - model.clock[ids], axis=0))
        adjust.append(np.median(data[ids] - teacher[ids], axis=(0, 1)))
    adjust[0] = np.zeros(2)

    tx = bits[: model.size]
    state = previous(tx, 2) * 2 + tx
    delta = (data - clock)[: model.size]
    drivers = []
    for code in range(6):
        # An unexercised history falls back to the pooled current polarity.
        seen = state == code
        if not seen.any():
            seen = tx == code % 2
        drivers.append(
            np.median(delta[seen], axis=0)
            if seen.any()
            else np.median(model.tx[:, code], axis=0)
        )

    receivers = []
    for polarity in range(2):
        samples = [
            np.array([a, z]) - data[model.outputs[q], j, 0]
            for q, b, j, a, z in row["rx"]
            if b == polarity
        ]
        receivers.append(
            np.median(samples, axis=0) if samples else model.rx[0, polarity]
        )

    low = np.clip(row["lows"] / (m["supply_v"] / 2), 1e-5, 0.99999)
    tau = -(period + data[:, 1:, 0] - data[:, :-1, 1]) / np.log(low)
    cell = labels(g)
    reset = {op: max(1.0, float(np.max(tau[cell == op]))) for op in sorted(set(cell))}
    calibration = {
        "settings": identity(m),
        "timing": timing,
        "observed": spans,
        "budget_ps": row["budget"],
        "launch": m["launch"],
        "min_tx_ps": [np.min(x, axis=0) if x else None for x in row["tx_windows"]],
        "samples_sha256": m["samples_sha256"],
        "deck_sha256": m["deck_sha256"],
        "calibration_words_sha256": sha256(encode(words)).hexdigest(),
        "verdict": m["verdict"],
        "errors": m["errors"],
        "clock_shift_ps": shifts,
        "gate_shift_ps": adjust,
        "tx_ps": drivers,
        "rx_ps": receivers,
        "reset_tau_ps": reset,
    }
    if pooled:
        calibration["pool_shift_ps"] = refine(g, calibration, data, words)
    return calibration


def restore(graph, calibration):
    s = calibration["settings"]
    if (
        s["graph_sha256"] != graph_hash(graph)
        or s["library_sha256"] != sha256(LIBRARY.read_bytes()).hexdigest()
    ):
        raise ValueError("different lowered graph or calibrated library")
    model = Screen(graph, s["corner"], s["period_ps"])
    for ids, shift, offset in zip(
        banks(graph),
        calibration["clock_shift_ps"],
        calibration["gate_shift_ps"],
        strict=True,
    ):
        model.clock[ids] += np.array(shift)
        model.adjust[ids] = np.array(offset)
    model.tx[:] = calibration["tx_ps"]
    model.rx[:] = calibration["rx_ps"]
    model.tau[:] = [calibration["reset_tau_ps"][op] for op in labels(graph)]
    if "pool_shift_ps" in calibration:
        model.adjust[:] = 0
        groups = dict(classes(graph))
        for level, op, fanout, count, offset in calibration["pool_shift_ps"]:
            if count < 4:
                raise ValueError("fitted cell class needs at least four physical gates")
            model.adjust[groups[level][op, fanout]] = offset
    if "wire" in calibration:
        wire = calibration["wire"]
        model.change[:] = wire["cap_ff"]
        model.clock += np.array(wire["clock_ps"])[:, None, :]
        if "leaf_edges_ps" in wire:
            model.clock[:] = wire["leaf_edges_ps"]
        model.rx += np.array(wire["rx_ps"])[:, None, None]
        model.tau *= 1 + model.change.max(1) / 18
    return model
