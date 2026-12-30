"""Show what each successive timing check costs and why another wave fails."""

import argparse
import json

from variation.pareto.sweep import (HERE, STRESS, TAGS, INPUT, LAUNCH, b, bands, ceil_div, floors,
                                    grid, k_bound, requirements)

STAGES = (("setup", "hold"), ("internal",), ("directional",), ("pulse",), LAUNCH + INPUT)


def endpoint(need, k):
    """Independent setup lower and next-wave hold upper, without other checks."""
    lo = ceil_div(need["setup"], 1000*k)
    while k * (lo - b.error(lo, 5, 1000)) * 1000 < need["setup"]:
        lo += 1
    hi = -need["hold"] // (1000*(k-1))
    while (k-1) * (hi + b.error(hi, 5, 1000)) * 1000 > -need["hold"]:
        hi -= 1
    return [lo, hi]


def stages(need, free):
    """For a single corner only, let K change as checks are added."""
    partial = {}
    records = []
    # The endpoint aperture alone implies T >= setup + hold, including
    # signed hold. This also bounds K before internal checks are applied.
    width = need["setup"] + need["hold"]
    if width <= 0:
        raise ValueError("nonpositive endpoint spread")
    cap = max(1, (3*width - 2*need["hold"]) // (2*width))
    for keys in STAGES:
        partial.update({key: need[key] for key in keys if key in need})
        records.append(min([interval[0][0], k] for k in range(1, cap+1)
                           if (interval := bands(partial, k, free)[0])))
    return records


def analyze(point, ppm):
    need = requirements(point, ppm)
    result = dict(k_cap=k_bound(need), setup_hold_ps={str(k): endpoint(need, k) for k in (2, 3, 4)},
                  floors_ps=floors(point, ppm), fixed=stages(need, False), free=stages(need, True))
    if "capture_drive" in point:
        alternate = dict(point, rows={k: v for k, v in point["rows"].items() if k not in INPUT})
        alternate["rows"].update(point["capture_drive"])
        result["capture_drive_floors_ps"] = {k: floors(alternate, ppm)[k] for k in LAUNCH}
    return result


def r3():
    """Replay all in-range PVT scenarios against the K=2 calibration archive."""
    root = HERE.parent / "pvt"
    points = b.read(root / "tile_r3.json")["corners"]
    references = b.read(root / "results.json")["tile_r3"]["corners"]
    results = {}
    for name, point in points.items():
        if not references[name]["in_range"]:
            continue
        entry = results[name] = {}
        for ppm in (0, STRESS):
            need = requirements(point, ppm)
            actual = grid(bands(need, 2, False)[0], 100)
            if ppm:
                expected = references[name]["shifted_grid_ps"]
                if [t for a, z in actual for t in range(a, z+1, 100)] != expected:
                    raise ValueError(f"{name}: R3 K2 period bounds disagree with calibrated reference")
            high = max(3, k_bound(need))
            values = {}
            for free in (False, True):
                values["free" if free else "fixed"] = {
                    str(k): intervals for k in range(2, high+1) if (intervals := bands(need, k, free)[0])}
            entry[str(ppm)] = dict(k_cap=k_bound(need), **values)
    if len(results) != 14:
        raise ValueError("expected fourteen in-range PVT points")
    return results


def design_set(data):
    waves = {design: layout for design, layout in data.items() if layout["family"] == "wave"}
    points = {design: {tag: {str(ppm): analyze(layout["corners"][tag], ppm)
                             for ppm in (0, STRESS)} for tag in TAGS} for design, layout in waves.items()}
    return dict(stages=STAGES, layouts=points, tile_r3_pvt=r3())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = design_set(b.read(HERE / "inputs.json"))
    path = HERE / "diagnostics.json"
    text = json.dumps(data, separators=(",", ":")).replace('{"k_cap":', '\n{"k_cap":') + "\n"
    if args.check:
        if path.read_text() != text:
            raise ValueError("stage costs changed")
    else:
        path.write_text(text)
    print(len(data["layouts"]), "wave layouts,", len(data["tile_r3_pvt"]), "R3 PVT points")


if __name__ == "__main__":
    main()
