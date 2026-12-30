"""Check a 3-cycle tile with different first-capture ages and direct alignment wires."""

import argparse
import json
import sys

from variation.pareto import extract
from variation.pareto.sweep import HERE, LAUNCH, STRESS, b, bands, ceil_div, floors, grid, requirements


def region(sdf, paths, info):
    """Detach only verified Q-to-D alignment wires, retaining every combinational path."""
    from replay import routed
    gates, flops, ports = routed.read_raw(sdf)
    first = {}
    for i, route in enumerate(paths):
        chain = route["registers"]
        age = route["first_age"]
        if (route["bit"] != i or chain[-1] != info["captures"][i] or age + len(chain) != 4
                or age not in (1, 2, 3)):
            raise ValueError(f"wrong alignment at bit {i}")
        first[chain[0]] = age
        for src, dest in zip(chain, chain[1:]):
            wire = gates.pop(dest + "/D")
            if wire.inputs != (src + "/Q",):
                raise ValueError(f"{dest}: expected direct alignment wire")
            flops.pop(dest)
    circuit = routed._region(gates, flops, ports)
    if (len(first) != 40 or set(circuit.receivers) != {p + "/D" for p in first}
            or set(circuit.sources) != {p + "/Q" for p in info["launches"]}):
        raise ValueError("mixed-age region lost a launch or first receiver")
    return first, circuit


def measure(design):
    sys.path[:0] = [str(b.PHYSICAL), str(b.PHYSICAL / "scripts")]
    from gate.inertial import quiet
    gate = b.PHYSICAL / "build/gate" / design
    info = b.read(gate / "manifest.json")
    route = b.PHYSICAL / info["route"]
    folder = route / "hybrid"
    mapping = route.parents[1] / info["top"] / "tile_map.json"
    paths = b.read(mapping)["hybrid_paths"]
    summary = b.read(route / "summary.json")
    measured = extract.registered(route, dict(info, design=design), summary)
    timing = b.read(folder / "timing.json")
    windows = b.read(folder / "windows.json")
    base = {c["name"]: c for c in b.read(route / "timing.json")["corners"]}
    if (timing["uncertainty_ps"] != 20 or summary["sha256"] != info["source_sha256"]
            or b.digest(route / "timing.json") != summary["sha256"]["timing.json"]):
        raise ValueError("hybrid route and gate exports differ")
    out = {}
    for corner in timing["corners"]:
        name = corner["name"]
        tag = name[:2]
        point = measured[tag]
        floor = point["clock_floor_ps"]
        internal = corner["internal"]
        sdf = gate / f"{tag}.sdf"
        first, circuit = region(sdf, paths, info)
        edges = quiet.arrivals(folder / name / "internal.tsv", internal)
        branches = b.branch_rows(circuit, internal, edges, floor, 20)
        row = extract.winner(branches, 0)
        print(design, tag, "directional", row["node"], ceil_div(1-row["offset_fs"], 1000), flush=True)
        if (b.digest(sdf) != info["annotation"][tag]["sdf_sha256"]
                or b.digest(gate / tag / "raw.sdf") != info["annotation"][tag]["raw_sdf_sha256"]
                or base[name]["endpoints"] != corner["endpoints"]):
            raise ValueError("changed alignment timing")
        times = point["rows"]
        launch, spread = extract.inputs(gate / tag, info, 20, f"../{tag}.sdf")
        rows = dict(launch, pulse=times["pulse"], directional=branches)
        rows["internal"] = [
            b.constraint(p["name"], 1000 * (p["early_ps"] - p["late_ps"] - p["guard_ps"] - 20),
                         1000 * (p["early_ps"] - floor), 1000 * (p["late_ps"] - floor))
            for p in internal]
        for check in ("setup", "hold"):
            rows["rest_" + check] = times["rest_" + check]
            for age in (1, 2, 3):
                rows[f"age{age}_{check}"] = [r for r in times["first_" + check]
                                            if first[r["node"].split("/")[0]] == age]
        counts = {kind: len(group) for kind, group in rows.items()}
        counts["pulse"] = point["checks"]["pulse"]
        measured_data = dict(rows={k: extract.winners(v) for k, v in rows.items()},
                             bank_offset_fs=spread, checks=counts, clock_floor_ps=floor,
                             sdf_sha256=b.digest(sdf), raw_sdf_sha256=b.digest(gate / tag / "raw.sdf"),
                             internal_sha256=b.digest(folder / name / "internal.tsv"))
        expected = [windows[name][k] for k in ("min_period_ps", "max_period_ps")]
        out[tag] = dict(control_ps=expected, **measured_data)
    trial = b.read(route / "trial.json")
    return dict(corners=out, area_um2=trial["area_um2"], sha256=summary["sha256"],
                map_sha256=b.digest(mapping), mixed_sha256=b.digest(folder / "timing.json"))


