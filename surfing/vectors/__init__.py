"""Generate and check packed stimulus for leveled pulse graphs."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .model import parse, check, read_training, encode
from .metrics import coverage
from .plan import candidates, select


def generate(graph,*,training=None,seed=None,count=None):
    check(graph)
    held=training is not None
    if seed is None:
        seed=2 if held else 1
    if type(seed) is not int or seed<0:
        raise ValueError("seed must be a nonnegative integer")
    if count is not None and (type(count) is not int or count<2):
        raise ValueError("count must be at least two")
    excluded=set(x for x,y in read_training(graph,training)) if held else set()
    budget=max(64,min(768,2500000//(len(graph["inputs"])+len(graph["nodes"]))))
    words=candidates(len(graph["launch"]),excluded,seed,budget)
    rows,extra=select(graph,words,count,excluded)
    if any(x in excluded for x,y in rows):
        raise ValueError("training and holdout overlap")
    data=encode(graph,rows)
    info=dict(format=1,mode="holdout" if held else "training",qualified=True,seed=seed,
              count=len(rows),unique_inputs=len({x for x,y in rows}),candidate_count=len(words)+extra,
              sat_witnesses=extra,
              canonical_graph_sha256=sha256(json.dumps(graph,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
              input_bits=len(graph["launch"]),output_bits=len(graph["outputs"]),
              output_coverage=len(graph["outputs"]),vectors_sha256=sha256(data).hexdigest(),
              coverage=coverage(graph,rows))
    if held:
        info["training_sha256"]=sha256(training).hexdigest()
        info["excluded_inputs"]=len(excluded)
    return data,info


def write(graph_path,out,*,holdout=None,seed=None,count=None):
    report=out.with_suffix(".json")
    sources={p.resolve() for p in (graph_path,holdout) if p is not None}
    if out.resolve()==report.resolve() or sources&{out.resolve(),report.resolve()}:
        raise ValueError("choose separate graph, training, vector and report paths")
    raw=graph_path.read_bytes()
    training=holdout.read_bytes() if holdout is not None else None
    data,info=generate(parse(raw),training=training,seed=seed,count=count)
    info["graph_sha256"]=sha256(raw).hexdigest()
    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as directory:
        temp=Path(directory)/"vectors.hex"
        metadata=temp.with_suffix(".json")
        temp.write_bytes(data)
        metadata.write_text(json.dumps(info,sort_keys=True,indent=2,allow_nan=False)+"\n")
        metadata.replace(report)
        temp.replace(out)
    return info
