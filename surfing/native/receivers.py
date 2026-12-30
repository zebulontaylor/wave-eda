"""Check two receiver envelopes against identical matched tile launches."""

import argparse
import json
from pathlib import Path

from ..operating import BOUNDARY
from .archive import CORNERS, PHYSICAL, Experiment, save
from .fanout import optimized
from .fitted import screen
from .flight import ACCEL_TX, SHORT_CHAIN, SS_CHAIN, SS_TX, check
from .transitions import supplemental
from .widths import TABLE


def configurations(corner):
    graph = optimized("tile")
    cells = json.loads((PHYSICAL / "fitted" / f"{corner}.json").read_bytes())
    schedules = [("fixed", TABLE, PHYSICAL / "io/fixed.json"),
                 ("accelerated", SHORT_CHAIN, ACCEL_TX)]
    if corner == "ss":
        schedules.append(("ss2450", SS_CHAIN, SS_TX))
    for name, chain, tx in schedules:
        for receiver, path in (("original", BOUNDARY), ("sense2", PHYSICAL / "io/sense2.json")):
            case = Experiment(graph, cells, chain, path, tx=tx, profile="fanout/1.15")
            if case.source["tx_period_ps"] != case.chain["period_ps"]:
                raise ValueError("Transmitter and timing tree use different periods")
            yield name, receiver, case


def generate():
    cases, transitions, flights = [], [], []
    for corner in CORNERS:
        for label, receiver, case in configurations(corner):
            print(label, receiver, end="  ")
            cases.append(dict(screen(case), configuration=label, envelope=receiver))
            transitions.append(dict(supplemental(case, label), envelope=receiver))
            # Arrival times do not depend on the receiver envelope. The
            # shorter-period overlaps are already in flight.json.
            if label == "fixed" and receiver == "original":
                flights.append(check(case, label))
    return dict(cases=cases, transitions=transitions, fixed_flight=flights)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate())
