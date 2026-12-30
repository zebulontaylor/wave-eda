"""Replay static SS perturbations at selected sites of the 14-level tile."""

from itertools import combinations
import json

from ..model import Pulse, enable, replay, validate
from ..operating import schedule
from .cases import hashes, load
from .witness import EARLY, NODE, WORDS, cone, diagnose, field, shifts


CUT = (1553, 1554, 1602, 1603, 1604, 1648, 1649, 1650, 1651, 1652,
       1696, 1697, 1698, 1699, 1740, 1751, 1752)
STREAM = (*WORDS, 2**64-1, WORDS[1], 0)

# Fast then slow sites. The three-site example changes gates inside the cut.
SITES = {
    "nominal": ((), ()),
    "three": ((1495, 1554, 1604), ()),
    "seven": ((1423, 1427, 1495), (1233, 1418, 1490, 1550)),
    "data": ((1423, 1427, 1495, 1554, 1604), (513, 1233, 1334, 1418, 1490, 1550, 1602, 1649)),
}


def factors(case, label):
    if label == "strong":
        scale = field(case.graph, 50000)
        for n in CUT:
            scale[n] = 1.
    else:
        fast, slow = SITES[label]
        scale = [1.] * (len(case.graph["inputs"]) + len(case.graph["nodes"]))
        for n in fast:
            scale[n] = .95
        for n in slow:
            scale[n] = 1.05
    return scale, scale if label != "data" else [1.] * len(scale)


def perturb(case, label):
    """Pass the returned keyword arguments to model.replay for any stream."""
    scale, signs = factors(case, label)
    timing, _, _ = schedule(case.graph, case.chain, case.io, WORDS)
    return dict(scale=scale, skew=shifts(case.graph, timing, signs))


def report(case, label):
    scale, signs = factors(case, label)
    return diagnose(case, scale, signs, 50000 if label != "nominal" else 0,
                    50000 if label not in ("data", "nominal") else 0)


def check_subsets(case, label):
    """Test fixed polarities and the same two words. Stop if a smaller subset fails."""
    fast, slow = SITES[label]
    full = fast + slow
    sizes = range(len(full)) if len(full) <= 7 else [len(full)-1]
    count = 0
    margins = []
    for size in sizes:
        for kept in combinations(full, size):
            scale, signs = factors(case, label)
            for n in set(full) - set(kept):
                scale[n] = signs[n] = 1.
            result = diagnose(case, scale, signs, 50000, 0 if label == "data" else 50000)
            if not result["passed"] or result["outside_table"]:
                raise ValueError(f"failing or uncharacterized subset of {label} at {kept}")
            count += 1
            margins.append(result["margin_ps"])
    return dict(count=count, sizes=list(sizes), lowest_target_margin_ps=min(margins))


def clipped(case, trace):
    """Report input head starts exceeding the fitted correction cap through gate 1649."""
    graph = case.graph
    table, loads = validate(graph, case.cells)
    result = {}
    for n in sorted(cone(graph, NODE)):
        gate = graph["nodes"][n-len(graph["inputs"])]
        pins = [Pulse(**trace[i]) for i in gate["args"]]
        pattern = "".join(str(p.bit) for p in pins)
        curve = table[gate["op"], pattern, loads[n]]
        _, trigger, _, active = enable(gate["op"], pins)
        lead = trigger - min(pins[i].rise_ps for i in active)
        if "skew_limit_ps" in curve and lead > curve["skew_limit_ps"]:
            result[n] = round(lead, 6)
    return result


def record(case, label):
    """Inspect the end-to-end stream used to drive the matched transistor cut."""
    pair = report(case, label)
    kwargs = perturb(case, label)

    def run(words):
        timing, inputs, rx = schedule(case.graph, case.chain, case.io, words)
        return replay(case.graph, case.cells, timing, inputs, receiver=rx, trace=True, **kwargs)

    attack = run([WORDS[1]])
    control = run(STREAM)
    row = control["trace"][1]
    if pair["active_pins"] != [EARLY, 1602] or pair["pattern"] != "100":
        raise ValueError("majority path changed")
    cap, = {r["skew_limit_ps"] for r in case.cells["cells"] if r["op"] == "smaj"}
    target_skew = row[1602]["rise_ps"] - row[EARLY]["rise_ps"]
    first = attack["first_failure"]
    if first:
        first["margin_ps"] = round(first["margin_ps"], 6)
    data = dict(pair=pair, single_word_failure=first,
                target_skew_ps=round(target_skew, 6), skew_limit_ps=cap,
                clipped_head_start_ps=clipped(case, row),
                five_word_stream=dict(errors=control["errors"], outside_table=control["outside_table"],
                                      expected_1740=[r[1740]["bit"] for r in control["trace"]]))
    if label in ("three", "seven", "data"):
        data["passing_subsets"] = check_subsets(case, label)
    if label in ("strong", "seven"):
        for k in CUT:
            if kwargs["scale"][k] != 1 or kwargs["skew"][k] != 0:
                raise ValueError("a gate inside the measured cut has a nonzero perturbation")
    if label != "nominal" and pair["first_failure"]["node"] != NODE:
        raise ValueError("unexpected first failure")
    return data


def generate():
    cases = []
    for profile in ("fanout/1.15", "fanout/1.15/2450"):
        case = load("tile", "ss", profile)
        tests = {label: record(case, label) for label in (*SITES, "strong")}
        cases.append(dict(corner="ss", profile=profile, period_ps=case.chain["period_ps"],
                          sha256=hashes(case), tests=tests))
    return dict(cut=CUT, words=WORDS, stream=STREAM, fast_slow_sites=SITES, cases=cases)


if __name__ == "__main__":
    print(json.dumps(generate(), indent=2, allow_nan=False))
