"""Transfer one registered trial to disjoint words on exactly the same hardware."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import torch

from ..backannotate.acquire import sample
from ..backannotate.fit import fit
from ..backannotate.replay import predict, score
from ..compiled.samples import check, emit
from ..predict import load
from . import fingerprint, save

# isort: split
from surfing.compile_io import bench


def transient(graph, rows, run, route):
    """Rebuild the metadata omitted by the schedule search and bind the original deck."""
    report = load(run / "results.json")
    src = report["source"]
    d = bench.design(
        graph,
        rows,
        report["corner"],
        period=src["period_ps"],
        capture=report["cycles"],
        read_ps=report["read_delay_ps"],
        phase_ps=report["data_offset_ps"],
        high_ps=report["high_ps"],
        route=route,
        weak=True,
    )
    if d["deck"].encode() != (run / "run.sp").read_bytes():
        raise ValueError("different registered netlist, vectors or schedule")
    for name, digest in report["includes_sha256"].items():
        if sha256((run / name).read_bytes()).hexdigest() != digest:
            raise ValueError("changed SPICE includes")
    metadata = emit.metadata(d)
    metadata.update({key: d[key] for key in ("useful", "cycles", "read_delay_ps")})
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        for file in ("run.sp", "pins.json", "trace.raw", "results.json"):
            (root / file).symlink_to((run / file).resolve())
        save(root / "meta.json", metadata)
        return sample(graph, root)


def forecast(graph, calibration, train, holdout, drain):
    check(graph, holdout)
    if {w for w, _ in train} & {w for w, _ in holdout}:
        raise ValueError("overlapping training and holdout inputs")
    if drain < calibration["settings"]["cycles"]:
        raise ValueError("insufficient drain")
    stream = [(x, y, True) for x, y in holdout] + [(*holdout[-1], False)] * drain
    return predict(graph, calibration, stream)[0]


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("forecast", "score"))
    p.add_argument("fixture", type=Path)
    p.add_argument("runs", type=Path, help="directory containing frozen.json")
    p.add_argument("--route", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(1)
    g = load(args.fixture / "graph.json")
    train, holdout = [
        emit.vectors(args.fixture / name) for name in ("train.hex", "holdout.hex")
    ]
    frozen = load(args.runs / "frozen.json")
    selected = frozen["training"]
    run = args.runs / selected["path"]
    if (
        sha256((run / "results.json").read_bytes()).hexdigest()
        != selected["results_sha256"]
    ):
        raise ValueError("different selected training trial")
    dest = args.out
    if args.action == "forecast":
        row = transient(g, train, run, args.route)
        cal = fit(row, pooled=True)
        if (
            cal["verdict"] != "pass"
            or cal["settings"]["annotation"] != frozen["annotation"]
        ):
            raise ValueError(
                "a passing training trial on the chosen hardware is required"
            )
        save(dest / "fit.json", cal)
    else:
        cal = load(dest / "fit.json")
    drain = max(cal["settings"]["cycles"], 3, (g["depth"] + 3) // 4)
    result = {
        "frozen_sha256": fingerprint(frozen),
        "holdout_sha256": fingerprint(holdout),
        "forecast": forecast(g, cal, train, holdout, drain),
    }
    if args.action == "forecast":
        save(dest / "forecast.json", result)
    else:
        if result != load(dest / "forecast.json"):
            raise ValueError("different forecast or schedule")
        row = transient(g, holdout, args.runs / "holdout", args.route)
        observed = score(row, cal, result["forecast"])
        measured = row["meta"]
        observed["registered"] = {
            key: measured[key] for key in ("read_ps", "common_ps", "quality", "errors")
        }
        save(dest / "observed.json", observed)


if __name__ == "__main__":
    main()
