"""Measure settled rail selections and single-input propagation between launches."""

from .model import evaluate


def paths(graph):
    """Classify gates by unequal incoming logic depth, ignoring padding relays."""
    depth=[0]*len(graph["inputs"])
    asymmetric=[]
    for n in graph["nodes"]:
        incoming=[depth[i] for i in n["args"]]
        asymmetric.append(max(incoming)!=min(incoming))
        depth.append(max(incoming)+(n["op"]!="sbuf"))
    return asymmetric,max(depth)


def coverage(graph,rows):
    ni=len(graph["inputs"])
    nodes=graph["nodes"]
    asymmetric,maximum=paths(graph)
    histories=[0]*(ni+len(nodes))
    patterns=[0]*len(nodes)
    one_pin=[0]*len(nodes)
    opposite=set()
    longest=carry=rise=fall=0
    transitions=[]
    last=None
    for word,answer in rows:
        check,bits,operands=evaluate(graph,word)
        if check!=answer:
            raise ValueError("coverage requires matching expected outputs")
        for i,current in enumerate(operands):
            patterns[i]|=1<<current
        if last is not None:
            previous_word,prior,old,prev=last
            rise|=answer&~prior
            fall|=prior&~answer
            for w,(a,b) in enumerate(zip(old,bits,strict=True)):
                histories[w]|=1<<((a<<1)|b)
            depth=[0]*ni
            carries=[0]*ni
            for i,n in enumerate(nodes):
                a,b=prev[i],operands[i]
                diff=a^b
                chain=maj=0
                if a&~b and b&~a:
                    opposite.add(i)
                # A single changed gate pin has a unique observable influence
                # only when the result changes. Relays extend the same path.
                if diff.bit_count()==1 and bits[n["id"]]!=old[n["id"]]:
                    src=n["args"][diff.bit_length()-1]
                    chain=depth[src]+(n["op"]!="sbuf")
                    maj=carries[src]+(n["op"]=="smaj") if n["op"] in ("sbuf","smaj") else 0
                    if n["op"]!="sbuf":
                        one_pin[i]|=diff
                depth.append(chain)
                carries.append(maj)
            longest=max(longest,max(depth))
            carry=max(carry,max(carries))
            transitions.append(dict(output_flips=(answer^prior).bit_count(),
                     changed_wires=sum(x!=y for x,y in zip(bits,old,strict=True)),
                     changed_inputs=(word^previous_word).bit_count(),
                     sensitized_logic_depth=max(depth),majority_chain=max(carries)))
        last=word,answer,bits,operands
    def gate_counts(indices):
        return dict(gates=len(indices),opposing_gates=sum(i in opposite for i in indices),
                    isolated_pins=sum(one_pin[i].bit_count() for i in indices),
                    pin_slots=sum(len(nodes[i]["args"]) for i in indices if nodes[i]["op"]!="sbuf"),
                    operand_patterns=sum(patterns[i].bit_count() for i in indices),
                    operand_pattern_slots=sum(1<<len(nodes[i]["args"]) for i in indices))
    kinds=sorted({n["op"] for n in nodes})
    return dict(output_rises=rise.bit_count(),output_falls=fall.bit_count(),
                wire_transitions=sum(x.bit_count() for x in histories),
                wire_transition_slots=4*len(histories),
                toggled_wires=sum(bool(x&6) for x in histories),wires=len(histories),
                wire_transition_counts={f"{j:02b}":sum((x>>j)&1 for x in histories) for j in range(4)},
                **gate_counts(range(len(nodes))),
                asymmetric=gate_counts([i for i,k in enumerate(asymmetric) if k]),
                per_op={op:gate_counts([i for i,n in enumerate(nodes) if n["op"]==op]) for op in kinds},
                max_logic_depth=maximum,longest_sensitized_logic=longest,longest_majority_chain=carry,
                transitions=transitions)
