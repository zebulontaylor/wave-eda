"""Build a portable TT/FF/SS library from named full calibration bursts."""

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch

from ..model import Samples, isolated, previous, ridge
from ..predict import PHYSICAL, load
from ..routed.holdout import gap
from ..routed.portable import ARCHIVE, encode
from . import LIBRARY, clock_rows, degrees
from .samples import sample

SCALE = {"tt": 1.0, "ff": 0.64, "ss": 3.16}


def groups(graph):
    fan = degrees(graph)
    outputs = set(graph["outputs"])
    batches = defaultdict(list)
    for n in graph["nodes"]:
        batches[n["level"], n["op"]].append(n)
    for (_, op), rows in sorted(batches.items()):
        ids = np.array([n["id"] for n in rows])
        yield (
            op,
            ids,
            np.array([n["args"] for n in rows]),
            np.array([n["invert"] for n in rows], dtype=int),
            np.array([0 if i in outputs else fan[i] for i in ids]),
        )


def typical(op, code, shifts, bank):
    for ix, d in zip(code, shifts, strict=True):
        bank[op]["rx" if ix == 0 else str(ix)].append(d)
        bank[op]["all"].append(d)


def fit(corner, records):
    scale = SCALE[corner]
    rows = []
    targets = []
    typicals = defaultdict(lambda: defaultdict(list))
    rx = [[], []]
    shifts = defaultdict(list)
    values = defaultdict(list)
    reset = defaultdict(list)
    details = []
    for row in records:
        g = row["graph"]
        meta = row["meta"]
        if (
            meta["corner"] != corner
            or not meta["annotation"].get("ideal")
            or meta["profile"] != "folded"
        ):
            raise ValueError("use ideal-wire Folded calibration cases at one corner")
        details.append(
            {k: meta[k] for k in ("samples_sha256", "graph_sha256", "deck_sha256")}
        )
        bits, data, clock = row["bits"], row["data"], row["clock"]
        period = meta["source"]["period_ps"]
        factor = np.clip(row["lows"] / (meta["supply_v"] / 2), 1e-5, 0.99999)
        tau = -gap(meta, data) / np.log(factor)
        for i, _, _, _, _, x in clock_rows(g):
            rows.append(x)
            targets.append(np.median(clock[i], axis=0))
        for q, b, j, a, z in row["rx"]:
            rx[b].append(np.array([a, z]) - data[g["outputs"][q], j, 0])
        size = len(g["inputs"])
        states = previous(bits[:size], 2) * 2 + bits[:size]
        offsets = data[:size] - clock[:size]
        fan = degrees(g)
        typical("tx", [fan[i] for i in range(size)], offsets, typicals)
        reset["tx"].extend(tau[:size].ravel())
        for i in range(size):
            for j, s in enumerate(states[i]):
                shifts[fan[i], int(s)].append(offsets[i, j])
        for op, ids, args, mask, kind in groups(g):
            x = Samples(
                bits[args].transpose(0, 2, 1) ^ mask[:, None, :],
                data[args].transpose(0, 2, 1, 3) / scale,
                clock[ids] / scale,
                kind,
                period / scale,
            )
            fx, base, _ = x.features(op, 3)
            delay = data[ids] / scale - base
            values[op].append((fx, delay))
            typical(op, kind, delay * scale, typicals)
            reset[op].extend(tau[ids].ravel())
    # The small calibration graphs lack some stack types. Use their measured
    # isolated TT response, scaled by corner, instead of manufacturing points.
    missing = []
    for op in ("sand", "sbuf", "sxor", "sxor3", "smaj"):
        if op in values:
            continue
        x, y, valid = isolated(op, load(PHYSICAL / "lean_fitted/tt.json"))
        fx, base, _ = x.features(op, 3)
        residual = (y - base)[valid]
        values[op].append(([a[valid] for a in fx], residual))
        typicals[op]["all"].append(residual * scale)
        reset[op].extend(reset["sxor"] or reset["tx"])
        missing.append(op)
    coefficients = {}
    for op, items in values.items():

        def flatten(k, items=items):
            return np.concatenate(
                [fx[k].reshape(-1, fx[k].shape[-1]) for fx, _ in items]
            )

        target = np.concatenate([y.reshape(-1, 2) for _, y in items])
        coefficients[op] = [ridge(flatten(k), target[:, k]) for k in range(2)]
    merged = np.array([v for block in shifts.values() for v in block])
    default = np.median(merged, axis=0)
    table = np.array(
        [
            [
                np.median(shifts[i, k], axis=0) if shifts[i, k] else default
                for k in range(6)
            ]
            for i in (1, 2)
        ]
    )
    x = np.array(rows, dtype=float)
    w = np.eye(x.shape[1]) * 0.02
    w[0, 0] = 0
    timing = np.linalg.solve(x.T @ x + w, x.T @ np.array(targets)).T
    # Use measured routed coefficients solely for the incremental load slope.
    wired = json.loads(gzip.decompress(ARCHIVE.read_bytes()))["shared"]["correction"]
    slopes = {op: [a[-3] * scale / 4 for a in pair] for op, pair in wired.items()}
    slopes["tx"] = np.median(list(slopes.values()), axis=0)
    return {
        "training": details,
        "scale": scale,
        "clock": timing,
        "coeff": coefficients,
        "isolated": missing,
        "rx": np.median(rx[0], axis=0)[None, :].tolist()
        + np.median(rx[1], axis=0)[None, :].tolist(),
        "tx": table,
        "load_slopes": slopes,
        "tau_ps": {op: float(max(vals)) for op, vals in reset.items()},
        "typical": {
            op: {k: np.median(np.concatenate(rows), axis=0) for k, rows in vals.items()}
            for op, vals in typicals.items()
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--case",
        nargs=2,
        action="append",
        type=Path,
        metavar=("GRAPH", "RUN"),
        required=True,
    )
    p.add_argument("--save", action="store_true")
    a = p.parse_args()
    torch.set_num_threads(1)
    sources = defaultdict(list)
    for path, folder in a.case:
        row = sample(load(path), folder)
        sources[row["meta"]["corner"]].append(row)
    if set(sources) != set(SCALE):
        raise ValueError("need all three calibration corners")
    data = encode({c: fit(c, rows) for c, rows in sources.items()}) + b"\n"
    if a.save:
        LIBRARY.write_bytes(data)
    elif LIBRARY.read_bytes() != data:
        raise ValueError("changed timing library")
    print(LIBRARY, len(data))
