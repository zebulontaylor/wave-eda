"""Check a leveled graph and evaluate many candidate words as packed bit planes."""

import json
import re

from surfing.lower.prove import validate as check


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON key")
    return obj


def parse(raw):
    graph = json.loads(raw, object_pairs_hook=unique)
    check(graph)
    return graph


def transpose(values,width):
    """Return one integer per bit, with lane j in bit 8*j for cheap population counts."""
    size=(width+7)//8
    data=b"".join(v.to_bytes(size,"little") for v in values)
    mask=int.from_bytes(b"\x01"*len(values),"little")
    rows=[]
    for byte in range(size):
        lane=int.from_bytes(data[byte::size],"little")
        rows.extend((lane>>j)&mask for j in range(8))
    return rows[:width]


def planes(graph,words):
    """One bit per candidate on each wire. Keep local pin polarities after swapping."""
    width=len(words)
    mask=(1<<width)-1
    # Pack through a byte-per-candidate transpose, then collapse each octet.
    signals=[]
    digits=bytes.maketrans(b"\x00\x01",b"01")
    for lane in transpose(words,len(graph["launch"])):
        raw=lane.to_bytes(width,"little")
        signals.append(int(raw[::-1].translate(digits),2))
    if "input_bits" in graph:
        signals=[signals[i] for i in graph["input_bits"]]
    pins=[[],[],[]]
    for n in graph["nodes"]:
        args=[signals[k]^(mask if inv else 0) for k,inv in zip(n["args"],n["invert"],strict=True)]
        a,b,c=(args+[0,0])[:3]
        for p,x in zip(pins,(a,b,c),strict=True):
            p.append(x)
        op=n["op"]
        if op=="smaj":
            y=(a&b)|(a&c)|(b&c)
        elif op=="sand":
            y=a&b
        else:
            y=a^b^c
        signals.append(y)
    outputs=[signals[k]^(mask if inv else 0)
             for k,inv in zip(graph["outputs"],graph["output_invert"],strict=True)]
    return signals,pins,outputs


# Independent scalar truth tables. The first physical argument selects index bit 0.
TABLE = {"sbuf":0b10,"sand":0b1000,"sxor":0b0110,"smaj":0b11101000,"sxor3":0b10010110}


def evaluate(graph,word):
    if type(word) is not int or not 0<=word<1<<len(graph["launch"]):
        raise ValueError("word exceeds launch width")
    bits=[(word>>i)&1 for i in graph.get("input_bits",graph["inputs"])]
    patterns=[]
    for gate in graph["nodes"]:
        index=sum((bits[x]^inv)<<k for k,(x,inv) in enumerate(zip(gate["args"],gate["invert"],strict=True)))
        patterns.append(index)
        bits.append((TABLE[gate["op"]]>>index)&1)
    answer=sum((bits[x]^inv)<<j for j,(x,inv) in enumerate(zip(graph["outputs"],graph["output_invert"],strict=True)))
    return answer,bits,patterns


def encode(graph,rows):
    launch=(len(graph["launch"])+3)//4
    capture=(len(graph["outputs"])+3)//4
    return "".join(f"{x:0{launch}x} {y:0{capture}x}\n" for x,y in rows).encode("ascii")


def read_training(graph,raw):
    rows=[]
    for i,line in enumerate(raw.decode("ascii").splitlines(),1):
        fields=line.split()
        if len(fields)!=2 or any(not re.fullmatch(r"[0-9a-fA-F]+",v) for v in fields):
            raise ValueError(f"training line {i} must contain two hexadecimal fields")
        word,value=(int(v,16) for v in fields)
        if evaluate(graph,word)[0]!=value:
            raise ValueError(f"training line {i} disagrees with graph")
        rows.append((word,value))
    verify_outputs(graph,rows)
    return rows


def verify_outputs(graph,rows):
    if len(rows)<2:
        raise ValueError("need at least two launches")
    toggled=0
    for _,y in rows:
        toggled|=y^rows[0][1]
    if toggled.bit_count()!=len(graph["outputs"]):
        missing=[p for j,p in enumerate(graph["capture"]) if not (toggled>>j)&1]
        raise ValueError(f"missing output toggles on {', '.join(missing)}")
