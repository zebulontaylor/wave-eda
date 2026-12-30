"""Find compact bursts with many simultaneous and isolated logic transitions."""

from random import Random

from .model import planes, transpose, verify_outputs, evaluate
from .witness import solve


def candidates(width, excluded, seed, budget):
    """Probe boundaries at several scales, including near-complementary half words."""
    rng=Random(seed)
    limit=1<<width
    mask=limit-1
    if len(excluded)>=limit:
        raise ValueError("no disjoint input remains")
    if limit<=budget+len(excluded):
        words=[x for x in range(limit) if x not in excluded]
        rng.shuffle(words)
        return words
    bank={}
    def push(*words):
        for x in words:
            if x not in excluded and len(bank)<budget:
                bank[x]=None
    push(0,mask)
    if not width%2:
        half=width//2
        low=(1<<half)-1
        for a in [0,low,*[rng.getrandbits(half) for _ in range(12)]]:
            x=(a<<half)|(low^a)
            push(x,x^1,x^(1<<half),x^mask)
    positions=list(range(min(width,64)))
    if width>64:
        positions+=rng.sample(range(64,width),min(width-64,32))
    rng.shuffle(positions)
    for i in positions:
        v=1<<i
        push(v,v^mask,v-1,(v-1)^mask)
        if len(bank)>=budget//2:
            break
    for j in range(width.bit_length()):
        step=1<<j
        stripe=(limit-1)//((1<<step)+1)
        push(stripe,stripe^mask)
    while len(bank)<budget:
        a,b,c=(rng.getrandbits(width) for _ in range(3))
        push(a,a^mask,a^(1<<rng.randrange(width)),a&b,a|b,a&b&c,a|b|c)
    words=list(bank)
    rng.shuffle(words)
    return words


def select(graph, words, count, excluded):
    """Score local transitions after accounting for all input and output inversions."""
    columns,pins,answers=planes(graph,words)
    full=(1<<len(words))-1
    missing=[(i,int(a==0)) for i,a in enumerate(answers) if a==0 or a==full]
    extra=[]
    if missing:
        if len(words)+len(excluded)==1<<len(graph["launch"]):
            raise ValueError(f"missing output toggles on {graph['capture'][missing[0][0]]} in available domain")
        extra=solve(graph,excluded,missing)
        words=words+extra
        columns,pins,answers=planes(graph,words)
    n=len(words)
    values=transpose(answers,n)
    gates=transpose(columns[len(graph["inputs"]):],n)
    patterns=list(zip(*(transpose(bank,n) for bank in pins), strict=True))
    valid=int.from_bytes(bytes([1])*len(graph["nodes"]),"little")
    logic=int.from_bytes(bytes(t["op"]!="sbuf" for t in graph["nodes"]),"little")
    maj=int.from_bytes(bytes(t["op"]=="smaj" for t in graph["nodes"]),"little")
    width=len(graph["outputs"])
    all_out=int.from_bytes(bytes([1])*width,"little")
    # Among equal output flips prefer pairs where a single changed input
    # propagates to many outputs. These expose long dependencies.
    best=(-1,False,-1)
    order=[]
    for j,b in enumerate(values):
        for i in range(j):
            changes=(values[i]^b).bit_count()
            if changes<best[0]:
                continue
            score=(changes,(words[i]^words[j]).bit_count()==1,(gates[i]^gates[j]).bit_count())
            if score>best:
                best=score
                order=[i,j]
    if not order:
        raise ValueError("fewer than two distinct inputs available for qualification")
    rise=fall=0
    seen=[0]*7

    def transition(i,j):
        a,b,c=patterns[i]
        x,y,z=patterns[j]
        da,db,dc=a^x,b^y,c^z
        mixed=((da&db&(a^b))|(da&dc&(a^c))|(db&dc&(b^c)))
        flip=gates[i]^gates[j]
        single=logic&flip&~((da&db)|(db&dc)|(da&dc))
        return (flip&gates[i],flip&gates[j],valid&~(flip|gates[i]),gates[i]&gates[j],
                mixed,single,single&maj)

    available=set(range(n))
    limit=count if count is not None else max(6,width+1)
    # In tiny domains reserve unused examples of each polarity when possible.
    # A two-input XOR can train on a repeated pair and still leave two inputs.
    protect=not excluded and len(words)==1<<len(graph["launch"])
    remaining=(1<<n)-1
    evidence=[a for v in answers for a in (v,v^remaining) if a.bit_count()>=2]
    while True:
        i,j=order[-2:]
        available.discard(i)
        available.discard(j)
        remaining&=~((1<<i)|(1<<j))
        rise|=values[j]&~values[i]
        fall|=values[i]&~values[j]
        seen=[a|b for a,b in zip(seen,transition(i,j),strict=True)]
        missing=all_out&~(rise|fall)
        if len(order)>=limit or (count is None and len(order)>=6 and not missing):
            break
        pool=available
        if protect:
            last_witness={v.bit_length()-1 for a in evidence
                          if (v:=a&remaining).bit_count()==1}
            safe=available-last_witness
            if safe or not missing:
                pool=safe
        if not pool:
            pool=set(order)-{j}
        def score(k):
            flip=values[j]^values[k]
            new=(values[j]&~fall)|(values[k]&~rise)
            features=transition(j,k)
            fresh=sum(w*(x&~y).bit_count() for x,y,w in zip(features,seen,(2,2,1,1,4,4,8),strict=True))
            return ((flip&missing).bit_count(),(flip&new).bit_count(),fresh,flip.bit_count(),-k)
        order.append(max(pool,key=score))
    rows=[]
    for j in order:
        answer,bits,_=evaluate(graph,words[j])
        if (any((column>>j)&1!=x for column,x in zip(columns,bits,strict=True))
                or sum(((v>>j)&1)<<i for i,v in enumerate(answers))!=answer):
            raise ValueError("packed and scalar graph evaluations disagree")
        rows.append((words[j],answer))
    verify_outputs(graph,rows)
    return rows,len(extra)
