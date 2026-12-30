"""Enclose pulse timing for arbitrary consecutive words in the fitted model."""

import argparse
import json

from .cases import PROFILES, hashes, inputs, load
from .solver import bound


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--graph", choices=("fa", "add2", "mul2", "dot4", "tile"), default="tile")
    p.add_argument("--corner", choices=("tt", "ff", "ss"), default="tt")
    p.add_argument("--profile", choices=PROFILES, default="short")
    p.add_argument("--data-ppm", type=int, default=0)
    p.add_argument("--timing-ppm", type=int, default=0)
    p.add_argument("--grouped", action="store_true", help="share the spine within each dot product")
    p.add_argument("--quarter-window", action="store_true",
                   help="also check trigger, fall and reset against the slice's assist minus P/4")
    p.add_argument("--widen-ppm", type=int, default=0,
                   help="hypothetical increase in sbuf and sxor high time, with equal reset penalty")
    p.add_argument("--drivers", action="store_true", help="list overlap and RX width repair targets")
    p.add_argument("--cycles", type=int, help="capture after this many periods")
    args = p.parse_args()
    try:
        case = load(args.graph, args.corner, args.profile)
        run = bound(**inputs(case), data_ppm=args.data_ppm, timing_ppm=args.timing_ppm,
                    cycles=args.cycles, grouped=args.grouped, trace=args.drivers,
                    quarter_window=args.quarter_window,
                    extend_ppm={op: args.widen_ppm for op in ("sbuf", "sxor")} if args.widen_ppm else {})
        if args.drivers:
            del run["wires"], run["gates"]
        print(json.dumps(dict(profile=args.profile, sha256=hashes(case), **run), indent=2,
                         allow_nan=False))
        return 0 if run["bounded"] else 1
    except (OSError, KeyError, ValueError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
