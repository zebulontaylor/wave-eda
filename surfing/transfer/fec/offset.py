"""Compare fixed high-width and phase-offset captures on the same training words."""

from argparse import ArgumentParser
from pathlib import Path

import torch

from ..backannotate.generic import transfer
from ..compiled.samples import graph_hash
from ..predict import load
from . import BENCH, REFERENCE, fingerprint, fixture, save
from .events import project
from .plan import screen
from .stream import replay

TRIALS = {752: (2,200), 753: (2,200), 847: (2,0), 848: (2,0), 940: (2,0), 1506: (1,380)}


def margin(row, period, latency, offset):
    # An extra fraction of a cycle uses the uncertainty of the following edge.
    check = row["capture"][str(latency + bool(offset))]
    start,stop = check["root_window_ps"]
    target = period * latency + offset
    return {
        "root_window_ps":[start,stop],
        "setup_ps":round(target-start,3),
        "hold_ps":round(stop-target,3),
        "high_ps":check["high_ps"],"low_ps":check["low_ps"],
    }


def experiment(graph, train, reference, period):
    trial = screen(graph, train, reference, period)
    probe = {
        "graph_sha256": graph_hash(graph),
        "prefix_sha256": fingerprint(train),
        "prefix_length": len(train),
        "reference_sha256": fingerprint(reference),
        "high_ps": reference["settings"]["high_ps"],
        "phase_ps": reference["settings"]["data_offset_ps"],
        "trials":[trial],
    }
    k,offset = TRIALS[period]
    event=project(graph,train,reference,probe,period,latency=k,offset_ps=offset)
    windows={s:margin(row,period,k,offset) for s,row in trial["stress"].items()}
    return {**event,"probe_plan":probe,"capture_offset_ps":offset,"windows":windows,
            "root_window_ps":windows["0.05"]["root_window_ps"]}


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("graph",type=Path)
    parser.add_argument("--bench",type=Path,default=BENCH)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--period",type=int,nargs="+",choices=TRIALS,default=list(TRIALS))
    parser.add_argument("--full",action="store_true")
    parser.add_argument("--cuda",action="store_true")
    args=parser.parse_args()
    torch.set_num_threads(1)
    g=load(args.graph)
    rows=fixture(g,args.bench)
    source=load(REFERENCE)
    for p in args.period:
        model=experiment(g,rows[:192],source,p)
        save(args.out.with_name(f"{args.out.name}{p}.json"),model)
        if args.full:
            report,costs=replay(g,transfer(g,source,p),rows,cuda=args.cuda,flight=True)
            report["windows"]={s:margin(row,p,*TRIALS[p]) for s,row in report["stress"].items()}
            report["event_sha256"]=fingerprint(model)
            save(args.out.with_name(f"{args.out.name}{p}_full.json"),report)
            save(args.out.with_name(f"{args.out.name}{p}_costs.json"),costs)
