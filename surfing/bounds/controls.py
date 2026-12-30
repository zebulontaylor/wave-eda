"""Compare interval assumptions to paired perturbations in the 17-gate schematic."""

import argparse
import csv
import json
from math import isfinite
from pathlib import Path

from ..model import PHYSICAL, Pulse, enable, response, validate
from ..native import digest
from .cases import hashes, load
from .intervals import CORNERS, changes, demand
from .reduced import CUT
from .transfer import UNIT


WIDTH = PHYSICAL / "cells/width"


def controls(path):
    data = {c: {"base": {}, "selected": {}} for c in CORNERS}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            corner, mode = row["case"], row["mode"]
            if corner not in data or mode not in data[corner]:
                continue
            target = data[corner][mode]
            key = int(row["gate"]), int(row["launch"])
            if key in target or row["errors"]:
                raise ValueError(f"duplicate or failed control at {corner} {mode} {key}")
            target[key] = row
    return data


def pulse(sample):
    return Pulse(int(sample["bit"]), float(sample["rise_ps"]), float(sample["width_ps"]))


def fit(curves, loads, gate, frame, launch, rows):
    """Apply the original fit to the inputs measured in one of the two runs."""
    pins = [pulse(rows[i, launch]) if i in CUT else Pulse(*frame["events"][str(i)])
            for i in gate["args"]]
    op = gate["op"]
    pattern = "".join(str(p.bit) for p in pins)
    table = curves[op, pattern, max(1, loads[gate["id"]])]
    bit, trigger, _, active = enable(op, pins)
    phase = trigger - frame["taps"][str(gate["level"])][0]
    if not table["phase_ps"][0] <= phase <= table["phase_ps"][-1]:
        raise ValueError("measured control outside fitted phase range")
    delay, width = response(table, phase, True)
    if "skew_limit_ps" in table:
        for i in active:
            lead = min(table["skew_limit_ps"], trigger-pins[i].rise_ps)
            delay += table["delay_per_ps"][i] * lead
            width += table["width_per_ps"][i] * lead
    return Pulse(bit, trigger+delay, width)


def compare(case, targets, fixture, samples):
    if fixture["inputs_sha256"] != hashes(case):
        raise ValueError("control uses different graph, timing, cells or interface")
    scope = changes(case, targets, "rise")
    table, loads = validate(case.graph, case.cells)
    keys = [(i, j) for i in CUT for j in range(len(fixture["records"]))]
    base, selected = samples["base"], samples["selected"]
    if set(base) != set(selected) or set(base) != set(keys):
        raise ValueError("incomplete control measurements")
    minima = {}
    for i, j in keys:
        gate = case.graph["nodes"][i-len(case.graph["inputs"])]
        frame = fixture["records"][j]
        a, b = pulse(base[i, j]), pulse(selected[i, j])
        x, y = (fit(table, loads, gate, frame, j, rows) for rows in (base, selected))
        if not a.bit == b.bit == x.bit == y.bit:
            raise ValueError("control bit changed")
        rise = b.rise_ps - a.rise_ps
        ratio = b.width_ps/a.width_ps
        # The fit also sees the changed input waveforms. Remove that
        # contribution before assigning the residual to this gate.
        shift = rise - (y.rise_ps - x.rise_ps)
        adjusted = ratio * x.width_ps/y.width_ps
        reset = float(selected[i, j]["recovery_ps"]) - float(base[i, j]["recovery_ps"])
        lo, hi, jitter, extra = scope[i]
        guards = dict(rise_ps=jitter/UNIT-max(abs(shift), abs(rise)),
                      lower_gain_pp=100*(min(ratio, adjusted)-1-lo/UNIT),
                      upper_gain_pp=100*(1+hi/UNIT-max(ratio, adjusted)),
                      recovery_ps=(hi*y.width_ps+jitter+extra)/UNIT-reset)
        for name, margin in guards.items():
            if not isfinite(margin):
                raise ValueError(f"nonfinite {name} at gate {i}, launch {j}")
            if name not in minima or margin < minima[name]["margin"]:
                minima[name] = dict(margin=margin, gate=i, launch=j)
    passed = all(v["margin"] >= 0 for v in minima.values())
    for item in minima.values():
        item["margin"] = round(item["margin"], 6)
    return dict(pairs=len(keys), passed=passed,
                controls_sha256=digest([[base[k], selected[k]] for k in keys]), minima=minima)


def generate(path):
    fixtures = json.loads((WIDTH/"fixture.json").read_bytes())
    archive = json.loads(Path(__file__).with_name("results.json").read_bytes())
    samples = controls(path)
    return {c: compare(load("tile", c, "fanout/1.15"), demand(archive, c), fixtures[c], samples[c])
            for c in CORNERS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, default=WIDTH/"samples.csv")
    report = generate(parser.parse_args().samples)
    print(json.dumps(report, indent=2, allow_nan=False))
    raise SystemExit(0 if all(r["passed"] for r in report.values()) else 1)
