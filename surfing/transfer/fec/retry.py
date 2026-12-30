"""Predict a fixed follow-up clock using measured pulse shapes from an earlier trial."""

from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import torch

from ..backannotate.fit import fit, identity
from ..backannotate.replay import margins, predict
from ..compiled.samples import emit
from ..metrics import errors
from ..predict import load
from . import fingerprint, save
from .coupled import bench, transient


def shifted(source, d):
    s = source["settings"]
    period = d["source"]["period_ps"]
    change = period - s["period_ps"]
    phase = d["data_offset_ps"] - s["data_offset_ps"]
    high = d["high_ps"] - s["high_ps"]
    model = deepcopy(source)
    model["settings"].update(period_ps=period, high_ps=d["high_ps"], data_offset_ps=d["data_offset_ps"])
    # Conservatively charge a longer high phase to the prior TX trailing edge.
    model["min_tx_ps"] = [
        None if pair is None else [pair[0]-phase, pair[1]+change+phase-max(high,0)]
        for pair in source["min_tx_ps"]
    ]
    return model


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("forecast","score"))
    p.add_argument("fixture",type=Path)
    p.add_argument("runs",type=Path)
    p.add_argument("--route",type=Path)
    p.add_argument("--period",type=int,required=True)
    p.add_argument("--phase",type=int,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    torch.set_num_threads(1)
    graph=load(args.fixture/"graph.json")
    train=emit.vectors(args.fixture/"train.hex")
    meta=transient(graph,train,args.runs/"trial-0",args.route)
    source=fit(meta,pooled=True)
    d=bench.design(graph,train,"tt",period=args.period,capture=2,phase_ps=args.phase,
                   route=args.route,weak=True)
    if sha256(d["deck"].encode()).digest()!=sha256((args.runs/"trial-1/run.sp").read_bytes()).digest():
        raise ValueError("different trial-1 netlist")
    model=shifted(source,d)
    if identity({**emit.metadata(d),"cycles":2})!=model["settings"]:
        raise ValueError("trial-1 changed the hardware")
    stream=[(x,y,i<len(train)) for i,(x,y) in enumerate(zip(d["source"]["words"],d["expected"],strict=True))]
    forecast,(edges,_,_)=predict(graph,model,stream)
    proposal={
        "source_deck_sha256":source["deck_sha256"],
        "source_samples_sha256":source["samples_sha256"],
        "target_deck_sha256":emit.metadata(d)["deck_sha256"],
        "phase_ps":args.phase,
        "high_ps":d["high_ps"],
        "fixed_pulse_template_ps":source["settings"]["high_ps"],
        "forecast":forecast
    }
    path=args.out/"retry_forecast.json"
    if args.action=="forecast":
        save(path,proposal)
    else:
        if proposal!=load(path):
            raise ValueError("forecast changed")
        actual=transient(graph,train,args.runs/"trial-1",args.route)
        x=actual["meta"]
        save(args.out/"retry_observed.json",{
            **{k:x[k] for k in ("deck_sha256","samples_sha256","verdict","launch","errors","choices")},
            "role":"clock transfer on identical words", "forecast_sha256":fingerprint(proposal),
            "driver_errors":errors(edges-actual["data"]),
            "d_with_training_budget":margins(actual["rx"],model),
        })
