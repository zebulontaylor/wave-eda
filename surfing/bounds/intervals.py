"""Stress the selected width plan with variable high time and neighboring gate shifts."""

import json
from pathlib import Path

from .archive import CORNERS, FAST, summarize
from .cases import hashes, inputs, load
from .change import Change
from .solver import bound
from .transfer import fixed


# Conditional stress budgets. Keep the reset penalty for added high time
# in addition to the extra allowance for neighboring gates.
LIMITS = {
    "tt": dict(high_pct=(20, 50), rise_ps=2, neighbor_high_pct=(-1, 30),
               neighbor_rise_ps=1, neighbor_extra_reset_ps=50),
    "ff": dict(high_pct=(20, 50), rise_ps=1, neighbor_high_pct=(-1, 30),
               neighbor_rise_ps=1, neighbor_extra_reset_ps=35),
    "ss": dict(high_pct=(35, 65), rise_ps=12, neighbor_high_pct=(-1, 40),
               neighbor_rise_ps=6, neighbor_extra_reset_ps=220),
}
STRESSES = ("width", "neighbors", "rise")


def demand(archive, corner):
    result = dict.fromkeys(archive["drivers"], 0)
    for row in archive["cases"]:
        if row["corner"] == corner:
            for plan in row.get("width_targets", ()):
                for k, v in plan["driver_ppm"].items():
                    result[int(k)] = max(result[int(k)], v)
    return result


def neighbors(graph, drivers):
    """Cover drivers, direct loads and pins sharing the same load."""
    adjacent = set()
    for gate in graph["nodes"]:
        if gate["id"] in drivers or drivers.intersection(gate["args"]):
            adjacent.update(gate["args"])
            adjacent.add(gate["id"])
    return adjacent.difference(drivers, graph["inputs"])


def changes(case, targets, stress):
    corner = case.chain["corner"]
    p = LIMITS[corner]
    low, high = p["high_pct"]
    wider = stress == "ff_rise_1p5_ps" and corner == "ff"
    jitter = fixed(1.5) if wider else fixed(p["rise_ps"]) if stress == "rise" else 0
    effects = {}
    for k, need in targets.items():
        floor_pct = 45 if corner == "ss" and need > 350000 else low
        effects[k] = Change(floor_pct * 10000, high * 10000, jitter)
    if stress in ("neighbors", "rise") or wider:
        lo, hi = p["neighbor_high_pct"]
        jitter = 0 if stress == "neighbors" else fixed(p["neighbor_rise_ps"])
        effect = Change(lo * 10000, hi * 10000, jitter, fixed(p["neighbor_extra_reset_ps"]))
        effects.update(dict.fromkeys(neighbors(case.graph, set(targets)), effect))
    elif stress != "width":
        raise ValueError(f"unknown stress {stress}")
    return effects


def generate():
    archive = json.loads(Path(__file__).with_name("results.json").read_bytes())
    records = []
    for corner in CORNERS:
        targets = demand(archive, corner)
        for profile in ("fanout/1.15", FAST[corner]):
            case = load("tile", corner, profile)
            rows = []
            stresses = (*STRESSES, "ff_rise_1p5_ps") if corner == "ff" else STRESSES
            for d, t in ((20000, 20000), (50000, 5000)):
                for name in stresses:
                    effects = changes(case, targets, name)
                    row = summarize(bound(**inputs(case), data_ppm=d, timing_ppm=t, changes=effects))
                    del row["changes"]
                    rows.append(dict(stress=name, **row))
            count = len(neighbors(case.graph, set(targets)))
            records.append(dict(corner=corner, profile=profile, period_ps=case.chain["period_ps"],
                                sha256=hashes(case), neighbors=count, bounds=rows))
    ss_high = [k for k, v in demand(archive, "ss").items() if v > 350000]
    return dict(limits=LIMITS, ss_min_45_pct=ss_high, selected=len(archive["drivers"]), cases=records)


if __name__ == "__main__":
    print(json.dumps(generate(), indent=2, allow_nan=False))
