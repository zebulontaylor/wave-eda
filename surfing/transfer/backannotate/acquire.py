"""Read a complete registered transient. Preserve clock, driver and D-pin timing."""

from hashlib import sha256

import numpy as np

from ..compiled import launch_groups
from ..compiled.samples import check, emit, graph_hash
from ..predict import load
from ..routed.signals import edges, events, payload_sha256, read_raw

# isort: split
from surfing.reference.measure import band
from surfing.registered_pvt import limits
from surfing.tile.measure import span


def sample(graph, folder, *, pulse_only=False):
    meta = load(folder / "meta.json")
    report = load(folder / "results.json")
    raw = folder / "trace.raw"
    if (
        meta["graph_sha256"] != graph_hash(graph)
        or sha256((folder / "run.sp").read_bytes()).hexdigest() != meta["deck_sha256"]
        or any(report[k] != meta[k] for k in meta if k != "pins")
        or payload_sha256(raw) != report["samples_sha256"]
    ):
        raise ValueError("different samples, deck, settings or graph")

    src = meta["source"]
    words, period = src["words"], src["period_ps"]
    check(graph, list(zip(words, meta["expected"], strict=True)))
    vdd = meta["supply_v"]
    t, v = read_raw(raw, src["stop_ps"])

    def half(name):
        return edges(t, v[name], vdd / 2)

    roots = np.array(half("clk")["rise_ps"])
    if not np.array_equal(roots, src["rise_ps"] + np.arange(len(words)) * period):
        raise ValueError("incorrect launch count or period")
    bits = np.array([emit.evaluate(graph, word)[0] for word in words]).T
    values = np.empty((*bits.shape, 2))
    clock = np.empty_like(values)
    low = np.empty_like(bits[:, :-1], dtype=float)
    times = np.array(t)
    groups = launch_groups(graph)
    if "input_bits" in graph and (
        meta["groups"] != groups
        or meta["tx_bits"] != [graph["input_bits"][ids[0]] for ids in groups]
    ):
        raise ValueError("transmitter group assignment differs from the graph")
    fast_id = {pair: ids[0] for ids in groups for pair in ids}
    for i in range(len(bits)):
        h = half(f"f{fast_id.get(i, i)}")
        clock[i] = np.stack((h["rise_ps"], h["fall_ps"]), axis=1) - roots[:, None]
        rails = (f"t{i}", f"n{i}")
        seq = events(rails, {pin: half(pin) for pin in rails})
        if [b for _, _, b in seq] != bits[i].tolist():
            raise ValueError(f"wrong count, value or order on pair {i}")
        values[i] = np.array([[a, a + w] for a, w, _ in seq]) - roots[:, None]
        # Even opposite rails need a joint return to zero.
        both = np.maximum(v[rails[0]], v[rails[1]])
        for j, (a, w, _) in enumerate(seq[:-1]):
            lo = times.searchsorted(a + w, side="right")
            hi = times.searchsorted(seq[j + 1][0])
            low[i, j] = both[lo:hi].min(initial=vdd / 2)

    inputs = []
    tx_windows = [[], []]
    for tx, ids in enumerate(groups):
        i = ids[0]
        h = half(f"pin_xtx{tx}_d")
        changes = np.flatnonzero(np.diff(bits[i])) + 1
        transitions = sorted(h["rise_ps"] + h["fall_ps"])
        inputs.extend(x - roots[j] for j, x in zip(changes, transitions, strict=True))
        # At each data transition look back at the previous TX return and
        # forward at this TX rise, both measured at the active 10% boundary.
        fast = edges(t, v[f"f{i}"], 0.1 * vdd)
        for j in changes:
            start = fast["rise_ps"][j]
            stop = fast["fall_ps"][j - 1]
            want, left, _ = band(
                t, v[f"pin_xtx{tx}_d"], (start + fast["fall_ps"][j]) / 2, vdd
            )
            old, _, right = band(
                t, v[f"pin_xtx{tx}_d"], (stop + fast["rise_ps"][j - 1]) / 2, vdd
            )
            if want != bits[i, j] or old != bits[i, j - 1]:
                raise ValueError("incorrect TX launch data")
            tx_windows[want].append([start - left, right - stop])
    rx = []
    capture = []
    for q, i in enumerate(graph["outputs"]):
        name = f"pin_xout{q}"
        capture.extend(half(name + "_clk")["rise_ps"] - roots)
        expected = bits[i] ^ graph["output_invert"][q]
        bands = [edges(t, v[name + "_d"], vdd * x) for x in (0.1, 0.5, 0.9)]
        for key, delta in (("rise_ps", 1), ("fall_ps", -1)):
            changes = np.flatnonzero(np.diff(expected, prepend=0) == delta)
            before, middle, after = [level[key] for level in bands[::delta]]
            for j, m in zip(changes, middle, strict=True):
                a = max(x for x in before if x < m)
                b = min(x for x in after if x > m)
                rx.append((q, int(expected[j]), int(j), a - roots[j], b - roots[j]))
    pins = folder / "pins.json"
    measured = {
        "graph": graph,
        "meta": report,
        "bits": bits,
        "data": values,
        "clock": clock,
        "lows": low,
        "rx": rx,
        "inputs": inputs,
        "tx_windows": tx_windows,
        "capture": capture,
    }
    if pulse_only:
        return measured
    if not pins.exists() or sha256(pins.read_bytes()).hexdigest() != report.get(
        "events_sha256"
    ):
        if not pins.exists():
            raise ValueError(
                "missing capture pin events, use diagnostic for aligned pulse pairs"
            )
        raise ValueError("different output pin events")
    slew = load(pins)["slew_ps"]

    def slopes(signal):
        return span(
            [
                x
                for q in range(len(graph["outputs"]))
                for x in slew[f"pin_xout{q}_{signal}"]
            ]
        )

    budget = limits.capture(
        meta["corner"], slopes("d"), slopes("clk"), period, meta["cycles"]
    )
    return {**measured, "budget": budget}
