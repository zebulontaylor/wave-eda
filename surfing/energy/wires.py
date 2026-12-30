"""Convert compiled placement or guide estimates to switched wire capacitance."""

from hashlib import sha256
import json
from math import isfinite
import subprocess
import sys

from surfing.lower.pipeline import PHYSICAL

# Each timing net charges once and only one side of a data pair pulses.
# Static latch outputs assume independent, unbiased successive values.
ACTIVITY = {"ladder": 1, "tap": 1, "branch": 1, "leaf": 1,
            "logic": .5, "transmitter": .5, "stored_output": .25,
            "clear": 0, "other_inputs": 0, "root_clock": 0}


def switched_ff(rc):
    total = 0.
    for net, row in rc.items():
        ff = row["cap_ff"]
        if not isfinite(ff) or ff <= 0:
            raise ValueError(f"bad wire capacitance on {net}")
        total += ACTIVITY[row["class"]] * ff
    return total


def placement(path, folder, guide=None, *, weak=False):
    graph_file = (folder/"graph.json").read_bytes()
    layout = json.loads(graph_file)
    preflight = json.loads((folder/"preflight.json").read_bytes())
    if (layout["lower_sha256"] != sha256(path.read_bytes()).hexdigest()
            or not layout["padfree"] or layout["profile"] != ("weak" if weak else "folded")
            or layout["control_profile"] != "narrow"):
        raise ValueError("placement does not match this graph and cell recipe")
    for name in ("graph.json", "cells.lef", "placement.tcl"):
        if sha256((folder/name).read_bytes()).hexdigest() != preflight["sha256"][name]:
            raise ValueError(f"placement file changed: {name}")
    cmd = [sys.executable, "-B", "-m", "surfing.compile_rc", folder.resolve()]
    if guide:
        cmd.extend(["--guide", guide])
    rc = json.loads(subprocess.check_output(cmd, cwd=PHYSICAL))
    loaded = {k for k, pins in layout["nets"].items() if len(pins) > 1}
    if loaded != rc["rc"].keys():
        raise ValueError("wire estimate does not cover the placement")
    return switched_ff(rc["rc"])
