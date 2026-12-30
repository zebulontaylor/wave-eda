"""Compare fixed TT model predictions with electrically checked six-word holdouts."""

import argparse
from hashlib import sha256
from itertools import combinations
import json
from math import isfinite
from pathlib import Path
from statistics import mean

from surfing.lower import compile_region
from surfing.lower.examples import vectors
from surfing.lower.pipeline import PHYSICAL, digest, footprints
from surfing.transfer.compiled import graph_score as timing

from . import PROBES, WEAK_PROBES, estimate
from .wires import placement

EDA = Path(__file__).resolve().parents[2]
SURF = PHYSICAL/"surfing"
BASE = SURF/"compile/evidence"
LOCAL = SURF/"compile_energy/evidence"
DOT = SURF/"compile_dot"
AUTO = dict(mapper="auto", scheduler="auto", score="energy")


def read(path):
    return json.loads(path.read_bytes())


def graphs():
    for name in ("add8", "small_hd", "parity"):
        manifest = EDA/f"frontend/{name}.json"
        source = EDA.parent/f"wave-array/rtl/{name}.sv"
        if name == "add8":
            manifest, source = [EDA/f"surfing/lower/add8.{ext}" for ext in ("json", "sv")]
        for label, options in (("base", {}), ("opt", dict(optimize=True))):
            g = compile_region(manifest, [source], **options)
            folder = BASE if label == "base" else BASE/"opt"
            path = folder/f"{g['name']}_tt_holdout.json"
            if label == "opt" and name == "parity":
                path = LOCAL/"prior_test.json"
            yield label, g, path
        if name == "parity":
            yield "packed", compile_region(manifest, [source], **AUTO), LOCAL/"packed_test.json"
    yield "opt", read(DOT/"dot4_wave.json"), DOT/"evidence/holdout720.json"
    yield "auto", read(DOT/"automatic.json"), DOT/"evidence/auto_holdout720.json"


def weak_graphs():
    base = EDA/"surfing/lower/add8"
    yield ("opt", compile_region(base.with_suffix(".json"), [base.with_suffix(".sv")], optimize=True),
           LOCAL/"weak_add_test.json")
    for name, variant, label, options in (
        ("small_hd", "base", "weak_hd_base", {}),
        ("small_hd", "auto", "weak", dict(AUTO, score="weak-energy")),
        ("dot4", "tx2", "weak_dot", dict(AUTO, score="weak-energy", duplicate=True, capture_lead=2)),
        ("parity", "packed", "weak_parity", dict(AUTO, score="weak-energy")),
    ):
        graph = compile_region(EDA/f"frontend/{name}.json", [EDA.parent/f"wave-array/rtl/{name}.sv"],
                               **options)
        yield variant, graph, LOCAL/f"{label}_test.json"


def useful(graph, r, *, weak=False):
    """Require the complete independent burst and fixed read before dividing by launches."""
    src = r["source"]
    q = r["q"]
    pairs = [tuple(int(x, 16) for x in line.split())
             for line in vectors(graph["name"], holdout=True).splitlines()]
    if (r["graph_sha256"] != digest(graph) or r["verdict"] != "pass" or r["errors"]
            or r["corner"] != "tt" or r["supply_v"] != 1.8 or r["temperature_c"] != 25
            or src["period_ps"] != 720 or src.get("high_ps", 360) != 360
            or r["profile"] != ("weak" if weak else "folded") or not r["padfree"] or r["data_offset_ps"] != 70
            or not q["fixed"] or "failure" in q or min(q["margin_ps"]) < 20
            or q["read_ps"] != r["read_ps"] or len(q["margin_ps"]) != 2
            or list(zip(src["words"], r["expected"], strict=True)) != pairs
            or r["coverage"]["launches"] != len(pairs)
            or r["coverage"]["q_bits"] != len(pairs)*len(graph["outputs"])
            or any(b["incomplete_groups"] or b["observed_rises"] != len(pairs)*b["groups"]
                   for b in r["quality"].values())
            or any(s["bad_bits"] for s in q["samples"])
            or [int(s["high"], 16) for s in q["samples"]] != r["expected"]
            or not isfinite(r["energy_pj"]) or r["energy_pj"] <= 0):
        raise ValueError("incomplete, failing or incompatible holdout")
    return r["energy_pj"]/len(pairs)


def compare(route_root=None, *, weak=False):
    cases = list(weak_graphs() if weak else graphs())
    physical = footprints({digest(g): g for _, g, _ in cases}, weak=weak)
    rows = []
    for label, graph, path in cases:
        r = read(path)
        area = physical[digest(graph)]
        if not r["annotation"].get("ideal") or r["cells"] != area["counts"]:
            raise ValueError(f"unexpected circuit in {path}")
        pred = estimate(graph, weak=weak)
        actual = useful(graph, r, weak=weak)
        row = dict(name=graph["name"], variant=label, graph_sha256=digest(graph),
                   estimated_pj=pred["estimated_fj"]/1000, measured_pj=actual,
                   cell_area_um2=area["cell_area_um2"], read_ps=r["read_ps"],
                   guard_ps=min(r["q"]["margin_ps"]))
        if not weak:
            row["pulse_span_ps"] = timing(graph)[0]
        if route_root and not weak and label == "base" and graph["name"] in ("add8_wave", "small_hd_wave"):
            folder = route_root/graph["name"]
            routed = read(BASE/"routed"/path.name)
            if (sha256((folder/"graph.json").read_bytes()).hexdigest() !=
                    routed["annotation"]["graph_sha256"]):
                raise ValueError("routed reference uses another placement")
            wire = placement(EDA/"build/surf_lower"/f"{graph['name']}.json", folder)
            row["placed_pj"] = estimate(graph, wire_ff=wire)["estimated_fj"]/1000
            row["routed_pj"] = useful(graph, routed)
        rows.append(row)
    calibration = {r["graph_sha256"] for r in read(WEAK_PROBES if weak else PROBES)}
    unseen = [r for r in rows if r["graph_sha256"] not in calibration]
    errors = [abs(r["estimated_pj"]/r["measured_pj"]-1)*100 for r in unseen]
    pairs = [(a, b) for a, b in combinations(unseen, 2) if a["name"] == b["name"]]
    methods = ["estimated_pj", "cell_area_um2"]
    if not weak:
        methods.append("pulse_span_ps")
    correct = {k: sum((a[k]-b[k])*(a["measured_pj"]-b["measured_pj"]) > 0 for a, b in pairs)
               for k in methods}
    summary = dict(holdouts=rows, unseen_graphs=len(unseen), unseen_mape_pct=mean(errors),
                   max_abs_pct=max(errors), within_design_pairs=len(pairs), correct_order=correct)
    if weak and route_root:
        gpath = EDA/"build/surf_lower/add8_wave.json"
        g, ref = read(gpath), read(LOCAL/"routed/add_test.json")
        folder = route_root/"add8_wave_weak_place"
        if sha256((folder/"graph.json").read_bytes()).hexdigest() != ref["annotation"]["graph_sha256"]:
            raise ValueError("wrong Weak placement for the routed comparison")
        wire = placement(gpath, folder, weak=True)
        summary["placed"] = dict(placed_pj=estimate(g, weak=True, wire_ff=wire)["estimated_fj"]/1000,
                                 routed_pj=useful(g, ref, weak=True))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weak", action="store_true", help="use the Weak model and holdouts")
    parser.add_argument("--routes", type=Path, help="also compare placed RC to the routed bursts")
    args = parser.parse_args()
    print(json.dumps(compare(args.routes, weak=args.weak), indent=2))
