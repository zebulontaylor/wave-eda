"""Score the same launches and clock evidence for both edge predictors."""

import json
from argparse import ArgumentParser

import numpy as np
import torch

from ..inset import model as baseline
from ..inset.report import BOUNDARY
from ..inset.samples import circuit, path
from . import recovery
from .metrics import COLUMNS, confusion, errors
from .model import fit
from .predict import HERE, blind, digest, guarded, load, q_band, taps, training

ARCHIVE = HERE / "results.json"


def read_grid(prediction, observed):
    """A read is positive if the shared Q interval has 20 ps to spare on each side."""
    reads = range(1200, 1801, 5)
    return confusion(
        *[
            np.array([not guarded(band, r) for r in reads])
            for band in (prediction, observed)
        ]
    )


def observed_window(record, start):
    rx = record["rx_fs"]
    if not any(j > start for _, j, _, _ in rx):
        return None
    return [
        max(b for _, j, _, b in rx if j >= start) / 1000,
        round(min(a for _, j, a, _ in rx if j > start) / 1000 + record["period_ps"], 3),
    ]


def evaluate(graph, record, start, new, old, tx, fast, *, shift=None, scale=1.0):
    period = record["period_ps"]
    words = record["words"]
    size = len(graph["inputs"])
    targets = np.array(record["data_fs"]) / 1000
    bad = np.zeros(targets.shape[:2], dtype=bool)
    failures = record["pulse_failures"]
    for i, j, *_ in failures["missing"] + failures["runt"]:
        bad[i, j] = True
    # Both predictors see identical timing leaves. The original replay API
    # unpacks a full record, so give it empty data and transmitter observations.
    timing = {
        "graph_sha256": record["graph_sha256"],
        "period_ps": period / scale,
        "fast_fs": (fast * 1000 / scale).tolist(),
        "data_fs": [],
        "tx_low_fs": np.zeros((64, fast.shape[1], 2)).tolist(),
    }
    bits0, data0, flags, _ = baseline.replay(graph, timing, old, tx, words)
    bits, data, risk = new.replay(graph, fast / scale, words, period / scale, shift)
    data *= scale
    if not np.array_equal(bits0.numpy(), bits):
        raise ValueError("different arithmetic sequences")
    warnings = (flags["weak_pulse"] <= 0).numpy() | (flags["reset"] <= 0).numpy()
    targets[targets < 0] = np.nan
    obs = observed_window(record, start)
    actual = np.array(record["fast_fs"]) / 1000
    given = fast[:, np.minimum(np.arange(len(words)), fast.shape[1] - 1)]
    result = {"leaf_ps": errors((given - actual)[:, start:])[:2], "observed_q_ps": obs}
    for label, predicted, warn in (
        ("prior", data0.numpy() * scale, warnings),
        ("transfer", data, risk < 0),
    ):
        delta = (predicted - targets)[:, start:]
        outputs = graph["outputs"]
        downstream = warn.copy()
        for node in graph["nodes"]:
            downstream[node["id"]] |= downstream[node["args"]].any(axis=0)
        gap = period + predicted[size:, start + 1 :, 0] - predicted[size:, start:-1, 1]
        row = result[label] = {
            "gates": errors(delta[size:]),
            "outputs": errors(delta[outputs]),
            "warnings": confusion(warn[size:, start:], bad[size:, start:]),
            "downstream": confusion(downstream[size:, start:], bad[size:, start:]),
            "min_gap_ps": round(float(gap.min()), 3),
            "misses": [
                [int(i) + size, int(j) + start]
                for i, j in np.argwhere((~warn & bad)[size:, start:])
            ],
            "stages": [errors(delta[:size])]
            + [
                errors(delta[[n["id"] for n in graph["nodes"] if n["level"] == j]])
                for j in range(1, graph["depth"] + 1)
            ],
        }
        if label == "prior":
            row["weak_only"] = confusion(
                (flags["weak_pulse"] <= 0).numpy()[size:, start:], bad[size:, start:]
            )
        if obs:
            q = q_band(bits, predicted, period, outputs, new.rx * scale, start)
            row.update(q_ps=q)
            if scale == 1.0:
                row.update(reads=read_grid(q, obs))
            if label == "prior" and scale == 1.0:
                env = load(BOUNDARY)["envelope"]["tt"]
                rise = predicted[outputs, start:, 0]
                original = [
                    round(float(rise.max()) + env["max_settle_ps"], 3),
                    round(
                        float(rise[:, 1:].min()) + period + env["min_contamination_ps"],
                        3,
                    ),
                ]
                row.update(
                    envelope_ps=original, envelope_reads=read_grid(original, obs)
                )
    return result, digest(data), digest(risk[size:])


