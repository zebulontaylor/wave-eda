"""Use active-rail wire capacitance and the preceding driver loads to transfer dot timing."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from ..model import groups, inputs, ridge, truth
from ..predict import digest, load, q_band
from ..study import prepare
from .probe import DOT, WORK, design
from .signals import stamps


def loads(d, bits):
    route = DOT.parent / d["annotation"]["route"]
    rc = load(route / "rc.json")
    return np.array(
        [[rc[f"{c}{i}"]["cap_ff"] for c in "nt"] for i in range(len(bits))]
    )[np.arange(len(bits))[:, None], bits]


def levels(graph):
    yield list(graph["inputs"])
    for j in range(1, graph["depth"] + 1):
        yield [n["id"] for n in graph["nodes"] if n["level"] == j]


def batch(op, ids, args, loads, classes, bits, data, fast, period, cap):
    x = inputs(args, ids, loads, bits, data, fast, period)
    pair, base, _ = x.features(op, classes)
    # Input load influences slew. Emphasize the latest operand when the
    # arguments are skewed and the gate must wait for every input.
    incoming = cap[args].transpose(0, 2, 1)
    rise = x.pulses[..., 0]
    active = np.exp(-abs(rise - base[..., 0, None]) / 20)
    source = (incoming * active).sum(-1) / active.sum(-1)
    extra = np.stack((cap[ids], source, incoming.mean(-1)), -1) / 4
    return [np.concatenate((a, extra), -1) for a in pair], base


@dataclass
class Calibration:
    prior: object
    correction: dict
    tx_adjust: np.ndarray
    tap_adjust: np.ndarray
    rx: np.ndarray
    nominal_ps: float
    source: dict

    def predict(self, d, probe, *, corrected):
        fast, tx, _, _ = probe
        graph, src = d["graph"], d["source"]
        bits = truth(graph, src["words"]).numpy()
        data = np.empty_like(fast)
        cap = loads(d, bits)
        scale = (
            np.median(fast[:, :, 0]) / self.nominal_ps if d["corner"] != "tt" else 1.0
        )
        clock = fast / scale
        sample = tx / scale
        if corrected:
            for ids, delta in zip(levels(graph), self.tap_adjust, strict=True):
                clock[ids] += delta
            sample += self.tx_adjust
        data[: len(tx)] = sample
        for op, ids, args, loads_, classes in groups(graph):
            features, base = batch(
                op,
                ids,
                args,
                loads_,
                classes,
                bits,
                data,
                clock,
                src["period_ps"] / scale,
                cap,
            )
            for k, a in enumerate(features):
                delay = a[..., :-3] @ self.prior.coeff[op][k]
                if corrected:
                    delay += a @ self.correction[op][k]
                data[ids, :, k] = base[..., k] + delay
        data *= scale
        rx = self.rx if corrected else self.prior.rx
        window = q_band(bits, data, src["period_ps"], graph["outputs"], rx * scale)
        return (
            data,
            clock * scale,
            {
                "scale": round(scale, 6),
                "q_ps": window,
                "edges_fs_sha256": digest(data),
                "min_width_ps": round(float((data[..., 1] - data[..., 0]).min()), 3),
                "min_gap_ps": round(
                    float((src["period_ps"] + data[:, 1:, 0] - data[:, :-1, 1]).min()),
                    3,
                ),
            },
        )


def fit(*, use_loads=True):
    _, _, prior, _, _ = prepare(6)
    case = "dot720_coupled"
    d = design(case)
    fast, data, rx, source = stamps(d, DOT.parents[1] / "compact_rc" / case, False)
    probe, tx, _, psource = stamps(d, WORK / case, True)
    graph, src = d["graph"], d["source"]
    bits = truth(graph, src["words"]).numpy()
    cap = loads(d, bits)
    chunks = defaultdict(list)
    for op, ids, args, loads_, classes in groups(graph):
        features, base = batch(
            op, ids, args, loads_, classes, bits, data, fast, src["period_ps"], cap
        )
        if not use_loads:
            for a in features:
                a[..., -3:] = 0
        chunks[op].append((*features, data[ids] - base))
    correction = {}
    for op, chunks_op in chunks.items():
        arrays = [
            np.concatenate(z).reshape(-1, z[0].shape[-1])
            for z in zip(*chunks_op, strict=True)
        ]
        correction[op] = [
            ridge(a, arrays[-1][:, k] - a[:, :-3] @ prior.coeff[op][k])
            for k, a in enumerate(arrays[:2])
        ]
    delays = [[], []]
    for i, j, a, b in rx:
        delays[bits[i, j]].append(np.array([a, b]) - data[i, j, 0])
    return Calibration(
        prior,
        correction,
        np.median(data[: len(tx)] - tx, axis=(0, 1)),
        np.array(
            [np.median(fast[ids] - probe[ids], axis=(0, 1)) for ids in levels(graph)]
        ),
        np.array([np.median(seq, axis=0) for seq in delays]),
        float(np.median(probe[:, :, 0])),
        {"full": source, "probe": psource},
    )
