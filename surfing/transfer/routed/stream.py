"""Predict arbitrary routed TX2 tile streams from a fixed six-launch calibration."""

import json
from argparse import ArgumentParser
from dataclasses import dataclass, replace
from hashlib import sha256

import numpy as np
import torch

from ...inset.model import groups, truth
from ...native import digest as word_digest
from ..metrics import errors
from ..model import previous
from ..predict import digest, guarded, load
from .forecast import HERE, full_folder, observed_q
from .holdout import gap, waveform_stats, worst
from .model import batch, fit, loads
from .probe import trial
from .signals import stamps

# isort: split
from surfing.compact_rc.holdout import replace_vectors

REFERENCES = {
    "tile680": ("tile680_coupled", 1950),
    "guide640": ("guide640_coupled", 1920),
    "tile650": ("tile650_coupled", 1950),
}
MODES = ("heldout", "directed", "complement")


def conditional(values, state, classes):
    """Estimate pin delays by observed state and use the pin median elsewhere."""
    estimates = np.empty((len(values), classes, values.shape[-1]))
    for i, rows in enumerate(values):
        estimates[i] = np.median(rows, axis=0)
        for s in np.unique(state[i]):
            estimates[i, s] = np.median(rows[state[i] == s], axis=0)
    return estimates


def delay(prior, correction, op, features):
    return np.stack(
        [
            a[..., :-3] @ prior[op][k] + a @ correction[op][k]
            for k, a in enumerate(features)
        ],
        -1,
    )


