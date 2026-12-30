"""Replay the three layout plans from the saved TT cut points and align the timing records."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .plan import BASE, PHYSICAL, TOP, TRIALS, choose, feedback

HERE = Path(__file__).resolve().parent
SEED = HERE.parent / "pareto/plans/tile_k4.json"
RECORD = HERE / "alignment.json"
TIMING = HERE.parents[1] / "variation/pareto/hybrid.json"
NAMES = ("hybrid3", "hybrid3b", "hybrid3c")


def checksum(obj):
    return sha256((json.dumps(obj, indent=2, allow_nan=False) + "\n").encode()).hexdigest()


def capture():
    """Collect the unpadded seed measurements, proof hashes and physical cost."""
    from .probe import extract
    from .measure import classify, limits
    from screen import digest
    from trial import read, verify_hashes
    data, plan = extract()
    if digest(SEED) != checksum(plan):
        raise ValueError("archived seed plan differs from the routed tile")
    gate = read(PHYSICAL / "build/gate/tile_k4/manifest.json")
    seed = TRIALS / "tile_k4/route" / BASE.name
    archive = dict(seed_plan_sha256=digest(SEED), seed_routed_sha256=digest(seed / "routed.v"),
                   seed_sdf_sha256=gate["annotation"]["tt"]["sdf_sha256"],
                   seed_timing_sha256=digest(seed / "timing.json"), tt=data, layouts={})
    for name in NAMES:
        root = TRIALS / name
        folder = root / TOP
        route = root / "route" / TOP
        spec = read(folder / "tile_map.json")
        trial = read(route / "trial.json")
        verify_hashes([folder / "tile_map.json", folder / "mapped.json", folder / "mapped.v",
                       route / "routed.v", route / "equivalence.json"], trial["sha256"])
        proof = spec["alignment_proof"]
        if (not proof["equivalent"] or not read(route / "equivalence.json")["equivalent"]
                or proof["proof_sha256"] != digest(folder / "proof.ys")
                or proof["mapped_sha256"] != digest(folder / "mapped.v")
                or "SAT proof finished - no model found: SUCCESS!" not in (folder / "proof.log").read_text()):
            raise ValueError("missing or changed equivalence proof")
        ages, _ = classify(read(folder / "mapped.json")["modules"][TOP], spec)
        times = read(route / "hybrid/timing.json")
        windows = read(route / "hybrid/windows.json")
        for corner in times["corners"]:
            row = windows[corner["name"]]
            if limits(times, corner, row["pulse_floor_ps"], ages) != row:
                raise ValueError("stale timing window")
        archive["layouts"][name] = dict(
            plan_sha256=digest(folder / "hybrid_plan.json"), proof_sha256=proof["proof_sha256"],
            equivalence_sha256=digest(route / "equivalence.json"), mapped_sha256=proof["mapped_sha256"],
            map_sha256=digest(folder / "tile_map.json"), stage_widths=spec["stage_widths"],
            first_ages=[p["first_age"] for p in spec["hybrid_paths"]],
            mixed_sha256=digest(route / "hybrid/timing.json"), routed_sha256=digest(route / "routed.v"),
            area_um2=trial["area_um2"], mapped_sequential_um2=trial["mapped_sequential_um2"],
            clock_buffers=trial["clock_buffers"], delay_cells=trial["delay_cells"],
            control_ps={tag[:2]: [w["min_period_ps"], w["max_period_ps"]]
                        for tag, w in windows.items()})
    return archive


def replay(archive, timing):
    if archive["seed_plan_sha256"] != sha256(SEED.read_bytes()).hexdigest():
        raise ValueError("seed plan changed")
    data = archive["tt"]
    initial, ages = choose(data, json.loads(SEED.read_text()))
    for name in NAMES:
        plan = initial if name == "hybrid3" else feedback(initial, data["rows"], name == "hybrid3c")
        record = archive["layouts"][name]
        width = [64] + [sum(a <= stage for a in ages) for stage in (1, 2, 3)]
        if (record["plan_sha256"] != checksum(plan) or ages != record["first_ages"]
                or record["stage_widths"] != width
                or record["delay_cells"] != sum(e.get("count", 0) for e in plan["edits"])):
            raise ValueError(f"{name} mapping changed")
        measured = timing[name]
        if (record["routed_sha256"] != measured["sha256"]["routed.v"]
                or record["mapped_sha256"] != measured["sha256"]["mapped.v"]
                or record["control_ps"] != {t: c["control_ps"] for t, c in measured["corners"].items()}
                or any(record[k] != measured[k] for k in ("map_sha256", "area_um2", "mixed_sha256"))):
            raise ValueError(f"{name} mixed timing and mapping disagree")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    archive = capture() if args.capture else json.loads(RECORD.read_text())
    replay(archive, json.loads(TIMING.read_text()))
    if args.capture:
        RECORD.write_text(json.dumps(archive, indent=2, allow_nan=False) + "\n")
    print("Verified hybrid plans and timing records for", ", ".join(NAMES))
