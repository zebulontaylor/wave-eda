"""Check every event of a continuous CPU replay against a float64 CUDA replay."""

import json
from argparse import ArgumentParser

import numpy as np
import torch

from ...inset.model import groups, index_bits
from ...model import arithmetic
from ...native import words
from ...native.transitions import transition
from ..model import Samples
from ..predict import load
from .forecast import HERE
from .stream import REFERENCES, train


class TensorOps:
    """Adapt tensor indexing, reductions and scalar bounds to Samples.features."""

    def __init__(self, device):
        self.device = device

    def arange(self, n):
        return torch.arange(n, device=self.device)

    def eye(self, n):
        return torch.eye(n, dtype=torch.float64, device=self.device)

    inf = torch.inf
    stack = staticmethod(torch.stack)
    moveaxis = staticmethod(torch.moveaxis)
    concatenate = staticmethod(torch.cat)
    ones_like = staticmethod(torch.ones_like)
    full_like = staticmethod(torch.full_like)
    where = staticmethod(torch.where)
    amax = staticmethod(torch.amax)
    amin = staticmethod(torch.amin)
    clip = staticmethod(torch.clip)
    tanh = staticmethod(torch.tanh)

    @staticmethod
    def sort(x, axis):
        return torch.sort(x, dim=axis).values

    @staticmethod
    def minimum(x, y):
        return torch.minimum(x, y) if torch.is_tensor(y) else torch.clamp_max(x, y)

    @staticmethod
    def maximum(x, y):
        return torch.maximum(x, y) if torch.is_tensor(y) else torch.clamp_min(x, y)


def tensor_replay(model, stream, device):
    """Batch independent gates only, including every word's incoming history."""
    d = model.circuit
    g = d["graph"]
    size = len(g["inputs"])
    count = size + len(g["nodes"])
    xp = TensorOps(device)
    convert = lambda a: torch.as_tensor(a, device=device)
    bits = torch.empty((count, len(stream)), device=device, dtype=torch.long)
    bits[:size] = index_bits(stream, 64)[g["input_bits"]].to(device)
    data = torch.empty((*bits.shape, 2), device=device, dtype=torch.float64)
    fast = convert(model.clock)[:, xp.arange(len(stream)).clamp_max(1)]
    state = (
        torch.cat((torch.full_like(bits[:size, :1], 2), bits[:size, :-1]), 1) * 2
        + bits[:size]
    )
    data[:size] = (
        fast[:size] + convert(model.transmitter)[xp.arange(size)[:, None], state]
    )
    adjustment = convert(model.adjustment)
    cap = convert(model.cap_ff)
    step = max(1, 131072 // len(stream))
    for op, nodes, pins, loads_, classes in groups(g):
        coeff = [
            convert(np.pad(a, (0, 3)) + b)
            for a, b in zip(model.prior[op], model.correction[op], strict=True)
        ]
        for start in range(0, len(nodes), step):
            s = slice(start, start + step)
            ids, args = convert(nodes[s]), convert(pins[s])
            subset = bits[args].permute(0, 2, 1)
            ones = subset.sum(-1)
            bits[ids] = (
                ones == 2 if op == "sand" else ones >= 2 if op == "smaj" else ones % 2
            ).long()
            samples = Samples(
                subset,
                data[args].permute(0, 2, 1, 3),
                fast[ids],
                convert(loads_[s]),
                d["source"]["period_ps"],
            )
            features, base, _ = samples.features(op, classes, xp)
            incoming = cap[args[:, None, :], subset]
            active = torch.exp(-abs(samples.pulses[..., 0] - base[..., 0, None]) / 20)
            source = (incoming * active).sum(-1) / active.sum(-1)
            index = (ids[:, None], bits[ids])
            extra = torch.stack((cap[index], source, incoming.mean(-1)), -1) / 4
            delay = torch.stack(
                [
                    torch.cat((a, extra), -1) @ b
                    for a, b in zip(features, coeff, strict=True)
                ],
                -1,
            )
            data[ids] = base + delay + adjustment[index]
    return bits.cpu().numpy(), data.cpu().numpy()


def check(model, stream, device, replay=None):
    graph = model.circuit["graph"]
    bits, data = model.replay(stream) if replay is None else replay
    actual, times = tensor_replay(model, stream, device)
    reference = arithmetic().reference
    expected = index_bits([reference("tile", w) for w in stream], 40).numpy()
    if not np.array_equal(bits, actual) or not np.array_equal(
        expected, bits[graph["outputs"]]
    ):
        raise ValueError("arithmetic mismatch")
    maximum = float(np.abs(data - times).max())
    if not np.isfinite(maximum) or maximum > 1e-7:
        raise ValueError(f"CPU/{device} edge mismatch of {maximum} ps")
    report = model.assess(stream, bits, data)
    other = model.assess(stream, actual, times)
    # A tie within floating point precision can change fs rounding.
    for key in (
        "warnings",
        "q_ps",
        "prediction",
        "reset",
        "min_gap_ps",
        "min_width_ps",
    ):
        if report[key] != other[key]:
            raise ValueError("different verdict for " + key)
    return report | {
        "device": device,
        "edges": data.size,
        "arithmetic_bits": int(expected.size),
        "max_abs_difference_ps": round(maximum, 8),
        "same_rounded_fs": report["edges_fs_sha256"] == other["edges_fs_sha256"],
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("reference", choices=REFERENCES)
    p.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    p.add_argument("--count", type=int, default=10240)
    p.add_argument("--save", action="store_true")
    p.add_argument(
        "--from-traces",
        action="store_true",
        help="rebuild coefficients from full SPICE traces",
    )
    p.add_argument(
        "--pairs",
        action="store_true",
        help="test the transition-covering stream instead",
    )
    args = p.parse_args()
    torch.set_num_threads(1)
    from .portable import restore

    fit = train(args.reference) if args.from_traces else restore(args.reference)
    if args.count < 2 or (args.pairs and args.count != 10240):
        p.error("use --pairs or at least two launches")
    graph = fit.circuit["graph"]
    stream = transition().burst("tile") if args.pairs else words(graph, args.count)
    report = check(fit, stream, args.device)
    if args.pairs:
        report["coverage"] = transition().summarize(graph, stream)
        if report["coverage"]["incomplete_cells"]:
            raise ValueError("missing ordered input transitions")
    print(report, flush=True)
    if args.count == 10240 and args.device == "cuda":
        file = HERE / (
            args.reference + ("_pairs.json" if args.pairs else "_stream.json")
        )
        if args.save:
            file.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        elif report != load(file):
            raise SystemExit("continuous replay changed")
