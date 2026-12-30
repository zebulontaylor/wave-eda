"""Rank short reassertion gaps per operation for a second local reset check."""

import json
from argparse import ArgumentParser
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch

from ..predict import digest, load
from .forecast import HERE, forecast, full_folder
from .holdout import TRIALS, estimate, gap, waveform_stats, worst
from .model import fit, loads
from .probe import CASES, DOT, WORK, simulate, stage, trial
from .reset import cone, select
from .signals import payload_sha256, truth

CASES_TT = [
    k for k, (corner, _) in CASES.items() if corner == "tt" and k != "dot720_coupled"
] + list(TRIALS)


def repeated(graph, bits, gaps, count=2):
    """Return distinct drivers for each type, with one row per chosen gate."""
    rows = defaultdict(list)
    for n in graph["nodes"]:
        i = n["id"]
        same = bits[i, 1:] == bits[i, :-1]
        if same.any():
            j = int(np.argmin(np.where(same, gaps[i], np.inf)))
            rows[n["op"]].append((float(gaps[i, j]), i, j + 1))
    return {
        op: [[i, j, round(ps, 3)] for ps, i, j in sorted(candidates)[:count]]
        for op, candidates in rows.items()
    }


def candidates(case, calibration):
    if case in TRIALS:
        prior, d, predictions = estimate(case, calibration, False)
        if prior != load(HERE / (case + "_plan.json")):
            raise ValueError("layout forecast changed")
        edges = predictions[-1]
        base = prior["cut"]["targets"]
    else:
        d, _, predictions = forecast(case, calibration)
        edges = predictions[1][0]
        base = [select(d)[0]]
    bits = truth(d["graph"], d["source"]["words"]).numpy()
    gaps = gap(d, edges)
    ranking = repeated(d["graph"], bits, gaps)
    chosen = sorted(
        set(base).union(i for group in ranking.values() for i, _, _ in group)
    )
    # Compare alternate rankings at exactly the same number of target pairs.
    same = bits[:, 1:] == bits[:, :-1]
    size = len(d["graph"]["inputs"])

    def fill(values):
        score = np.where(same, values, np.inf).min(axis=1)
        order = np.argsort(score[size:], kind="stable") + size
        extra = [int(i) for i in order if np.isfinite(score[i]) and i not in base]
        return sorted(base + extra[: len(chosen) - len(base)])

    return (
        d,
        bits,
        {
            "case": case,
            "forecast_sha256": digest(edges),
            "original": base,
            "shortest": ranking,
            "expanded": chosen,
            "by_load": fill(-loads(d, bits)[:, 1:]),
            "by_gap": fill(gaps),
        },
    )


def score(case, calibration, matched):
    d, bits, plan = candidates(case, calibration)
    folder = matched / case if case.startswith("matched") else full_folder(case)
    if (folder / "run.sp").read_text() != d["deck"]:
        raise ValueError("mismatched target")
    source = payload_sha256(folder / "trace.raw")
    if case in TRIALS:
        checksum = load(HERE / (case + "_observed.json"))["source_sha256"]
    else:
        record = load(HERE / "results.json")["cases"][case]
        checksum = record["full"]["samples_sha256"]
        if plan["forecast_sha256"] != record["routed"]["edges_fs_sha256"]:
            raise ValueError("changed driver predictions")
    if source != checksum:
        raise ValueError("changed samples")
    ids = [n["id"] for n in d["graph"]["nodes"]]
    lows = waveform_stats(d, folder, ids)
    limit = d["supply_v"] * 0.1
    failed = set(np.flatnonzero(lows.max(axis=1) >= limit).tolist())
    return plan | {
        "gates": len(ids),
        "failed": sorted(failed),
        "missed_original": sorted(failed - set(plan["original"])),
        "missed_expanded": sorted(failed - set(plan["expanded"])),
        "worst": worst(lows, bits),
    }


def preserve_coupling(cut, target):
    """Use full coupling inside the selected cone and ground external terminals."""
    body = []
    grounded = {}
    for line in cut["deck"].splitlines():
        if not line.startswith("Crc"):
            body.append(line)
            continue
        _, pin, ref, value = line.split()
        if ref != "0" or pin in grounded:
            raise ValueError("expected merged shunt capacitances")
        grounded[pin] = float(value.removesuffix("f"))
    totals = defaultdict(float)
    caps = []
    count = 0
    for line in target["deck"].splitlines():
        if not line.startswith("Crc"):
            continue
        name, a, b, ff = line.split()
        if a not in grounded and b not in grounded:
            continue
        if a not in grounded:
            a, b = b, a
        if b not in grounded:
            b = "0"
        else:
            count += 1
            totals[b] += float(ff.removesuffix("f"))
        totals[a] += float(ff.removesuffix("f"))
        caps.append(f"{name} {a} {b} {ff}")
    if any(abs(totals[k] - v) > 1e-8 for k, v in grounded.items()):
        raise ValueError("capacitance mismatch at cone boundary")
    start = body.index(".control")
    body[start:start] = caps
    return cut | {"deck": "\n".join(body) + "\n", "coupling_caps": count}


def probe(case, calibration, folder, run):
    d, bits, plan = candidates(case, calibration)
    route, period, _ = TRIALS[case]
    targets = plan["expanded"]
    cut = cone(
        trial(route, period, coupled=False),
        load(DOT.parent / route / "graph.json"),
        targets,
        d["source"]["stop_ps"],
    )
    cut = preserve_coupling(cut, d)
    if run:
        stage(cut, folder)
        simulate(folder)
    if (folder / "run.sp").read_text() != cut["deck"] or any(
        (folder / key).read_text() != text for key, text in cut["cell_files"].items()
    ):
        raise ValueError("wrong local cone")
    lows = waveform_stats(d, folder, targets)
    return plan | {
        "active_cells": cut["active_cells"],
        "coupling_caps": cut["coupling_caps"],
        "load_cells": cut["load_cells"],
        "samples_sha256": payload_sha256(folder / "trace.raw"),
        "worst": worst(lows, bits),
        "troughs_v": {str(i): lows[i].round(5).tolist() for i in targets},
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    task = p.add_mutually_exclusive_group(required=True)
    task.add_argument("--rank", choices=CASES_TT)
    task.add_argument("--cut", choices=TRIALS)
    task.add_argument("--audit", action="store_true")
    p.add_argument(
        "--matched-root", type=Path, default=DOT.parents[1] / "matched_place"
    )
    p.add_argument("--root", type=Path, default=WORK)
    p.add_argument("--simulate", action="store_true")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    if args.simulate and not args.cut:
        p.error("--simulate requires --cut")
    torch.set_num_threads(1)
    calibration = fit()
    if args.rank:
        print(json.dumps(candidates(args.rank, calibration)[2], indent=2))
        raise SystemExit(0)
    if args.cut:
        name = args.cut + "_expanded"
        report = probe(args.cut, calibration, args.root / name, args.simulate)
        print(report, flush=True)
    else:
        name = "triage"
        report = {}
        for case in CASES_TT:
            report[case] = score(case, calibration, args.matched_root)
            print(
                case,
                report[case]["failed"],
                report[case]["missed_expanded"],
                flush=True,
            )
    file = HERE / (name + ".json")
    if args.save:
        file.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    elif load(file) != report:
        raise ValueError("changed rank or measurement")
