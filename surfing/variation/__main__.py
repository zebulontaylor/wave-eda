"""Run the loaded pulse and arithmetic variation study."""

import argparse
import json

from .study import CORNERS, VARIANTS, analyze, report

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--corner", choices=CORNERS, action="append")
parser.add_argument("--variant", choices=VARIANTS, action="append", help="restrict to a subset and omit diagnostics")
args = parser.parse_args()
result = {c: analyze(c, args.variant or VARIANTS, not args.variant) for c in args.corner or CORNERS}
print(json.dumps(report(result), indent=2, allow_nan=False))
