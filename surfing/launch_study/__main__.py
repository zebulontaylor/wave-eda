"""Rebuild each compiler variant and check its cell cost against emitted SKY130 decks."""

import argparse
from collections import Counter
import json
from pathlib import Path

from surfing.energy import calibration, estimate
from surfing.lower import Region
from surfing.lower.launch import check_duplication, sites
from surfing.lower.pipeline import build, digest, footprints

CASES = {
    "add8": ("surfing/lower/add8.json", ["surfing/lower/add8.sv"]),
    "add32": ("surfing/lower/add32.json", ["surfing/lower/add32.sv"]),
    "dot4": ("frontend/dot4.json", ["../wave-array/rtl/dot4.sv"]),
    "tiled": ("frontend/tiled.json", ["../wave-array/rtl/dot4.sv", "../wave-array/rtl/tiled.sv"]),
    "rv32": ("../wave-rv32/surfing/exec/operation.json", ["../wave-rv32/surfing/exec/operation.sv"]),
}


def measure(graph, proof, cells):
    model = estimate(graph)
    if (round(2.5024 * sites(graph), 4) != cells["cell_area_um2"]
            or model["spines"] != cells["spines"]
            or sum(model["counts"].values()) != cells["instances"]):
        raise ValueError("cost model disagrees with emitted cell inventory")
    level = {n["id"]: n["level"] for n in graph["nodes"]}
    draws = model["components_fj"]
    relays = cells["counts"].get("sbuf", 0)
    return dict(sha256=digest(graph), proof=proof, pairs=len(graph["inputs"]),
                depth=graph["depth"], drivers=len(graph["nodes"]),
                capture_levels=sorted(Counter(level[i] for i in graph["outputs"]).items()),
                tx=cells["counts"].get("surf_tx", 0), tx2=cells["counts"].get("surf_tx2", 0),
                relays=relays, spines=cells["spines"],
                instances=cells["instances"], area_um2=cells["cell_area_um2"],
                estimated_fj=model["estimated_fj"],
                relay_fj=round(relays*calibration()[0]["sbuf"], 6),
                timing_fj=draws["timing"], tx_fj=round(draws.get("surf_tx", 0)+draws.get("surf_tx2", 0), 6))


def study():
    result = dict(cases={})
    for name, (manifest, sources) in CASES.items():
        region = Region.read(manifest, sources)
        variants = {}
        for variant, enable, lead in (("base", False, 0), ("strict", True, 0),
                                      ("lead1", True, 1), ("lead2", True, 2)):
            graph, proof = build(region, mapper="auto", scheduler="auto", score="area",
                                 duplicate=enable, capture_lead=lead)
            if enable:
                before = variants["base"][0]
                check_duplication(before, graph)
                if sites(graph) > sites(before) or graph["depth"] > before["depth"]:
                    raise ValueError("regression over reference")
            variants[variant] = graph, proof
        cells = footprints({digest(g): g for g, _ in variants.values()})
        rows = {}
        for variant, (graph, proof) in variants.items():
            area = cells[digest(graph)]
            result["lef_sha256"] = area["lef_sha256"]
            result["model_sha256"] = estimate(graph)["model_sha256"]
            rows[variant] = measure(graph, proof, area)
        result["cases"][name] = rows
    return json.dumps(result, indent=2, sort_keys=True, allow_nan=False)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the published report")
    args = parser.parse_args()
    text = study()
    if args.check:
        if text != Path(__file__).with_name("report.json").read_text():
            raise SystemExit("launch comparison changed")
        print(f"PASS {len(CASES)} regions, four variants each")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
