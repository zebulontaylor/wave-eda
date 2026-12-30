"""Freeze wire-dependent forecasts before opening the coupled arithmetic results."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import torch

from ..predict import PHYSICAL, guarded, load
from . import HERE
from .samples import emit
from .screen import Screen


def forecast(route, graphs, estimated):
    spec = load(route / "graph.json")
    name = spec["design"]
    if Path(name).name != name:
        raise ValueError("expected a circuit name")
    path = graphs / (name + ".json")
    g = load(path)
    m = Screen(
        g,
        route=route,
        estimated=estimated,
        lower_sha256=sha256(path.read_bytes()).hexdigest(),
        tight=spec["profile"] == "tight",
    )
    if not estimated and m.route["method"] != "extracted":
        raise ValueError("the extracted RC table is missing")
    rows = {}
    for suffix in ("", "_holdout"):
        data = emit.vectors(graphs / (name + suffix + ".hex"))
        result, _ = m.evaluate(data)
        rows["holdout" if suffix else "nominal"] = result
    return rows


def measure(source, rows, route):
    result = load(source)
    if (
        result["annotation"].get("spef_sha256")
        != sha256((route / "routed.spef").read_bytes()).hexdigest()
        or rows["graph_sha256"] != result["graph_sha256"]
        or rows["period_ps"] != result["source"]["period_ps"]
        or rows["corner"] != result["corner"]
        or rows["profile"] != result["profile"]
        or rows["stimulus_sha256"]
        != sha256(
            json.dumps(
                list(zip(result["source"]["words"], result["expected"], strict=True)),
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    ):
        raise ValueError("different routed simulation")
    bands = result["common_q_bands_ps"]
    return {
        "samples_sha256": result["samples_sha256"],
        "deck_sha256": result["deck_sha256"],
        "verdict": result["verdict"],
        "errors": result["errors"],
        "q_ps": bands,
        "guard": any(guarded(b, rows["read_ps"]) for b in bands),
        "worst_reset": result["quality"]["gates"]["max_reset"],
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("cases", nargs="+")
    p.add_argument(
        "--routes", type=Path, default=PHYSICAL.parent / "build/surfing/compile_route"
    )
    p.add_argument("--graphs", type=Path, default=Path("build/surf_lower"))
    p.add_argument("--estimated", action="store_true")
    p.add_argument("--save", action="store_true")
    p.add_argument("--observed", type=Path)
    args = p.parse_args()
    torch.set_num_threads(1)
    kind = "placement" if args.estimated else "extracted"
    predictions = HERE / f"{kind}_forecast.json"
    folder = HERE / f"{kind}_observed.json"
    known = load(predictions) if predictions.exists() else {}
    results = load(folder) if folder.exists() else {}
    for case in args.cases:
        if Path(case).name != case or case in ("..", "."):
            p.error("use route directory names")
        route = args.routes / case
        rows = forecast(route, args.graphs, args.estimated)
        if args.save and case not in known and not args.observed:
            known[case] = rows
            predictions.write_text(json.dumps(known, indent=2, allow_nan=False) + "\n")
        if known.get(case) != rows:
            raise ValueError("changed or missing frozen prediction")
        print(case, [(x["q_ps"], x["prediction"]) for x in rows.values()], flush=True)
        if args.observed:
            name = load(route / "graph.json")["design"]
            for label, plan in rows.items():
                suffix = "_tt" + ("_holdout" if label == "holdout" else "")
                stem = case + suffix
                source = args.observed / (name + suffix + ".json")
                if not source.exists():
                    continue
                result = measure(source, plan, route)
                if args.save and stem not in results:
                    results[stem] = result
                    folder.write_text(
                        json.dumps(results, indent=2, allow_nan=False) + "\n"
                    )
                if results.get(stem) != result:
                    raise ValueError("changed observation")
                print(stem, result, flush=True)