def evaluate(point):
    """Separate launch-to-first timing from the final one-cycle alignment edges."""
    rows = point["rows"]
    counts = point["checks"]
    if (counts["pulse"] != 256 or counts["directional"] <= counts["internal"]
            or any(counts[k] != 128 for k in LAUNCH)):
        raise ValueError("incomplete mixed timing checks")
    groups = {k: v for k, v in rows.items() if not k.startswith("age")}
    out = {}
    for ppm in (0, STRESS):
        data = dict(point, rows=groups)
        floor = floors(data, ppm)
        windows = {"alignment": bands(requirements(data, ppm), 1, False)[0]}
        for age in (1, 2, 3):
            endpoints = {k: rows[f"age{age}_{k}"] for k in ("setup", "hold")}
            if any(counts[f"age{age}_{k}"] != [8, 32, 40][age-1] or counts[f"rest_{k}"] != 48
                   for k in endpoints):
                raise ValueError("expected 4, 16 and 20 bits by age and 24 alignment links")
            limits = requirements(dict(point, rows=endpoints), ppm)
            windows[str(age)] = bands(limits, age, False)[0]
        # Intersect closed intervals, preserving empty age windows.
        common = [[1, None]]
        for span in windows.values():
            common = [[max(a, x), min(z or 10**9, y or 10**9)]
                      for a, z in common for x, y in span
                      if max(a, x) <= min(z or 10**9, y or 10**9)]
        out[str(ppm)] = dict(checks_ps=floor, intervals_ps=windows, common_ps=common,
                             grid_ps=grid(common, 100))
    # Audit the upstream, pre-jitter windows before adding directional checks.
    minimum = max(-v[0]["offset_fs"] // 1000 for k, v in groups.items()
                  if k in ("rest_setup", "internal", "pulse"))
    maximum = None
    for age in (1, 2, 3):
        minimum = max(minimum, ceil_div(-rows[f"age{age}_setup"][0]["offset_fs"], age*1000))
        if age > 1:
            stop = rows[f"age{age}_hold"][0]["offset_fs"] // ((age-1)*1000)
            maximum = min(maximum or stop, stop)
    if [minimum, maximum] != point["control_ps"] or rows["rest_hold"][0]["offset_fs"] < 0:
        raise ValueError("mixed unguarded window changed")
    return out


def run(data):
    for design in data.values():
        for point in design["corners"].values():
            point["results"] = evaluate(point)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", nargs="+", metavar="TRIAL")
    args = parser.parse_args()
    path = HERE / "hybrid.json"
    data = b.read(path) if path.exists() else {}
    if args.measure:
        for trial in args.measure:
            data[trial] = measure(trial)
        path.write_text(json.dumps(run(data), indent=2) + "\n")
    elif not data or run(data) != b.read(path):
        raise ValueError("mixed-age window changed")
    print("Mixed-age checks:", *data)


if __name__ == "__main__":
    main()
