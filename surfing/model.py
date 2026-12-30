"""Replay dual-rail pulse arrivals on a levelized arithmetic graph in ps."""

import argparse
from bisect import bisect_right
from collections import Counter
from functools import cache
import importlib.util
from itertools import product
import json
from math import isfinite
from pathlib import Path
import sys
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[2]
PHYSICAL = ROOT / "wave-physical/surfing"
ARRAY = ROOT / "wave-array/surfing/graph.py"
ARITY = {"sbuf": 1, "sxor": 2, "sand": 2, "smaj": 3, "sxor3": 3}


@cache
def arithmetic():
    spec = importlib.util.spec_from_file_location("pulse_graph", ARRAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Pulse(NamedTuple):
    bit: int
    rise_ps: float
    width_ps: float

    @property
    def fall(self):
        return self.rise_ps + self.width_ps


def vector(raw, count, *, positive=False):
    values = [raw] * count if isinstance(raw, (int, float)) else list(raw)
    if len(values) != count or not all(isfinite(x) and (not positive or x > 0) for x in values):
        raise ValueError(f"expected {count} finite {'positive ' if positive else ''}times or scales")
    return values


def validate(graph, cells):
    table = {}
    for row in cells["cells"]:
        op, bits, load = key = row["op"], row["pattern"], row["fanout"]
        if row.get("failures"):
            raise ValueError(f"failed characterization at {key}")
        x = row["phase_ps"]
        if (key in table or ARITY.get(op) != len(bits) or set(bits) - set("01") or
                load not in (1, 2) or len(x) < 2 or not all(map(isfinite, x)) or
                any(a >= b for a, b in zip(x, x[1:]))):
            raise ValueError(f"invalid or duplicate curve {key}")
        if len(row["delay_ps"]) != len(x) or len(row["width_ps"]) != len(x):
            raise ValueError(f"truncated curve {key}")
        vector(row["delay_ps"], len(x), positive=True)
        vector(row["width_ps"], len(x), positive=True)
        if "skew_limit_ps" in row:
            if not 0 <= row["skew_limit_ps"] < float("inf"):
                raise ValueError(f"invalid skew limit {key}")
            for k in ("delay_per_ps", "width_per_ps"):
                if len(row[k]) != len(bits):
                    raise ValueError(f"missing skew coefficient {key}")
                vector(row[k], len(bits))
        vector([row["unassisted_ps"], row["unassisted_width_ps"], row["recovery_ps"]],
               3, positive=True)
        if not 0 <= row["min_overlap_ps"] < float("inf"):
            raise ValueError(f"invalid overlap {key}")
        if "width_test_ps" in row:
            widths = row["width_test_ps"]
            mask = row["width_pass"]
            valid = [v for v, ok in zip(widths, mask, strict=True) if ok]
            if (not valid or any(not 0 < w < float("inf") for w in widths) or
                    any(a >= b for a, b in zip(widths, widths[1:])) or
                    any(not ok and valid[0] <= v <= valid[-1] for v, ok in zip(widths, mask))):
                raise ValueError(f"missing or disjoint passing pulse widths {key}")
            row = dict(row, width_range=(valid[0], valid[-1]))
        table[key] = row

    sources, nodes, outputs = graph["inputs"], graph["nodes"], graph["outputs"]
    if not nodes or not sources or list(sources) != list(range(len(sources))):
        raise ValueError("expected a nonempty graph with densely numbered sources")
    bits = graph.get("input_bits", sources)
    if (len(bits) != len(sources) or any(type(b) is not int for b in bits)
            or set(bits) != set(range(len(set(bits))))):
        raise ValueError("input_bits must map each TX to a contiguous word bit")
    levels = [0] * len(sources)
    loads = Counter(pin for gate in nodes for pin in gate["args"])
    for gate in nodes:
        node, op, args, level = (gate[k] for k in ("id", "op", "args", "level"))
        if (type(node) is not int or type(level) is not int or node != len(levels)
                or level < levels[-1] or len(args) != ARITY.get(op)
                or any(type(a) is not int or not 0 <= a < node or levels[a] + 1 != level for a in args)):
            raise ValueError(f"invalid topology at node {node}")
        levels.append(level)
        for pattern in product("01", repeat=len(args)):
            key = op, "".join(pattern), max(1, loads[node])
            if key not in table:
                raise ValueError(f"missing cell curve {key} at node {node}")
    if (not outputs or len(set(outputs)) != len(outputs) or levels[-1] != graph["depth"]
            or any(type(n) is not int or not 0 <= n < len(levels)
                   or levels[n] != levels[-1] for n in outputs)):
        raise ValueError("all output pins must be distinct and at the final stage")
    return table, loads


def pulse_train(timing, count, depth):
    """Extend the last measured pulse and its width by integer periods."""
    period = timing["period_ps"]
    rows = timing["pulses"][:count]
    if not rows or not 0 < period < float("inf"):
        raise ValueError("expected timing pulses at a positive period")
    starts, ends = [], []
    for i in range(count):
        if i < len(rows):
            current = vector(rows[i]["rise_ps"], depth)
            widths = vector(rows[i]["width_ps"], depth, positive=True)
        else:
            current = [v + period * (i - len(rows) + 1) for v in starts[len(rows)-1]]
        if ends and any(a <= b for a, b in zip(current, ends[-1])):
            raise ValueError(f"missing timing low interval at launch {i}")
        starts.append(current)
        ends.append([x + w for x, w in zip(current, widths)])
    return starts


def response(row, phase, assist):
    x = row["phase_ps"]
    if not assist or not x[0] <= phase <= x[-1]:
        return row["unassisted_ps"], row["unassisted_width_ps"]
    j = min(bisect_right(x, phase), len(x)-1)
    f = (phase - x[j-1]) / (x[j] - x[j-1])
    delay, width = row["delay_ps"], row["width_ps"]
    return (delay[j-1] + f * (delay[j] - delay[j-1]),
            width[j-1] + f * (width[j] - width[j-1]))


def enable(op, pulses):
    """Select the first conducting branch and its common high interval."""
    ones = sum(p.bit for p in pulses)
    if op == "smaj":
        bit = int(ones >= 2)
        active = sorted((i for i, p in enumerate(pulses) if p.bit == bit),
                        key=lambda i: pulses[i].rise_ps)[:2]
    else:
        bit = int(ones == 2) if op == "sand" else ones % 2
        active = range(len(pulses))
    start = max(pulses[i].rise_ps for i in active)
    return bit, start, min(pulses[i].fall for i in active) - start, active


class Checks:
    def __init__(self):
        self.margins = {}
        self.limits = {}
        self.errors = Counter()
        self.bad = set()
        self.first = None

    def check(self, name, margin, launch, node, *, strict=False):
        if name not in self.margins or margin < self.margins[name]:
            self.margins[name] = margin
            self.limits[name] = {"launch": launch, "node": node}
        if margin < 0 or strict and margin == 0:
            self.reject(name, launch, node, margin)

    def reject(self, name, launch, node, margin=None):
        self.bad.add(launch)
        self.errors[name] += 1
        if self.first is None or launch < self.first["launch"]:
            self.first = dict(check=name, launch=launch, node=node, margin_ps=margin)


def receive(checks, receiver, outputs, pins, period):
    """Match each sample to a settled pulse by time, even if all data bits repeat."""
    params = {}
    for name in ("min_width_ps", "min_gap_ps", "max_settle_ps", "min_contamination_ps"):
        params[name] = vector(receiver[name], len(pins))
        if min(params[name]) < 0:
            raise ValueError(f"negative receiver requirement {name}")
    capture = receiver["capture_ps"]
    if not isfinite(capture):
        raise ValueError("nonfinite capture time")
    ids = [[] for _ in outputs]
    for j, node in enumerate(pins):
        settle = params["max_settle_ps"][j]
        earliest = params["min_contamination_ps"][j]
        if settle < earliest:
            raise ValueError("receiver settles before contamination")
        arrivals = [x["rise_ps"][j] for x in outputs]
        events = sorted((t + settle, i) for i, t in enumerate(arrivals))
        for i, rise in enumerate(arrivals):
            sample = capture + i * period
            checks.check("rx_width", outputs[i]["width_ps"][j] - params["min_width_ps"][j], i, node)
            checks.check("setup", sample - (rise + settle), i, node)
            if i:
                prev_fall = arrivals[i-1] + outputs[i-1]["width_ps"][j]
                checks.check("rx_gap", rise - prev_fall - params["min_gap_ps"][j], i, node)
                checks.check("hold", rise + earliest - (sample - period), i, node)
            k = bisect_right(events, (sample, len(outputs)))
            selected = events[k-1][1] if k else None
            ids[i].append(selected)
            if selected != i:
                checks.reject("launch_index", i, node)
    return ids


def replay(graph, cells, timing, inputs, *, assist=True, scale=None, skew=None,
           receiver=None, trace=False):
    """Bound a launch-synchronous burst. After a violation, times are diagnostic only."""
    if cells["corner"] != timing["corner"] or not inputs:
        raise ValueError("expected matching corners and a nonempty input stream")
    table, loads = validate(graph, cells)
    period = timing["period_ps"]
    ns = len(graph["inputs"])
    mapping = graph.get("input_bits", graph["inputs"])
    word_width = max(mapping) + 1
    size = ns + len(graph["nodes"])
    individual = timing.get("per_node", False)
    taps = pulse_train(timing, len(inputs), size if individual else graph["depth"])
    gain = vector(1 if scale is None else scale, size, positive=True)
    skew = vector(0 if skew is None else skew, size)
    checks = Checks()
    outputs, history = [], []
    previous = [None] * size
    outside, earliest, latest = 0, float("inf"), -float("inf")
    for i, item in enumerate(inputs):
        word = item["word"]
        if type(word) is not int or not 0 <= word < (1 << word_width):
            raise ValueError(f"word outside {word_width}-bit input range")
        rises = vector(item["rise_ps"], ns)
        widths = vector(item["width_ps"], ns, positive=True)
        pulses = [Pulse((word >> b) & 1, rises[k], widths[k]) for k, b in enumerate(mapping)]
        for gate in graph["nodes"]:
            node, op = gate["id"], gate["op"]
            column = node if individual else gate["level"] - 1
            args = [pulses[a] for a in gate["args"]]
            pattern = "".join(str(p.bit) for p in args)
            row = table[op, pattern, max(1, loads[node])]
            bit, trigger, overlap, active = enable(op, args)
            tap = taps[i][column]
            phase = trigger - (tap + skew[node])
            earliest, latest = min(earliest, phase), max(latest, phase)
            if assist:
                before = tap - taps[i-1][column] if i else period
                after = taps[i+1][column] - tap if i+1 < len(inputs) else period
                checks.check("phase", min(before/2 + phase, after/2 - phase), i, node, strict=True)
            outside += not row["phase_ps"][0] <= phase <= row["phase_ps"][-1]
            delay, width = response(row, phase, assist)
            if "skew_limit_ps" in row:
                for j in active:
                    lead = min(row["skew_limit_ps"], trigger - args[j].rise_ps)
                    delay += lead * row["delay_per_ps"][j]
                    width += lead * row["width_per_ps"][j]
                if min(delay, width) <= 0:
                    raise ValueError(f"nonpositive skew-adjusted response at {node}")
            event = Pulse(bit, trigger + gain[node] * delay, gain[node] * width)
            checks.check("overlap", overlap - gain[node] * row["min_overlap_ps"], i, node)
            if "width_range" in row:
                low, high = row["width_range"]
                checks.check("input_width", min(min(p.width_ps for p in args) - gain[node] * low,
                                                gain[node] * high - max(p.width_ps for p in args)),
                             i, node)
            if i:
                end, reset, fall = previous[node]
                checks.check("separation", min(p.rise_ps for p in args) - end, i, node)
                checks.check("recovery", trigger - reset, i, node)
                checks.check("output_gap", event.rise_ps - fall, i, node, strict=True)
            previous[node] = (max(p.fall for p in args),
                              trigger + gain[node] * row["recovery_ps"], event.fall)
            pulses.append(event)
        pins = [pulses[n] for n in graph["outputs"]]
        result = sum(p.bit << j for j, p in enumerate(pins))
        expected = item["expected"] if "expected" in item else arithmetic().reference(graph["name"], word)
        if not 0 <= expected < 1 << len(pins):
            raise ValueError("expected word outside output range")
        if result != expected:
            pin = next(j for j in range(len(pins)) if (result ^ expected) >> j & 1)
            checks.reject("wrong", i, graph["outputs"][pin])
        outputs.append(dict(word=result, rise_ps=[p.rise_ps for p in pins],
                            width_ps=[p.width_ps for p in pins]))
        if trace:
            history.append([p._asdict() for p in pulses])

    ids = None if receiver is None else receive(checks, receiver, outputs, graph["outputs"], period)
    result = dict(name=graph["name"], corner=timing["corner"], period_ps=period,
                  launches=len(inputs), passed=not checks.bad, good=len(inputs)-len(checks.bad),
                  assist=assist, outputs=outputs, first_failure=checks.first, errors=dict(checks.errors),
                  margins_ps=checks.margins, limiting=checks.limits, outside_table=outside,
                  phase_ps=[earliest, latest], sampled_ids=ids)
    if trace:
        result["trace"] = history
    return result


def main():
    from .native import words
    from .operating import nominal, PROFILES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", choices=arithmetic().WIDTHS, default="tile")
    parser.add_argument("--corner", choices=("tt", "ff", "ss"), default="tt")
    parser.add_argument("--launches", type=int, default=64)
    parser.add_argument("--tables", choices=("cells", "fitted"), default="cells")
    parser.add_argument("--profile", choices=PROFILES, default="short")
    parser.add_argument("--off", action="store_true", help="disable fast assistance")
    parser.add_argument("--cycles", type=int, help="defaults to 2 for dot4 and tile, 1 otherwise")
    parser.add_argument("--phase-ps", type=float, default=0)
    parser.add_argument("--period-ps", type=float, help="change spacing with fixed measured insertions")
    parser.add_argument("--trace", action="store_true", help="include per-node pulses and capture IDs")
    args = parser.parse_args()
    try:
        graph = arithmetic().build(args.graph)
        if args.cycles is None:
            args.cycles = 2 if args.graph in ("tile", "dot4") else 1
        cells = json.loads((PHYSICAL / args.tables / f"{args.corner}.json").read_bytes())
        timing, inputs, rx = nominal(graph, args.corner, words(graph, args.launches), profile=args.profile,
                                     period_ps=args.period_ps, capture_cycles=args.cycles,
                                     phase_ps=args.phase_ps)
        result = replay(graph, cells, timing, inputs, receiver=rx, assist=not args.off, trace=args.trace)
        result.update(receiver=rx, tables=args.tables, measured_period_ps=timing["measured_period_ps"],
                      profile=args.profile)
        if not args.trace:
            del result["outputs"], result["sampled_ids"]
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
