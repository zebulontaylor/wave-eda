"""Compare independent and shared XOR trees with identical scheduling and launch options."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from frontend.infer_region import infer_manifest
from surfing.energy import estimate
from . import Region, launch, linear
from .pipeline import digest, footprints
from .prove import prove_cells
from .schedule import scheduler


HERE = Path(__file__).resolve().parent
ARRAY = HERE.parents[2]/"wave-array"


def sources(tmp):
    yield "alpha_wave", HERE/"alpha.sv"
    yield "parity_wave", ARRAY/"rtl/parity.sv"
    subprocess.run([sys.executable, "-B", ARRAY/"surfing/fec/syndrome/generate.py", "--out", tmp],
                   check=True, stdout=subprocess.DEVNULL)
    for width in ("4", "8", "8x30"):
        yield f"fec{width}_wave", tmp/f"fec{width}.sv"


def compare(name, path, basis=False, grouped=False):
    manifest = infer_manifest([path], top=name, allow_bypass=True)
    with TemporaryDirectory() as tmp:
        ports = Path(tmp)/"manifest.json"
        ports.write_text(json.dumps(manifest))
        region = Region.read(ports, [path], allow_bypass=True)
    variants = {}
    if grouped:
        networks = [linear.best_group(region, linear.coefficients(region))]
    else:
        networks = linear.mappings(region)
    for kind, net in networks:
        before = scheduler(region, net)
        after = launch.duplicate(before)
        launch.check_duplication(before, after)
        linear.certify(region, after)
        variants[kind] = after
    if basis:
        linear.prove_basis(region, next(reversed(variants.values())))
    by_key = {digest(g): g for g in variants.values()}
    areas = footprints(by_key)
    registered = footprints(by_key, registered=True)
    result = dict(source_sha256=sha256(path.read_bytes()).hexdigest(),
                  inputs=len(region.launch), outputs=len(region.capture))
    for kind, graph in variants.items():
        key = digest(graph)
        model, area = estimate(graph), areas[key]
        result[kind] = dict(graph_sha256=key, nodes=len(graph["nodes"]), depth=graph["depth"],
                            physical_pairs=len(graph["inputs"]), spines=area["spines"],
                            counts=Counter(gate["op"] for gate in graph["nodes"]),
                            core_area_um2=area["cell_area_um2"], components_um2=area["area_um2"],
                            registered_area_um2=registered[key]["cell_area_um2"],
                            estimated_fj=model["estimated_fj"], components_fj=model["components_fj"],
                            energy_model_sha256=model["model_sha256"])
        print(name, kind, result[kind]["nodes"], area["cell_area_um2"], model["estimated_fj"], flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--basis", action="store_true", help="also compare registered basis vectors in Yosys")
    parser.add_argument("--grouped", action="store_true", help="compare the extra grouped candidate on syndrome maps")
    parser.add_argument("--out", type=Path, help="write the regenerated report")
    args = parser.parse_args()
    prove_cells()
    with TemporaryDirectory() as tmp:
        results = {name: compare(name, path, args.basis, args.grouped)
                   for name, path in sources(Path(tmp)) if not args.grouped or name.startswith("fec")}
    data = dict(scheduler="relay", duplicate=True, capture_lead=0, cases=results)
    reference = HERE/("linear_groups.json" if args.grouped else "linear_stats.json")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False)+"\n")
    elif data != json.loads(reference.read_bytes()):
        parser.error("linear statistics changed, regenerate with --out and compare")
    else:
        print("PASS linear mapping and inventories")


if __name__ == "__main__":
    main()