@dataclass
class Stream:
    circuit: dict
    source: str
    prior: dict
    correction: dict
    cap_ff: np.ndarray
    clock: np.ndarray
    transmitter: np.ndarray
    receiver: np.ndarray
    adjustment: np.ndarray
    tau: np.ndarray
    read: int

    def capacitance(self, bits):
        return self.cap_ff[np.arange(len(bits))[:, None], bits]

    def starts(self, bits):
        fast = self.clock[:, np.minimum(np.arange(bits.shape[1]), 1)]
        tx = bits[: len(self.transmitter)]
        states = previous(tx, 2) * 2 + tx
        launch = fast[: len(tx)] + self.transmitter[np.arange(len(tx))[:, None], states]
        return fast, launch

    def replay(self, words):
        d = self.circuit
        if len(words) < 2 or any(
            type(w) is not int or not 0 <= w < 2**64 for w in words
        ):
            raise ValueError("need two or more unsigned 64-bit words")
        bits = truth(d["graph"], words).numpy()
        fast, tx = self.starts(bits)
        data = np.empty_like(fast)
        data[: len(tx)] = tx
        cap = self.capacitance(bits)
        # Keep every preceding launch visible when grouping gates.
        step = max(1, 131072 // len(words))
        for op, nodes, pins, loads_, classes in groups(d["graph"]):
            for start in range(0, len(nodes), step):
                s = slice(start, start + step)
                ids = nodes[s]
                x, base = batch(
                    op,
                    ids,
                    pins[s],
                    loads_[s],
                    classes,
                    bits,
                    data,
                    fast,
                    d["source"]["period_ps"],
                    cap,
                )
                data[ids] = (
                    base
                    + delay(self.prior, self.correction, op, x)
                    + self.adjustment[np.array(ids)[:, None], bits[ids]]
                )
        return bits, data

    def assess(self, words, bits, data):
        d = self.circuit
        g = d["graph"]
        outputs = np.array(g["outputs"])
        b = bits[outputs]
        changed = b != previous(b, 0)
        transitions = (
            data[outputs, :, 0, None]
            + self.receiver[np.arange(len(outputs))[:, None], b]
        )
        period = d["source"]["period_ps"]
        setup = np.where(changed, transitions[..., 1], -np.inf)
        hold = np.where(changed[:, 1:], period + transitions[:, 1:, 0], np.inf)
        l, j = np.unravel_index(setup.argmax(), setup.shape)
        h, k = np.unravel_index(hold.argmin(), hold.shape)
        endpoints = [setup[l, j], hold[h, k]]
        window = [round(float(t), 3) if np.isfinite(t) else None for t in endpoints]
        has_read = None not in window
        gaps = gap(d, data)
        cap = self.capacitance(bits)
        # Scale the most conservative measured decay constant for each driver.
        tau = self.tau[:, None] * (cap[:, :-1] + 10)
        residual = 0.5 * d["supply_v"] * np.exp(-gaps / tau)
        reset = worst(residual, bits)
        width = data[..., 1] - data[..., 0]
        warnings = {
            "reset": int((residual >= 0.1 * d["supply_v"]).sum()),
            "storage": int(
                (setup > self.read - 20).sum() + (hold < self.read + 20).sum()
            ),
            "overlap": int((gaps <= 0).sum()),
            "invalid_width": int((width <= 0).sum()),
        }
        return {
            "launches": len(words),
            "word_sha256": word_digest(words),
            "edges_fs_sha256": digest(data),
            "reference_sha256": self.source,
            "q_ps": window,
            "read_ps": self.read,
            "settle": [int(outputs[l]), int(j)] if window[0] is not None else None,
            "next_change": [int(outputs[h]), int(k + 1)]
            if window[1] is not None
            else None,
            "q_guard": has_read and bool(guarded(endpoints, self.read)),
            "min_width_ps": round(float(width.min()), 3),
            "min_gap_ps": round(float(gaps.min()), 3),
            "reset": reset,
            "warnings": warnings,
            "prediction": "fail"
            if any(warnings.values())
            else "pass"
            if has_read
            else "unknown",
        }


def train(name):
    reference, read = REFERENCES[name]
    d = trial("cut2_guide" if name == "guide640" else "cut2_tx2", int(name[-3:]))
    full = full_folder(reference)
    model = fit()
    count = len(d["graph"]["inputs"]) + len(d["graph"]["nodes"])
    cap_ff = loads(d, np.tile(np.arange(2), (count, 1)))
    return fit_stream(d, full, read, model.prior.coeff, model.correction, cap_ff)


def fit_stream(d, full, read, prior, correction, cap_ff):
    """Calibrate one measured route with a shared TT fit and its own rail loads."""
    clock, data, rx, source = stamps(d, full, False)
    g, src = d["graph"], d["source"]
    bits = truth(g, src["words"]).numpy()
    cap = cap_ff[np.arange(len(bits))[:, None], bits]
    size = len(g["inputs"])
    tx = bits[:size]
    transmitter = conditional(data[:size] - clock[:size], previous(tx, 2) * 2 + tx, 6)
    residual = np.zeros_like(data)
    for op, ids, args, loads_, classes in groups(g):
        x, base = batch(
            op, ids, args, loads_, classes, bits, data, clock, src["period_ps"], cap
        )
        residual[ids] = data[ids] - base - delay(prior, correction, op, x)
    adjustment = conditional(residual, bits, 2)
    receiver = np.empty((len(g["outputs"]), 2, 2))
    for bit in range(2):
        observations = [
            (i, np.array([a, b]) - data[i, j, 0])
            for i, j, a, b in rx
            if bits[i, j] == bit
        ]
        fallback = np.median([t for _, t in observations], axis=0)
        for pin, i in enumerate(g["outputs"]):
            values = [t for q, t in observations if q == i]
            receiver[pin, bit] = np.median(values, axis=0) if values else fallback
    levels = waveform_stats(d, full, range(len(bits)))
    factor = np.clip(levels / (0.5 * d["supply_v"]), 1e-5, 0.99999)
    tau = (-gap(d, data) / np.log(factor) / (10 + cap[:, :-1])).max(1)
    fast = np.stack((clock[:, 0], np.median(clock[:, 1:], axis=1)), axis=1)
    return Stream(
        d,
        source["samples_sha256"],
        prior,
        correction,
        cap_ff,
        fast,
        transmitter,
        receiver,
        adjustment,
        tau,
        read,
    )


def compare(d, case, data, plan, model):
    # Keep the same learned TX, clocks and receiver calibration when
    # evaluating the contribution of per-driver polarity adjustments.
    stream = d["source"]["words"]
    bare = replace(model, adjustment=np.zeros_like(model.adjustment))
    bits, prior = bare.replay(stream)
    forecast = bare.assess(stream, bits, prior)
    folder = full_folder(case)
    _, actual, rx, origin = stamps(d, folder, False)
    result = load(folder / "results.json")
    q = observed_q(d, rx)
    g = d["graph"]
    return {
        "case": case,
        "samples_sha256": origin["samples_sha256"],
        "verdict": result["verdict"],
        "capture": result["fixed_capture"],
        "without_adjustment": {
            "outputs": errors((prior - actual)[g["outputs"]]),
            "gates": errors((prior - actual)[len(g["inputs"]) :]),
            "q_ps": forecast["q_ps"],
            "warnings": forecast["warnings"],
        },
        "errors": result["errors"],
        "observed_q_ps": q,
        "sampled_q_ps": result["common_q_bands_ps"],
        "q_guard": guarded(q, plan["read_ps"]),
        "worst_reset": result["quality"]["gates"]["max_reset"],
        "outputs": errors((data - actual)[g["outputs"]]),
        "gates": errors((data - actual)[len(g["inputs"]) :]),
    }


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("reference", choices=REFERENCES)
    p.add_argument("modes", nargs="+", choices=MODES)
    p.add_argument(
        "--portable",
        action="store_true",
        help="use stored coefficients instead of rereading the six-word traces",
    )
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--freeze", action="store_true")
    action.add_argument("--score", action="store_true")
    action.add_argument("--check", action="store_true")
    args = p.parse_args()
    torch.set_num_threads(1)
    if args.portable:
        from .portable import restore

        model = restore(args.reference)
        archived = model.circuit
        circuit = trial(
            archived["annotation"]["route"], archived["source"]["period_ps"]
        )
        if circuit["annotation"]["spef_sha256"] != archived["annotation"][
            "spef_sha256"
        ] or any(circuit["graph"][k] != v for k, v in archived["graph"].items()):
            raise ValueError("changed route or graph")
        model.circuit = circuit
    else:
        model = train(args.reference)
    for mode in args.modes:
        case = args.reference + "_" + mode
        d = replace_vectors(model.circuit, mode)
        words = d["source"]["words"]
        bits, data = model.replay(words)
        row = model.assess(words, bits, data)
        row["deck_sha256"] = sha256(d["deck"].encode()).hexdigest()
        dest = HERE / (case + "_plan.json")
        if not args.freeze:
            if row != load(dest):
                raise ValueError("word prediction changed")
            row = compare(d, case, data, row, model)
            dest = HERE / (case + "_observed.json")
        if args.check:
            if row != load(dest):
                raise ValueError("measured word scores changed")
        else:
            with dest.open("x") as f:
                json.dump(row, f, indent=2, allow_nan=False)
                f.write("\n")
        print(case, row, flush=True)


if __name__ == "__main__":
    main()
