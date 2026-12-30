"""Replace eligible private relay prefixes with later transmitter pulses."""

import argparse
import json
from pathlib import Path
import subprocess

from . import schedule, Timing
from .emit import prove, pulses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--period-ps", type=int, required=True)
    parser.add_argument("--width-ps", type=int, required=True)
    parser.add_argument("--pitch-ps", type=int, required=True)
    parser.add_argument("--guard-ps", type=int, required=True)
    holds = parser.add_mutually_exclusive_group(required=True)
    holds.add_argument("--stable-ps", type=int, help="earliest replacement time for any input")
    holds.add_argument("--limits", type=Path, help="JSON array of replacement times in launch order")
    parser.add_argument("--banks", type=int, default=3, help="maximum number of extra tap groups")
    args = parser.parse_args()
    try:
        g = json.loads(args.graph.read_bytes())
        limits = json.loads(args.limits.read_bytes()) if args.limits else args.stable_ps
        timing = Timing(args.period_ps, args.width_ps, args.pitch_ps, limits, args.guard_ps)
        plan = schedule(g, timing, args.banks)
        files = {"plan.json": json.dumps(plan, indent=2, sort_keys=True)+"\n",
                 "deferred.sv": prove(g, plan), "deferred_events.sv": pulses(g, plan)}
        args.out.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            path = args.out/name
            if path.is_symlink() or any(path.resolve() == p.resolve() for p in
                                        (args.graph, args.limits) if p):
                raise ValueError("output path collides with a source")
            path.write_text(body)
        print(f"PASS SAT on both rails, removed {plan['removed']} relays, "
              f"net {plan['net_sites']} sites, hold {plan['min_hold_ps']} ps")
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
    except (OSError, TypeError, KeyError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
