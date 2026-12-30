"""Classify a checked region and rank proved pulse graphs before physical trials."""

import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import subprocess
import sys

from surfing.energy import estimate
from surfing.vectors.model import parse, unique
from . import Region, linear
from .pipeline import digest, footprints
from .prove import relay_paths, validate


def plan(*, weak=False, affine=False):
    """Each option list extends the lab driver's --auto configuration."""
    if affine:
        return [
            dict(label=mapper + ("_energy" if score == "energy" else ""),
                 flags=["--mapper", mapper, "--scheduler", "relay", "--duplicate", "--score", score])
            for mapper in ("linear", "linear_grouped") for score in ("cells", "energy")
        ]
    energy = ["--score", "energy", "--duplicate"]
    increment = ["--mapper", "increment", "--optimize", "--duplicate"]
    product = ["--mapper", "prefix_product", "--optimize", "--duplicate"]
    # Weak has independent probe data. Rank its launch rewrites using those
    # measurements instead of the default Folded cell widths.
    if weak:
        increment.extend(["--score", "energy"])
        product.extend(["--score", "energy"])
    lead = ["--capture-lead", "2"]
    return [
        dict(label="baseline", flags=[]),
        dict(label="energy", flags=energy),
        dict(label="energy_lead", flags=energy + lead),
        dict(label="increment", flags=increment),
        dict(label="increment_lead", flags=increment + lead),
        dict(label="prefix_product_lead", flags=product + lead),
    ]


def preflight(region):
    """Decide from the selected cone alone. Never probe a large XOR map with a general SAT miter."""
    cells = region.module["cells"]
    kinds = Counter(cells[path.rsplit("/", 1)[0]]["type"] for path in region.pins["internal"])
    blocked = sorted(kinds.keys() - {"$_XOR_", "$_XNOR_", "$_NOT_", "$_BUF_"})
    result = dict(inputs=len(region.launch), outputs=len(region.capture), cells=kinds,
                  bypasses=region.pins.get("bypasses", {}))
    if blocked:
        return dict(result, affine=False, reason="non-affine cell types: " + ", ".join(blocked))
    # Coefficient cancellation can create a constant output or an unused
    # launch. Neither is a valid pulse graph, so propagate those errors.
    masks = linear.coefficients(region)
    variable = (1 << len(region.launch)) - 1
    counts = [(mask & variable).bit_count() for mask in masks]
    key = digest(dict(launch=region.launch, capture=region.capture, masks=list(map(hex, masks))))
    return dict(result, affine=True, coefficients_sha256=key, max_terms=max(counts),
                total_terms=sum(counts), inverted_outputs=sum(bool(m & ~variable) for m in masks))


def proof(path, graph, key, region=None):
    """Bind the final graph to the selected compiler result, including any launch rewrite."""
    folder = path.parent.parent
    raw = (folder / "mapping.json").read_bytes()
    report = json.loads(raw, object_pairs_hook=unique)
    manifest = (folder / "manifest.json").read_bytes()
    top = json.loads(manifest, object_pairs_hook=unique)["top"]
    methods = ("RTL SAT", "weighted arithmetic and cell SAT", "weighted arithmetic, prefix and cell SAT",
               "affine coefficients and cell SAT")
    suffix = " and launch equivalence" if "duplication" in report else ""
    if (report["graph_sha256"] != key or report["name"] != top or top != graph["name"]
            or report["proof"] not in [method + suffix for method in methods]):
        raise ValueError(f"{path} does not match a successful compiler proof")
    selected = [r for r in report["candidates"] if r["status"] == "selected"]
    source = report["duplication"]["before_sha256"] if "duplication" in report else key
    if (len(selected) != 1 or selected[0]["key"] != report["selected"]
            or selected[0]["graph_sha256"] != source):
        raise ValueError(f"{path} has an inconsistent selected candidate")
    if "duplication" in report:
        data = report["duplication"]
        if (data["input_bits"] != graph.get("input_bits", graph["inputs"])
                or data["depth_after"] != graph["depth"] or data["cells_after"] != len(graph["nodes"])):
            raise ValueError(f"{path} does not match the launch rewrite")
    if region is not None:
        if json.loads(manifest, object_pairs_hook=unique) != region.manifest:
            raise ValueError("different region manifest at affine recheck")
        if (selected[0]["mapper"] not in ("linear", "linear_grouped")
                or report["proof"] != "affine coefficients and cell SAT" + suffix):
            raise ValueError(f"{path} was not proved by an affine mapper")
        linear.certify(region, graph)
        paths = relay_paths(graph, region.pins.get("bypasses", {}))
        if paths != report.get("bypasses", {}):
            raise ValueError(f"{path} has different registered copy paths")
    return dict(proof=report["proof"], mapping_sha256=sha256(raw).hexdigest(),
                manifest_sha256=sha256(manifest).hexdigest())


