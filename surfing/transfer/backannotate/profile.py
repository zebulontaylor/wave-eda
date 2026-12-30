"""Reduce measured waveforms to one pulse and assist per level for event simulation."""

import numpy as np

from ..compiled import banks


def spread(values):
    return [
        round(float(x), 3) for x in (np.min(values), np.median(values), np.max(values))
    ]


def project(previous, assist, pulse, period):
    """Choose the closest representable assist after rounding data to integer ps."""
    u, v = previous
    a, b = assist
    r, f = pulse
    if not u < r < v or not 1 < f - r < period - 1:
        raise ValueError("no isolated window for these median data edges")
    # A positive rise delay requires overlap before and after r.
    # Keeping f less than one period after the start avoids fall cancellation.
    a = max(v - period + 1, f - period + 1, min(a, r - 1))
    b = max(r + 1, min(b, f - 1, u + period - 1, a + period - 1))
    start, stop = max(a, u), min(b, v)
    if not (0 < r - start < stop - start and 0 < f - stop < period - (stop - start)):
        raise ValueError("no inertial representation of this pulse")
    return [a, b]


def profile(row, *, source=None, capture_offset_ps=0):
    meta = row["meta"]
    period = meta["source"]["period_ps"]
    latency = meta["cycles"]
    if not 0 <= capture_offset_ps < period:
        raise ValueError("capture offset must be within one period")
    root = latency * period + capture_offset_ps
    mode = meta["annotation"]["mode"]
    stages, spans = [], []
    previous = None
    for ids in banks(row["graph"]):
        observed = {}
        for name, x in (("pulse", row["data"][ids]), ("assist", row["clock"][ids])):
            observed[name + "_rise_ps"] = spread(x[..., 0])
            observed[name + "_fall_ps"] = spread(x[..., 1])
            observed[name + "_width_ps"] = spread(x[..., 1] - x[..., 0])

        def center(kind, observed=observed):
            return [
                round(observed[f"{kind}_{edge}_ps"][1]) for edge in ("rise", "fall")
            ]

        pulse = center("pulse")
        if spans:
            assist = project(previous, center("assist"), pulse, period)
            stages.append({"assist_ps": assist, "pulse_ps": pulse})
        else:
            tx = pulse
        spans.append(observed)
        previous = pulse
    measured_input = round(np.median(row["inputs"]))
    input_ps = max(1, tx[1] - period + 1, measured_input)
    receiver = [x[-1] for x in row["rx"]]
    read = round(np.median(receiver))
    graph = row["graph"]
    level_for = {node["id"]: node["level"] for node in graph["nodes"]}
    outputs = [level_for[i] for i in graph["outputs"]]
    by_bit = None
    if min(outputs) < graph["depth"]:
        # The same receiver cell is used at every level. Pool its delay,
        # then reference the output pulse of each bit's own capture level.
        wait = round(
            np.median(
                [
                    end - row["data"][graph["outputs"][q], j, 0]
                    for q, _, j, _, end in row["rx"]
                ]
            )
        )
        by_bit = [stages[level - 1]["pulse_ps"][0] + wait for level in outputs]
        read = max(by_bit)
        if wait <= 0 or min(by_bit) + period <= root:
            raise ValueError("early receiver overwrites a previous wave")
    if not (
        0 < input_ps < tx[0] < period
        and previous[0] < read < root < read + period
    ):
        raise ValueError("capture or launch outside the event model")
    result = {
        "graph_sha256": meta["graph_sha256"],
        "source": source
        or f"ngspice {meta['corner'].upper()} {mode} {period} ps, phase {meta['data_offset_ps']} ps, electrical {meta['verdict']}. Median data and projected assist, samples {meta['samples_sha256'][:16]}.",
        "period_ps": period,
        "latency": latency,
        "input_ps": input_ps,
        "tx_ps": tx,
        "receiver_ps": read,
        "levels": stages,
    }
    if by_bit is not None:
        result["receiver_ps_by_bit"] = by_bit
    if capture_offset_ps:
        result["capture_offset_ps"] = capture_offset_ps
    if input_ps != measured_input:
        result["source"] += (
            f" TX input measured at {measured_input} ps, modeled at +{input_ps} ps."
            " Preload timing requires a separate input check."
        )
    evidence = {
        "input_ps": spread(row["inputs"]),
        "capture_clock_ps": spread(row["capture"]),
        "receiver_settled_ps": spread(receiver),
        "levels": spans,
    }
    return result, evidence
