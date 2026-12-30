"""Fit, replay and score a registered pulse graph. All predictions are advisory."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import torch

from ..compiled.samples import emit
from ..predict import load
from ..routed.portable import encode
from .acquire import sample
from .fit import fit
from .replay import diagnostic, predict, read_log, score


def save(dest, report):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(encode(report) + b"\n")


def compare_devices(result, other, cpu, gpu):
    """Compare real-valued edges first. Preserve any femtosecond rounding ties."""
    diff = float(np.max(abs(cpu - gpu)))
    key = "edges_fs_sha256"
    if not np.isfinite(diff) or diff > 1e-7 or {**result, key: other[key]} != other:
        raise ValueError(f"CUDA mismatch, largest edge error {diff} ps")
    if result[key] != other[key]:
        ties = []
        for first in range(0, len(cpu), 64):
            x, y = cpu[first : first + 64] * 1000, gpu[first : first + 64] * 1000
            for i, j, k in zip(*np.nonzero(np.rint(x) != np.rint(y)), strict=True):
                a, b = x[i, j, k], y[i, j, k]
                middle = (np.rint(a) + np.rint(b)) / 2
                if (
                    abs(np.rint(a) - np.rint(b)) != 1
                    or max(abs(a - middle), abs(b - middle)) > 1e-7
                ):
                    raise ValueError("different rounded edges away from a half-fs tie")
                ties.append([first + int(i), int(j), int(k), float(a), float(b)])
        if not ties:
            raise ValueError("inconsistent pulse digests")
        result["cuda_edges_fs_sha256"] = other[key]
        result["rounding_ties_fs"] = ties[:16]
        if len(ties) > 16:
            result["rounding_tie_count"] = len(ties)
            result["rounding_ties_sha256"] = sha256(encode(ties)).hexdigest()
    result["cuda_max_error_ps"] = diff


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    command = sub.add_parser("diagnostic")
    command.add_argument("source", type=Path)
    command.add_argument("--out", type=Path, required=True)
    for mode in ("fit", "forecast", "score", "stream", "reference"):
        command = sub.add_parser(mode)
        command.add_argument("calibration", type=Path)
        command.add_argument("source", type=Path)
        command.add_argument("--out", type=Path, required=True)
        if mode == "fit":
            command.add_argument("--pooled", action="store_true")
        if mode == "forecast":
            command.add_argument("--drain", type=int)
            command.add_argument("--phase", type=int)
            command.add_argument("--period", type=int)
        if mode == "stream":
            command.add_argument("--crosscheck-cuda", action="store_true")
        if mode == "score":
            command.add_argument("--forecast", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(1)
    graph = load(args.graph)
    if args.action == "diagnostic":
        save(args.out, diagnostic(sample(graph, args.source, pulse_only=True)))
        return
    if args.action == "fit":
        calibration = fit(sample(graph, args.source), pooled=args.pooled)
        save(args.calibration, calibration)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(calibration["timing"], indent=2) + "\n")
        return
    fit_data = load(args.calibration)
    if args.action == "forecast":
        rows = [(x, y, True) for x, y in emit.vectors(args.source)]
        cycles = fit_data["settings"]["cycles"]
        drain = (
            args.drain
            if args.drain is not None
            else max(cycles, 3, (graph["depth"] + 3) // 4)
        )
        if not rows or drain < cycles:
            raise ValueError("need useful words and sufficient repeated drain")
        stream = rows + [(rows[-1][0], rows[-1][1], False)] * drain
        result, _ = predict(
            graph, fit_data, stream, phase=args.phase, spacing_ps=args.period
        )
    elif args.action == "score":
        result = score(sample(graph, args.source), fit_data, load(args.forecast))
    elif args.action == "reference":
        result = score(sample(graph, args.source), fit_data, None, reference=True)
    else:
        stream = read_log(args.source)
        result, (cpu, _, _) = predict(graph, fit_data, stream)
        if args.crosscheck_cuda:
            other, (gpu, _, _) = predict(graph, fit_data, stream, "cuda")
            compare_devices(result, other, cpu, gpu)
        result["log_sha256"] = sha256(args.source.read_bytes()).hexdigest()
    save(args.out, result)


if __name__ == "__main__":
    main()
