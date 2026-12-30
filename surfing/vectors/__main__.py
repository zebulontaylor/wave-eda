"""Find training or disjoint holdout stimuli for a lowered surfing graph."""

from argparse import ArgumentParser
from pathlib import Path
import sys
from . import write


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("graph",type=Path)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--holdout",type=Path,metavar="TRAIN.hex")
    parser.add_argument("--seed",type=int)
    parser.add_argument("--count",type=int,help="exact count, default at least six")
    args=parser.parse_args()
    try:
        info=write(args.graph,args.out,holdout=args.holdout,seed=args.seed,count=args.count)
    except (OSError,ValueError,TypeError,KeyError,IndexError) as error:
        print(f"ERROR {error}",file=sys.stderr)
        return 1
    print(f"PASS {info['mode']}, {info['count']} launches, {info['output_coverage']} outputs toggled")
    return 0


if __name__=="__main__":
    sys.exit(main())
