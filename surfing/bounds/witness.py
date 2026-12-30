"""Replay opposing static gate gains on the two paths feeding one majority."""

from collections import Counter

from ..model import Pulse, enable, replay
from ..operating import schedule
from .clock import gains
from .transfer import UNIT


NODE = 1649
EARLY = 1604
WORDS = (0, 0x00007FC300003A13)


def cone(graph, node):
    """Include the gate itself and its entire fanin back to the TX bank."""
    first = len(graph["inputs"])
    todo, seen = [node], set()
    while todo:
        pin = todo.pop()
        if pin >= first and pin not in seen:
            seen.add(pin)
            todo.extend(graph["nodes"][pin-first]["args"])
    return seen


def field(graph, ppm):
    low, high = gains(ppm)
    scale = [1.] * (len(graph["inputs"]) + len(graph["nodes"]))
    for pin in cone(graph, NODE):
        scale[pin] = high / UNIT
    for pin in cone(graph, EARLY):
        scale[pin] = low / UNIT
    return scale


def shifts(graph, timing, signs):
    """Apply a static fraction of each gate's least recorded absolute insertion."""
    stages = zip(*[r["rise_ps"] for r in timing["pulses"]])
    offsets = [min(x-r for x, r in zip(stage, timing["root_ps"])) for stage in stages]
    skew = [0.] * len(graph["inputs"])
    for g in graph["nodes"]:
        skew.append(offsets[g["level"]-1] * (signs[g["id"]] - 1))
    return skew


def trial(case, ppm, timing_ppm=0):
    scale = field(case.graph, ppm)
    signs = field(case.graph, timing_ppm)
    return diagnose(case, scale, signs, ppm, timing_ppm)


def diagnose(case, scale, signs, ppm, timing_ppm):
    graph = case.graph
    gate = graph["nodes"][NODE - len(graph["inputs"])]
    if gate["op"] != "smaj" or gate["args"] != [1603, EARLY, 1602]:
        raise ValueError("expected the 14-level fanout tile")
    timing, inputs, rx = schedule(graph, case.chain, case.io, WORDS)
    skew = shifts(graph, timing, signs)
    run = replay(graph, case.cells, timing, inputs, scale=scale, skew=skew, receiver=rx, trace=True)
    pulses = [Pulse(**run["trace"][1][p]) for p in gate["args"]]
    pattern = "".join(str(p.bit) for p in pulses)
    load = Counter(p for g in graph["nodes"] for p in g["args"])[NODE]
    row, = [r for r in case.cells["cells"]
            if (r["op"], r["pattern"], r["fanout"]) == ("smaj", pattern, load)]
    _, trigger, overlap, active = enable(gate["op"], pulses)
    required = row["min_overlap_ps"] * scale[NODE]
    root = timing["root_ps"][1]
    first = run["first_failure"]
    if first:
        first["margin_ps"] = round(first["margin_ps"], 6)
    return dict(data_ppm=ppm, timing_ppm=timing_ppm, passed=run["passed"], first_failure=first,
                outside_table=run["outside_table"], pattern=pattern,
                active_pins=[gate["args"][j] for j in active],
                rise_ps=[round(p.rise_ps-root, 6) for p in pulses],
                width_ps=[round(p.width_ps, 6) for p in pulses],
                phase_ps=round(trigger-skew[NODE]-timing["pulses"][1]["rise_ps"][gate["level"]-1], 6),
                overlap_ps=round(overlap, 6), required_ps=round(required, 6),
                margin_ps=round(overlap-required, 6),
                min_setup_ps=round(run["margins_ps"]["setup"], 6))
