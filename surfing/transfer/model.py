"""Learn causal edge delays from one six-launch tile and the isolated gate sweep."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from ..inset.model import ARITY, groups, observed, transmitters, truth


def previous(x, default, xp=np):
    return xp.concatenate((xp.full_like(x[:, :1], default), x[:, :-1]), axis=1)


def one_hot(x, count, xp=np):
    return xp.moveaxis(xp.eye(count)[x], -1, 0)


def conducting(op, pins, rise, fall, xp=np):
    """First conducting branch to turn on and last branch to turn off."""
    if op == "sand":
        both = pins.all(-1)
        return (
            xp.where(
                both, xp.amax(rise, -1), xp.amin(xp.where(pins != 0, xp.inf, rise), -1)
            ),
            xp.where(
                both, xp.amin(fall, -1), xp.amax(xp.where(pins != 0, -xp.inf, fall), -1)
            ),
        )
    if op == "smaj":
        majority = pins.sum(-1) >= 2
        same = pins == majority[..., None]
        return (
            xp.sort(xp.where(same, rise, xp.inf), axis=-1)[..., 1],
            xp.sort(xp.where(same, fall, -xp.inf), axis=-1)[..., -2],
        )
    return xp.amax(rise, -1), xp.amin(fall, -1)


@dataclass
class Samples:
    pins: np.ndarray
    pulses: np.ndarray
    assist: np.ndarray
    loads: np.ndarray
    period: int
    isolated: bool = False

    def features(self, op, classes, xp=np):
        """Use [gate, launch] for scalar features. Times are ps from each root."""
        rise, fall = self.pulses[..., 0], self.pulses[..., 1]
        start, stop = self.assist[..., 0], self.assist[..., 1]
        enable, off = conducting(op, self.pins, rise, fall, xp)
        phase = (enable - start) / 50
        tail = (off - stop) / 50
        left = stop - enable
        free = (
            self.period
            + xp.minimum(xp.amin(rise, -1), start)
            - previous(xp.maximum(xp.amax(fall, -1), stop), -1000, xp)
        )
        n = ARITY[op]
        state = (self.pins * (1 << xp.arange(n))).sum(-1)
        old = previous(state, -1, xp)
        cur = one_hot(state, 2**n, xp)
        repeat = state == old
        ones = xp.ones_like(phase)
        if self.isolated:
            load = xp.zeros((classes, *phase.shape))
            capacitance = (self.loads[:, None] - 6) / 5 * ones
        else:
            load = one_hot(self.loads[:, None], classes, xp) * ones
            capacitance = ones * 0
        # Fit separate offsets for ideal ramps and for gate inputs with Miller loading.
        common = [ones, *cur, *load, capacitance, ones * self.isolated]
        early = xp.minimum(phase, 0)
        late = xp.maximum(phase, 0)
        weak = xp.maximum(100 - left, 0) / 50
        pre = xp.maximum(120 - free, 0) / 50
        first = [
            *common,
            early,
            late,
            xp.maximum(late - 1, 0),
            xp.minimum(early + 1, 0),
            weak,
            weak**2,
            pre,
            pre * repeat,
            old < 0,
            repeat,
            repeat * early,
            early * capacitance,
            late * capacitance,
            weak * capacitance,
            *(cur * early),
            *(cur * late),
            *(cur * 0.25 * repeat),
        ]
        # The PMOS can begin recharging at assist fall. A conducting stack
        # delays the end of the pulse even when the assist has already ended.
        delay = xp.maximum(tail, 0)
        last = [
            *common,
            xp.minimum(tail, 0),
            delay,
            xp.maximum(tail - 1, 0),
            *(cur * delay),
            *(load * delay),
            weak,
            weak**2,
            early,
            xp.maximum((120 - (off - enable)) / 50, 0),
            xp.maximum((xp.amax(rise, -1) - stop + 70) / 50, 0),
        ]
        for k in range(n):
            skew = xp.clip((rise[..., k] - enable) / 50, -2, 2)
            trail = xp.clip((fall[..., k] - off) / 50, -2, 2)
            same = self.pins[..., k] == previous(self.pins[..., k], -1, xp)
            first.extend(
                [
                    same,
                    same * early,
                    same * late,
                    same * skew,
                    skew,
                    abs(skew),
                    xp.tanh(2 * skew),
                    *(cur * skew),
                ]
            )
            last.extend([trail, abs(trail), xp.tanh(2 * trail), *(cur * trail)])
        if op == "sxor3":
            # On a parity stack the bottom two inputs select which internal
            # node connects to ground before the top device conducts.
            branch = self.pins[..., 1] ^ self.pins[..., 2]
            match = branch == previous(branch, -1, xp)
            first.extend(
                [
                    match,
                    match * early,
                    match * late,
                    match * xp.clip((rise[..., 2] - enable) / 50, -2, 2),
                ]
            )
        return (
            (xp.stack(first, -1), xp.stack(last, -1)),
            xp.stack((enable, stop), -1),
            left,
        )


def isolated(op, table):
    seqs = defaultdict(list)
    for r in table["observations"]:
        if r["op"] == op:
            seqs[r["load_ff"], r["trial_id"]].append(r)
    batches = list(seqs.values())

    def column(name):
        return np.array([[row[name] for row in seq] for seq in batches])

    assist = column("fast_ps")
    root = assist[:, :, :1]
    x = Samples(
        (column("word")[:, :, None] >> np.arange(ARITY[op])) & 1,
        column("args_ps") - root[..., None],
        assist - root,
        column("load_ff")[:, 0],
        table["period_ps"],
        True,
    )
    out = np.array([[row["out_ps"] or (0, 0) for row in seq] for seq in batches]) - root
    return x, out, column("valid")


def inputs(args, ids, load, bits, data, fast, period):
    return Samples(
        bits[args].transpose(0, 2, 1),
        data[args].transpose(0, 2, 1, 3),
        fast[ids],
        np.array(load),
        period,
    )


def ridge(x, y):
    penalty = np.eye(x.shape[1])
    penalty[0, 0] = 0
    return np.linalg.solve(x.T @ x + penalty, x.T @ y)


@dataclass
class Model:
    coeff: dict
    tx: np.ndarray
    rx: np.ndarray
    floors: dict

    def replay(self, graph, fast, words, period, shift=None):
        bits = truth(graph, words).numpy()
        data = np.zeros((*bits.shape, 2))
        risk = np.full(bits.shape, np.inf)
        fast = fast[:, np.minimum(np.arange(len(words)), fast.shape[1] - 1)]
        count = len(graph["inputs"])
        kind = previous(bits[:count], 2) * 2 + bits[:count]
        data[:count] = fast[:count] + self.tx[np.arange(count)[:, None] % 4, kind]
        for op, ids, args, loads, classes in groups(graph):
            x = inputs(args, ids, loads, bits, data, fast, period)
            features, base, left = x.features(op, classes)
            delay = np.stack(
                [a @ b for a, b in zip(features, self.coeff[op], strict=True)], -1
            )
            if shift is not None:
                delay[..., 0] += shift[ids, None]
            data[ids] = base + delay
            # A late outgoing edge can lose drive before reaching full swing.
            # Check the remaining assist time against this cell's calibration.
            risk[ids] = left - delay[..., 0] - self.floors.get(op, 0)
        return bits, data, risk


def fit(graph, train, cells, count):
    if (
        train["profile"] != cells["profile"]
        or cells["holdout"]
        or cells["corner"] != "tt"
        or cells["period_ps"] != train["period_ps"]
        or any(
            train["includes_sha256"][k] != v
            for k, v in cells["includes_sha256"].items()
        )
    ):
        raise ValueError("expected TT training cells")
    fast, data, _ = observed(graph, train)
    bits = truth(graph, train["words"][:count]).numpy()
    data = data[:, :count].numpy()
    fast = fast[:, :count].numpy()
    if (data < 0).any():
        raise ValueError("cannot fit missing pulses")
    rows = defaultdict(list)
    for op, ids, args, loads, classes in groups(graph):
        x = inputs(args, ids, loads, bits, data, fast, train["period_ps"])
        features, base, _ = x.features(op, classes)
        rows[op].append((*features, data[ids] - base))
    coeff = {}
    for op, batches in rows.items():
        connected = [np.concatenate(items) for items in zip(*batches, strict=True)]
        x, y, valid = isolated(op, cells)
        features, base, _ = x.features(op, classes)
        weight = np.sqrt(0.25 * connected[-1][..., 0].size / valid.sum())
        design = [
            np.concatenate((a.reshape(-1, a.shape[-1]), b[valid] * weight))
            for a, b in zip(connected, (*features, y - base), strict=True)
        ]
        coeff[op] = tuple(ridge(design[k], design[2][:, k]) for k in (0, 1))
    # Changing Q has one of two slew-dependent paths through the latch.
    delays = [[], []]
    for i, j, a, b in train["rx_fs"]:
        if j < count:
            delays[bits[i, j]].append(np.array([a, b]) / 1000 - data[i, j, 0])
    rx = np.stack([np.median(group, axis=0) for group in delays])
    model = Model(coeff, transmitters(graph, train, count).numpy(), rx, {})
    _, _, left = model.replay(graph, fast, train["words"][:count], train["period_ps"])
    for op in coeff:
        ids = [n["id"] for n in graph["nodes"] if n["op"] == op]
        model.floors[op] = left[ids].min()
    return model
