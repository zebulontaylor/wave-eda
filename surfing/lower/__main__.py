"""Compile a registered region and prove its leveled dual-rail graph."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

from . import Region
from .pipeline import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    parser.add_argument("--merge", action="store_true",
                        help="merge identical launch registers before checking")
    parser.add_argument("--allow-bypass", action="store_true",
                        help="align direct registered copies alongside logic with pulse relays")
    parser.add_argument("--optimize", action="store_true",
                        help="compare parity and carry rewrites and share relays")
    parser.add_argument("--mapper", choices=("generic", "arithmetic", "prefix", "prefix_product",
                                             "increment", "linear", "linear_grouped", "auto"),
                        default="generic")
    parser.add_argument("--scheduler", choices=("balanced", "relay", "auto"), default="balanced")
    parser.add_argument("--duplicate", action="store_true",
                        help="compare shared launch trees after selecting the logic graph")
    parser.add_argument("--capture-lead", type=int, choices=(0, 1, 2), default=0,
                        help="allow earlier receiver levels with --duplicate (default 0)")
    parser.add_argument("--out", type=Path, help="directory for TOP.json")
    parser.add_argument("--score", choices=("cells", "area", "timing", "energy", "weak-energy"),
                        help="rank by cell count, SKY130 footprint, TT timing or energy estimate")
    parser.add_argument("--report", type=Path, help="write candidate costs and proof metadata")
    parser.add_argument("--emit-rtl", type=Path, help="also write the settled verification miter")
    args = parser.parse_args()
    try:
        region = Region.read(args.manifest, args.sources, merge=args.merge,
                             allow_bypass=args.allow_bypass)
        top = region.manifest["top"]
        default = Path("build/surf_lower")
        if args.mapper != "generic" or args.scheduler != "balanced":
            default /= f"{args.mapper}_{args.scheduler}"
        if args.optimize:
            default /= "opt"
        if args.duplicate:
            default /= "duplicate"
            if args.capture_lead:
                default /= f"lead{args.capture_lead}"
        if args.score == "weak-energy":
            default /= "weak"
        path = (args.out or default) / f"{top}.json"
        report = args.report
        if not report and "auto" in (args.mapper, args.scheduler):
            report = path.parent / "reports" / path.name
        graph, method = build(region, mapper=args.mapper, scheduler=args.scheduler,
                              report=report, score=args.score, duplicate=args.duplicate,
                              capture_lead=args.capture_lead,
                              optimize=args.optimize, emit_rtl=args.emit_rtl,
                              reserved=[args.manifest, path])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(graph, separators=(",", ":")) + "\n")
        cells = Counter(n["op"] for n in graph["nodes"])
        print(f"PASS {top} settled rails ({method}), {graph['depth']} levels, "
              f"{len(graph['nodes'])} cells {dict(cells)}, {path}")
        if report:
            print(f"Selection report {report}")
        return 0
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr, file=sys.stderr, end="")
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (ImportError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
