"""Bound a programmable source duty cycle using the measured rise/fall distortion."""

import argparse
from decimal import Decimal
import json
import sys

from variation.pareto.sweep import HERE, STRESS, TAGS, b, bands, ceil_div, grid, requirements

WAVE = ("tile_r3", "tile_k3d")


def measure(layout):
    """Store each worst source width in 0.1 fs units, the pulse report precision."""
    sys.path.insert(0, str(b.PHYSICAL / "scripts"))
    from pulse import REFERENCE_PS, check_pulses

    result = {}
    for name in b.CORNERS:
        folder = b.PHYSICAL.parent / layout["route"] / name
        report = folder / "pulse.rpt"
        clocks = {line.split()[0] for line in (folder / "clock.tsv").read_text().splitlines()[1:]}
        if len(clocks) != layout["flops"] or REFERENCE_PS != 10000:
            raise ValueError(f"{folder}: inconsistent clock set")
        check_pulses(report, clocks, 20)
        rows = [line.split() for line in report.read_text().strip().splitlines()[3:]]
        point = dict(sha256=b.digest(report))
        for polarity in ("high", "low"):
            slack, pin = min((Decimal(row[4]), row[0]) for row in rows if row[1] == f"({polarity})")
            minimum = (REFERENCE_PS // 2 + 20) * 10000 - slack * 10_000_000
            if int(minimum) != minimum:
                raise ValueError(f"{report}: changed decimal precision")
            point[polarity] = dict(pin=pin, source_tenth_fs=int(minimum))
        result[name[:2]] = point
    return result


def guarded(width):
    """Find the smallest width W satisfying W - d(W) >= width."""
    probe = width
    while True:
        new = width + 10000 * (5 + ceil_div(probe, 10_000_000))
        if new == probe:
            return probe
        probe = new


def compare(inputs, widths):
    results = {}
    for design, layout in inputs.items():
        if design not in WAVE and layout["register_depth"] < 6:
            continue
        stages = 2 if layout["family"] == "wave" else 1
        results[design] = {}
        for tag in TAGS:
            point = layout["corners"][tag]
            raw = widths[design][tag]
            source = [raw[key]["source_tenth_fs"] for key in ("high", "low")]
            high, low = map(guarded, source)
            if ceil_div(max(source), 5000) * 1000 != -point["rows"]["pulse"][0]["offset_fs"]:
                raise ValueError(f"{design}: pulse width does not reproduce")
            result = dict(high_ps=high/10000, low_ps=low/10000)
            results[design][tag] = result
            for ppm in (0, STRESS):
                need = requirements(point, ppm)
                original = bands(need, stages, False)[0]
                del need["pulse"]
                data = bands(need, stages, False)[0]
                if not original or not data:
                    raise ValueError(f"{design}: expected feasible reference")
                split = max(ceil_div(high + low, 10000), data[0][0])
                # An alternate divider could assign an integer number of
                # 50 ps ticks to each polarity, keeping the 100 ps grid.
                min_ticks = sum(ceil_div(w, 500000) for w in (high, low))
                code = max(100 * ceil_div(min_ticks, 2), grid(data, 100)[0][0])
                if code > grid(data, 100)[0][1]:
                    raise ValueError("invalid alternate clock")
                high_ticks = max(ceil_div(high, 500000), code // 100)
                result[str(ppm)] = dict(fixed_ps=original[0][0], data_ps=data[0][0], split_ps=split,
                                        fixed_grid_ps=grid(original, 100)[0][0], split_grid_ps=code,
                                        example_high_ps=50 * high_ticks)
    return results


def run(rebuild):
    inputs = b.read(HERE / "inputs.json")
    path = HERE / "duty.json"
    if rebuild:
        widths = {name: measure(d) for name, d in inputs.items()
                  if name in WAVE or d["register_depth"] >= 6}
    else:
        widths = b.read(path)["widths"]
    result = dict(widths=widths, results=compare(inputs, widths))
    if rebuild:
        path.write_text(json.dumps(result, indent=2) + "\n")
    elif b.read(path) != result:
        raise ValueError("duty sensitivity changed")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true")
    data = run(parser.parse_args().measure)
    print("Duty sensitivity:", *data["results"])