def rank(graphs, *, registered=False, weak=False, max_area_um2=None, max_energy_fj=None, max_depth=None):
    """Apply limits, then minimize the area, energy and pulse-level product."""
    limits = {"area_um2": max_area_um2, "estimated_fj": max_energy_fj, "depth": max_depth}
    for name, value in limits.items():
        if value is not None and (type(value) not in (int, float) or not isfinite(value) or value <= 0
                                  or (name == "depth" and type(value) is not int)):
            raise ValueError(f"expected a positive finite {name} limit")
    if not graphs:
        raise ValueError("supply at least one candidate graph")
    reference = next(iter(graphs.values()))
    for key, g in graphs.items():
        validate(g)
        if key != digest(g):
            raise ValueError("graph key differs from canonical digest")
        if any(g[k] != reference[k] for k in ("name", "launch", "capture")):
            raise ValueError("graphs must share one top and ordered logical interface")

    physical = footprints(graphs, registered=registered, weak=weak)
    rows, feasible = {}, []
    for key, g in graphs.items():
        cells = physical[key]
        area = cells["cell_area_um2"]
        hd = cells.get("boundary_area_um2", 0)
        model = estimate(g, weak=weak)
        energy = model["estimated_fj"]
        spines = cells["groups"]["spine"] if registered else cells["spines"]
        if (spines != model["spines"] or not all(isfinite(x) and x > 0 for x in (area, energy))
                or (registered and (hd <= 0 or round(cells["core_cell_area_um2"] + hd, 4) != area))):
            raise ValueError(f"inconsistent physical inventory for {key}")
        levels = [0] * len(g["inputs"]) + [n["level"] for n in g["nodes"]]
        depth = g["depth"]
        lead = depth - min(levels[i] for i in g["outputs"])
        # A transmitter bank precedes the data levels. Use exact decimal
        # products of the published costs to avoid float-dependent ties.
        product = Decimal(str(area)) * Decimal(str(energy)) * (depth + 1)
        row = dict(area_um2=area, boundary_area_um2=hd, estimated_fj=energy, depth=depth,
                   active_capture_lead=lead, spines=spines, score=float(product),
                   physical_cells=cells["cells" if registered else "instances"],
                   data_cells=len(g["nodes"]), energy_model_sha256=model["model_sha256"],
                   components_fj=model["components_fj"])
        if registered:
            row["devices_sha256"] = cells["devices_sha256"]
        else:
            row["lef_sha256"] = cells["lef_sha256"]
        reasons = [f"{k} {row[k]} exceeds limit {limit}" for k, limit in limits.items()
                   if limit is not None and row[k] > limit]
        row.update(feasible=not reasons, reasons=reasons)
        rows[key] = row
        if not reasons:
            feasible.append((product, lead, area, energy, key))
    return dict(ranking=[r[-1] for r in sorted(feasible)], candidates=rows,
                objective="minimize area_um2 * estimated_fj * (depth + 1)",
                tie_break=["active_capture_lead", "area_um2", "estimated_fj", "graph_sha256"],
                profile="weak" if weak else "folded", registered=registered, limits=limits,
                energy_scope="nominal TT core per launch, excluding HD boundary")


def compare(paths, *, require_proof=False, region=None, **options):
    if region is not None and not require_proof:
        raise ValueError("affine rechecking requires the original proof records")
    graphs, proofs = {}, {}
    manifest = None
    for path in paths:
        graph = parse(path.read_bytes())
        key = digest(graph)
        if require_proof:
            proofs[key] = proof(path, graph, key, region)
            if manifest is not None and manifest != proofs[key]["manifest_sha256"]:
                raise ValueError("candidate manifests differ")
            manifest = proofs[key]["manifest_sha256"]
        graphs[key] = graph
    result = rank(graphs, **options)
    for key, data in proofs.items():
        result["candidates"][key].update(data)
    result["proof_required"] = require_proof
    if region is not None:
        result["affine"] = preflight(region)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("graphs", type=Path, nargs="*")
    p.add_argument("--plan", action="store_true", help="print compiler configurations instead")
    p.add_argument("--affine", action="store_true", help="show affine configurations with --plan")
    p.add_argument("--region", type=Path, nargs="+", metavar="FILE",
                   help="manifest then RTL files, for preflight or final affine proof rechecking")
    p.add_argument("--merge", action="store_true")
    p.add_argument("--allow-bypass", action="store_true")
    p.add_argument("--registered", action="store_true", help="include HD boundary area")
    p.add_argument("--weak", action="store_true", help="use Weak cell widths and TT energy probes")
    p.add_argument("--require-proof", action="store_true", help="check the lab driver's mapping reports")
    p.add_argument("--max-area-um2", type=float)
    p.add_argument("--max-energy-fj", type=float)
    p.add_argument("--max-depth", type=int)
    args = p.parse_args()
    if args.plan:
        if len(sys.argv) != 2 + int(args.weak) + int(args.affine):
            p.error("--plan accepts only --weak and --affine")
        output = plan(weak=args.weak, affine=args.affine)
    else:
        if args.affine or (not args.region and (args.allow_bypass or args.merge)):
            p.error("--affine requires --plan, --merge and --allow-bypass require --region")
        try:
            region = None
            if args.region:
                region = Region.read(args.region[0], args.region[1:], merge=args.merge,
                                     allow_bypass=args.allow_bypass)
            if region and not args.graphs and not args.require_proof:
                output = preflight(region)
            else:
                output = compare(args.graphs, require_proof=args.require_proof, region=region,
                                 registered=args.registered, weak=args.weak, max_area_um2=args.max_area_um2,
                                 max_energy_fj=args.max_energy_fj, max_depth=args.max_depth)
        except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
            p.error(str(error))
    print(json.dumps(output, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
