"""Build the same pulse graph, clock source and receiver used in nominal replay."""

import json

from ..model import PHYSICAL, arithmetic
from ..native import digest
from ..native.fanout import Experiment, optimized


WIDTHS = ("0.99", "1.05", "1.15")
PROFILES = {
    "short": ("results", "short"),
    "tapered": ("sizing", "tapered"),
    "fanout": ("fanout", "tapered"),
    "cadence": ("cadence", "fanout/1.15"),
    "fanout/1.15/2450": ("fanout_ss_2450_1_15", "fanout/1.15"),
    "fanout/1.25/550": ("fanout_ff_550_1_25", "fanout/1.25"),
    "fanout/1.35/800": ("fanout_tt_800_1_35", "fanout/1.35"),
    "fanout/1.35/2450": ("fanout_ss_2450_1_35", "fanout/1.35"),
    "fanout/1.35/550": ("fanout_ff_550_1_35", "fanout/1.35"),
}
for kind in ("regular", "fanout"):
    for width in WIDTHS:
        key = f"{kind}/{width}"
        PROFILES[key] = ("widths", key)


def load(name, corner, profile):
    source, key = PROFILES[profile]
    multi = profile.startswith("fanout") or profile == "cadence"
    cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    graph = optimized(name) if multi else arithmetic().build(name)
    if profile.endswith("/2450"):
        fixture = "ss2450"
    elif profile == "cadence" or profile.endswith(("/550", "/800")):
        fixture = "accelerated"
    else:
        fixture = "tapered"
    tx = PHYSICAL / "io" / f"{fixture}.json" if multi else None
    case = Experiment(graph, cells, PHYSICAL / "pulses" / f"{source}.json", profile=key, tx=tx)
    if multi:
        if case.source["tx_period_ps"] != case.chain["period_ps"]:
            raise ValueError("transmitter and timing periods differ")
        # Replay takes the two midpoints. Cover the measured ranges independently.
        row, = [r for r in json.loads(tx.read_bytes())["cases"]
                if r["corner"] == corner and r["pairs"] == case.source["tx_pairs"] and
                r["shared"] and not r["extracted"] and r["wire_um"] == 0]
        case.io.update(tx_delay_range_ps=row["launch_to_data_ps"],
                       tx_width_range_ps=row["data"]["width_ps"])
    return case


def inputs(case):
    return {key: getattr(case, key) for key in ("graph", "cells", "chain", "io")}


def hashes(case):
    return {key: digest(value) for key, value in inputs(case).items()}