def prepare(count):
    nominal, train, cells = training()
    graph = nominal["graph"]
    new = fit(graph, train, cells, count)
    old, _ = baseline.fit(graph, train, cells, count)
    tx = baseline.transmitters(graph, train, count)
    return nominal, train, new, old, tx


def summarize(label, row):
    print(label)
    for name in ("prior", "transfer"):
        m = row[name]
        print(
            name,
            "gate",
            [x[1] for x in m["gates"]],
            "outputs",
            [x[1] for x in m["outputs"]],
            "Q",
            m.get("q_ps"),
            "actual",
            row["observed_q_ps"],
            m["warnings"],
            flush=True,
        )


def study():
    torch.set_num_threads(1)
    frozen = load(HERE / "forecast.json")
    # Verify every forecast before opening the independent measurement archives.
    if any(blind(case) != report for case, report in frozen.items()):
        raise ValueError("frozen predictions changed")
    for case in ("tail440", "tail460"):
        expected = load(HERE / (case + "_forecast.json"))
        actual = blind(case)
        actual.pop("plan_sha256")
        actual["q_guard"] = {k: actual["q_guard"][k] for k in expected["q_guard"]}
        if actual != expected:
            raise ValueError(f"frozen predictions changed for {case}")
        frozen[case] = expected
    full = prepare(6)
    cases = {}
    probes = load(HERE / "probes.json")
    for label in [*probes, *(c + "_witness" for c in frozen)]:
        case = label.removesuffix("_witness")
        witness = case != label
        start = 4 if case == "tt480" else 0
        design = circuit(case)
        nominal, train, new, old, tx = prepare(start) if start else full
        record = load(path(label + "_samples" if witness else case))
        if record["includes_sha256"] != train["includes_sha256"]:
            raise ValueError("different cell library")
        if witness:
            plan = load(path(label + "_plan"))
            if (
                record["words"] != [int(w, 16) for w in plan["words_hex"]]
                or record["deck_sha256"] != plan["deck_sha256"]
            ):
                raise ValueError("witness launch sequence or deck changed")
        modes = {"measured": np.array(record["fast_fs"]) / 1000}
        if not start:
            modes["probe"] = taps(design, probes[case], nominal, train)
        if witness:
            modes["prior_burst"] = np.array(load(path(case))["fast_fs"]) / 1000
        results = cases[label] = {
            "samples_sha256": record["samples_sha256"],
            "launch_start": start,
            "missing": len(record["pulse_failures"]["missing"]),
            "runt": len(record["pulse_failures"]["runt"]),
            "runt_leaves": record["pulse_failures"]["runt_leaves"],
            "reset_pairs": len(record["pulse_failures"].get("reset", [])),
            "q_faults": record["pulse_failures"].get("q_transitions", []),
        }
        for mode, fast in modes.items():
            row, edges, margins = evaluate(
                design["graph"], record, start, new, old, tx, fast
            )
            if (
                witness
                and mode == "probe"
                and (
                    edges != frozen[case]["edges_fs_sha256"]
                    or margins != frozen[case]["assist_fs_sha256"]
                )
            ):
                raise ValueError("scored different pulses from the forecast")
            results[mode] = row
            summarize(label + " " + mode, row)
    return {
        "recovery": recovery.study(
            full[0]["graph"], full[1], training()[2], full[2], full[3]
        ),
        "columns_ps": COLUMNS,
        "statistics": ["count", "MAE", "maximum_absolute"],
        "cases": cases,
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    report = study()
    if args.save:
        ARCHIVE.write_text(
            json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n"
        )
    elif load(ARCHIVE) != report:
        raise SystemExit("transfer results changed")
