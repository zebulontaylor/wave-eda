"""Measure launch widths in an exported wave region."""

import argparse
import json
from pathlib import Path
import subprocess

from .route import screen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", type=Path, help="gate preflight or staged run directory")
    parser.add_argument("--settings", type=Path, help="fixed or integrated clock selection")
    parser.add_argument("--corner", action="append", help="repeat to select corners (default all)")
    parser.add_argument("--top", type=int, default=8, help="distinct input witnesses per corner")
    parser.add_argument("--limit", type=int, help="use only the first N words")
    parser.add_argument("--explore", type=int, default=0, help="additional search batches")
    parser.add_argument("--output", type=Path, help="write JSON here instead of stdout")
    args = parser.parse_args()
    try:
        report = screen(args.gate, args.settings, corners=args.corner, top=args.top,
                        limit=args.limit, explore=args.explore)
        text = json.dumps(report, indent=2) + "\n"
        if args.output:
            args.output.write_text(text)
        else:
            print(text, end="")
    except (KeyError, ValueError, OSError, RuntimeError, OverflowError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
