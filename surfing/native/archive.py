"""Regenerate native pulse bursts and cross-check short trains with Python."""

import argparse
import json
from pathlib import Path

from .. import model
from ..operating import CHAIN, PHYSICAL
from . import digest, replay
from .__main__ import Experiment, save


RESULTS = Path(__file__).resolve().parent / "results"
NAMES = ("fa", "add2", "mul2", "dot4", "tile")
CORNERS = ("tt", "ff", "ss")


def crosscheck(case):
    """Replay the archived short stimulus separately in each implementation."""
    timing, inputs, rx = case.stimuli(16, start=256)
    actual = replay(case.graph, case.cells, timing, inputs, receiver=rx, trace=True)
    expected = model.replay(case.graph, case.cells, timing, inputs, receiver=rx)
    label = actual["name"], actual["corner"]
    for key in ("passed", "good", "outside_table", "sampled_ids", "phase_ps", "outputs", "margins_ps"):
        if actual[key] != expected[key]:
            raise ValueError(f"native and Python {key} differ for {label}")
    if not actual["passed"]:
        raise ValueError(f"invalid trace at {label} {actual['first_failure']}")
    return dict(name=actual["name"], corner=actual["corner"], launches=len(inputs),
                bit_checks=actual["bit_checks"], output_sha256=digest(expected["outputs"]),
                sample_sha256=digest(expected["sampled_ids"]), margins_ps=expected["margins_ps"])


def summarize(result):
    total = result.pop("pack_ms") + result.pop("solve_ms")
    first = result["first_failure"]
    print(f"{result['corner']} {result['name']:<4} assist={int(result['assist'])}"
          f" {result['good']}/{result['launches']}  pack + solve {total:.1f} ms"
          f"  {first['check'] if first else 'pass'}", flush=True)
    return result


def generate(output, timing):
    cases, checks, slips = [], [], []
    for corner in CORNERS:
        cells = json.loads((PHYSICAL / "cells" / f"{corner}.json").read_bytes())
        for name in NAMES:
            graph = model.arithmetic().build(name)
            case = Experiment(graph, cells, timing)
            short = case.short()
            checks.append(crosscheck(case))
            save(output / f"{name}_{corner}_trace.json", short, compact=True)
            for assist in (True, False):
                result = summarize(case.run(10240, assist=assist))
                if assist and not result["passed"]:
                    raise ValueError(f"failed assisted burst {result['first_failure']}")
                cases.append(result)
            if name == "tile":
                early = Experiment(graph, cells, timing, cycles=1)
                result = summarize(early.run(10240))
                if result["passed"] or not result["errors"]["mixed"]:
                    raise ValueError("launch-index check missed an entire cycle")
                slips.append(result)
    save(output / "bursts.json", dict(cases=cases, checks=checks, early_captures=slips))


def connected(output, corners=CORNERS):
    """Use the same packed words for the connected tables and each timing profile."""
    from . import fanout, fitted, transitions, widths
    for profile, stem in (("short", "fitted"), ("tapered", "tapered")):
        save(output / f"{stem}.json", fitted.generate(corners, profile))
    for stem, profile in (("fanout", "tapered"), ("cadence", "fanout/1.15")):
        chain = PHYSICAL / "pulses" / f"{stem}.json"
        save(output / f"{stem}.json", fanout.generate(corners, widths.TX, chain, profile))
    save(output / "transitions.json", transitions.generate(corners, widths.TX, widths.TABLE))
    save(output / "widths.json", widths.generate(corners))


def matched(output):
    """Rebuild matched TX controls, the keeper tests and overlap counts."""
    from . import fanout, flight, keeper, receivers
    for stem, corners, tx, chain in (
            ("accelerated", CORNERS, flight.ACCEL_TX, flight.SHORT_CHAIN),
            ("ss2450", ("ss",), flight.SS_TX, flight.SS_CHAIN)):
        result = fanout.generate(corners, tx, chain, "fanout/1.15", pair_label=stem)
        save(output / f"{stem}.json", result)
    save(output / "keeper.json", keeper.generate(CORNERS))
    save(output / "keeper115.json", keeper.generate(CORNERS, timing=flight.KEEPER_CHAIN,
                                                    tx=flight.ACCEL_TX))
    save(output / "flight.json", flight.generate(CORNERS))
    save(output / "receivers.json", receivers.generate())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timing", type=Path, default=CHAIN)
    parser.add_argument("--connected", action="store_true",
                        help="also run the connected tables and adjacent-launch coverage")
    args = parser.parse_args()
    generate(args.output, args.timing)
    if args.connected:
        connected(args.output)
        matched(args.output)


if __name__ == "__main__":
    main()
