"""Rank candidate pulse graphs and prove the selected graph before export."""

from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

from . import Netlist, balance, logic
from .optimize import carry_chain, fuse_xor, share
from .prove import miter, prove, prove_cells, relay_paths, validate, validate_netlist


PHYSICAL = Path(__file__).resolve().parents[3] / "wave-physical"
ENERGY_SCORES = ("energy", "weak-energy")


def digest(graph):
    return sha256(json.dumps(graph, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def mappings(region, mapper, optimize, score):
    if mapper in (None, "generic", "auto"):
        original = region.generic()
        yield "generic", "original", original
        if optimize or mapper == "auto":
            yield "generic", "parity", Netlist(*fuse_xor(*original))
            yield "generic", "carry", Netlist(*fuse_xor(*logic(region, ripple=carry_chain)))
    if mapper == "auto" and score in ENERGY_SCORES:
        from surfing.energy import parity
        yield "generic", "packed", Netlist(*fuse_xor(*original, reduce=parity.reduce))
    if mapper in ("linear", "linear_grouped"):
        from . import linear
        for strategy, net in linear.mappings(region, search=mapper == "linear_grouped"):
            yield mapper, strategy, net
    elif mapper == "increment":
        from . import prefix
        yield mapper, "carry_increment", prefix.mapper(region, increment=True)
    elif mapper == "prefix_product":
        from . import prefix_product
        yield mapper, "dadda", prefix_product.mapper(region)
    elif mapper in ("arithmetic", "prefix", "auto"):
        from . import arithmetic, prefix
        for kind, strategy, run in (("arithmetic", "word", arithmetic.mapper),
                                    ("prefix", "brent_kung", prefix.mapper)):
            if mapper not in (kind, "auto"):
                continue
            try:
                net = run(region)
            except arithmetic.UnsupportedArithmetic as error:
                if mapper != "auto":
                    raise
                yield kind, str(error), None
            else:
                yield kind, strategy, net
    elif callable(mapper):
        yield "custom", "custom", mapper(region)
    elif mapper not in (None, "generic"):
        raise ValueError(f"unknown mapper {mapper!r}")


def candidates(region, mapper, scheduler, optimize, score=None):
    schedules = []
    if scheduler in (None, "balanced", "auto"):
        schedules.append(("balanced", None))
    if scheduler in ("relay", "auto"):
        from . import schedule
        schedules.append(("relay", schedule.scheduler))
    elif callable(scheduler):
        schedules.append(("custom", scheduler))
    if not schedules:
        raise ValueError(f"unknown scheduler {scheduler!r}")

    for kind, strategy, net in mappings(region, mapper, optimize, score):
        if net is None:
            yield dict(mapper=kind, status="unsupported", reason=strategy), None
            continue
        validate_netlist(region, net)
        for label, run in schedules:
            key = f"{kind}.{strategy}.{label}"
            if run:
                graph = run(region, net)
            else:
                graph = balance(region.manifest["top"], region.launch, region.capture, *net)
                if optimize or mapper == "auto":
                    graph = share(graph)
            validate(graph, region)
            yield dict(key=key, mapper=kind, strategy=strategy, scheduler=label), graph


def footprints(graphs, *, registered=False, weak=False):
    # Run the sibling's pure cell inventory outside this interpreter. Both
    # checkouts define a surfing namespace and the physical flow sets its path.
    with tempfile.TemporaryDirectory() as directory:
        paths = []
        for key, graph in graphs.items():
            path = Path(directory) / f"{key}.json"
            path.write_text(json.dumps(graph))
            paths.append(path)
        module = "surfing.compile_io.inventory" if registered else "surfing.compile.area"
        flags = ["--weak"] if weak else []
        result = subprocess.run([sys.executable, "-B", "-m", module, *flags, *paths],
                                cwd=PHYSICAL, check=True, text=True, stdout=subprocess.PIPE)
        cells = json.loads(result.stdout)
    data = {row["graph_sha256"]: row for row in cells}
    if data.keys() != graphs.keys():
        raise ValueError("physical inventory did not cover the candidate graphs")
    return data


def rank(rows, graphs, score, automatic):
    inventory = {}
    reason = None
    if score is None:
        score = "cells"
        if automatic:
            if (PHYSICAL / "surfing/compile/area.py").is_file():
                score = "area"
            else:
                reason = "No sibling SKY130 inventory. Ranked by data cell count and depth."
    if score == "area":
        inventory = footprints(graphs)
    elif score == "timing":
        from surfing.transfer.compiled import graph_score
    elif score in ENERGY_SCORES:
        from surfing.energy import estimate
    elif score != "cells" and not callable(score):
        raise ValueError(f"unknown score {score!r}")

    choices = []
    for row in rows:
        if row.get("status") == "unsupported":
            continue
        key = row["graph_sha256"]
        graph = graphs[key]
        loads = Counter(graph["outputs"])
        for node in graph["nodes"]:
            loads.update(node["args"])
        cells = len(graph["nodes"])
        depth = graph["depth"]
        row.update(cells=cells, depth=depth, two_load_pairs=sum(x == 2 for x in loads.values()),
                   counts=dict(Counter(n["op"] for n in graph["nodes"])))
        if score == "area":
            area = inventory[key]
            row.update(cell_area_um2=area["cell_area_um2"], spines=area["spines"])
            cost = row["cell_area_um2"], depth, cells
        elif score == "cells":
            cost = cells, depth
        elif score == "timing":
            cost = graph_score(graph)
        elif score in ENERGY_SCORES:
            model = estimate(graph, weak=score == "weak-energy")
            row.update(estimated_fj=model["estimated_fj"], components_fj=model["components_fj"],
                       model_sha256=model["model_sha256"], spines=model["spines"])
            cost = row["estimated_fj"], depth, cells
        else:
            cost = score(graph)
        if (not isinstance(cost, (list, tuple)) or not cost
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in cost)):
            raise ValueError("score must return a nonempty sequence of finite numbers")
        row["rank"] = list(cost)
        choices.append(row)
    if len({len(r["rank"]) for r in choices}) != 1:
        raise ValueError("inconsistent score dimensions")
    selected = min(choices, key=lambda row: row["rank"])
    for row in choices:
        row["status"] = "unselected"
        row["reason"] = "higher rank" if row["rank"] != selected["rank"] else "tie in generation order"
    report = dict(selected=selected["key"], score="custom" if callable(score) else score,
                  graph_sha256=selected["graph_sha256"], candidates=rows)
    if reason:
        report["fallback"] = reason
    if inventory:
        report["lef_sha256"] = inventory[selected["graph_sha256"]]["lef_sha256"]
    return selected, report


def build(region, *, mapper=None, scheduler=None, optimize=False, emit_rtl=None,
          reserved=(), score=None, report=None, duplicate=False, capture_lead=0):
    """Only the selected candidate advances to proof. A failed proof stops export."""
    if type(capture_lead) is not int or capture_lead not in (0, 1, 2):
        raise ValueError("capture_lead must be 0, 1 or 2")
    if capture_lead and not duplicate:
        raise ValueError("--capture-lead requires --duplicate")
    files = [*region.sources, *reserved, *(p for p in (emit_rtl, report) if p)]
    if len({Path(path).resolve() for path in files}) != len(files):
        raise ValueError("RTL, manifest and output paths must be distinct")
    rows, graphs = [], {}
    for row, graph in candidates(region, mapper, scheduler, optimize, score):
        rows.append(row)
        if graph is not None:
            row["graph_sha256"] = digest(graph)
            graphs[row["graph_sha256"]] = graph
    choice, result = rank(rows, graphs, score, "auto" in (mapper, scheduler))
    result["name"] = region.manifest["top"]
    graph = graphs[result["graph_sha256"]]
    if digest(graph) != result["graph_sha256"]:
        raise ValueError("score modified the selected graph")

    try:
        certified = False
        if choice["mapper"] in ("linear", "linear_grouped"):
            from .linear import certify
            certified = certify(region, graph)
            method = "affine coefficients and cell SAT"
        elif choice["mapper"] == "arithmetic":
            from .arithmetic import certify
            certified = certify(region, graph)
            method = "weighted arithmetic and cell SAT"
        elif choice["mapper"] == "prefix_product":
            from .prefix_product import certify
            certified = certify(region, graph)
            method = "weighted arithmetic, prefix and cell SAT"
        if duplicate:
            from . import launch

            before = graph
            cost = None
            weak = score == "weak-energy"
            if score in ENERGY_SCORES:
                from functools import partial
                from surfing.energy import estimate, graph_score
                cost = partial(graph_score, weak=weak)
            graph = launch.duplicate(before, capture_lead=capture_lead, score=cost)
            validate(graph, region)
            if graph.get("capture_lead", 0) > capture_lead:
                raise ValueError("launch pass exceeded the capture lead limit")
            if digest(before) != choice["graph_sha256"]:
                raise ValueError("launch pass modified its reference graph")
            launch.check_duplication(before, graph)
            result["duplication"] = dict(
                before_sha256=choice["graph_sha256"], input_bits=graph.get("input_bits", graph["inputs"]),
                score=score if cost else "sites",
                sites_before=launch.sites(before, weak=weak), sites_after=launch.sites(graph, weak=weak),
                capture_lead_limit=capture_lead, capture_lead=graph.get("capture_lead", 0),
                launch_bits=len(region.launch), physical_inputs=len(graph["inputs"]),
                cells_before=len(before["nodes"]), cells_after=len(graph["nodes"]),
                depth_before=before["depth"], depth_after=graph["depth"])
            if cost:
                result["duplication"].update(estimate(graph, weak=weak))
            result["graph_sha256"] = digest(graph)
        if region.pins.get("bypasses"):
            result["bypasses"] = relay_paths(graph, region.pins["bypasses"])
        if certified:
            prove_cells()
            rtl = miter(graph, region.manifest, region.module)
        else:
            rtl = prove(graph, region.manifest, region.module, region.sources)
            method = "RTL SAT"
        if duplicate:
            method += " and launch equivalence"
        choice.update(status="selected", reason="lowest rank, first in generation order on ties")
        result["proof"] = method
    except (ValueError, subprocess.CalledProcessError) as error:
        choice.update(status="rejected", reason=getattr(error, "stderr", None) or str(error))
        result["proof"] = "failed"
        raise
    finally:
        if report:
            Path(report).parent.mkdir(parents=True, exist_ok=True)
            Path(report).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    if emit_rtl:
        Path(emit_rtl).parent.mkdir(parents=True, exist_ok=True)
        Path(emit_rtl).write_text(rtl)
    return graph, method
