"""Replay a compact tile and compare with the checked-in witnesses."""

import argparse
import json
from hashlib import sha256

import torch

from ..native import SEED, words
from ..native.transitions import transition
from .model import fit, transmitters
from .report import BOUNDARY, assess, isolated, measured_q, validate
from .samples import CASES, HERE, PHYSICAL, circuit, path


def study(case, cuda=False):
    torch.set_num_threads(2)
    table = PHYSICAL / "lean_fitted/tt.json"
    holdout = PHYSICAL / "lean_fitted/holdout.json"
    files = [table, holdout, path("tt480"), path(case), BOUNDARY]
    nominal = circuit("tt480")["graph"]
    graph = circuit(case)["graph"]
    training, cells, record = (json.loads(f.read_bytes()) for f in (path("tt480"), table, path(case)))
    if record["includes_sha256"] != training["includes_sha256"]:
        raise ValueError("different SPICE includes")
    count = len(training["words"])
    model, coverage = fit(nominal, training, cells, count)
    tx = transmitters(nominal, training, count)
    if case == "tt480":
        prefix = 4
        partial, _ = fit(nominal, training, cells, prefix)
        tests = {
            "connected": validate(
                graph, record, partial, transmitters(nominal, training, prefix), prefix
            ),
            "isolated": isolated(graph, json.loads(holdout.read_bytes()), model),
        }
    else:
        tests = {"connected": validate(graph, record, model, tx)}
    pairs = transition().burst("tile")
    inventory = transition().summarize(graph, pairs)
    if inventory["incomplete_cells"]:
        raise ValueError("missing adjacent pair")
    result = {
        "profile": record["profile"],
        "period_ps": record["period_ps"],
        "seed": hex(SEED),
        "read_ps": record["read_ps"],
        "graph_sha256": record["graph_sha256"],
        "train": coverage,
        "validation": tests,
        "raw_q_ps": measured_q(graph, record),
        "inputs_sha256": {
            str(f.relative_to(f.parents[3])): sha256(f.read_bytes()).hexdigest() for f in files
        },
        "coverage": inventory,
    }
    for name, stream in [("pairs", pairs), ("long", words(graph))]:
        errors = tests["connected"]["rise_early_late_allowance_ps"]
        cpu = assess(graph, record, model, tx, stream, "cpu", errors)
        if cuda and cpu != assess(graph, record, model, tx, stream, "cuda", errors):
            raise ValueError(f"CPU/CUDA mismatch {name}")
        result[name] = cpu
        print(case, name, len(stream), cpu["windows"]["shared"], flush=True)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("--cuda", action="store_true")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    result = study(args.case, args.cuda)
    archive = HERE / f"{args.case}_results.json"
    if args.save:
        archive.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    elif json.loads(archive.read_bytes()) != result:
        raise SystemExit("replay differs from archive")
