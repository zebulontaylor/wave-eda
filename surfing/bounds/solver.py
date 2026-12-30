"""Check independent waves with bounded cell gains and bounded loaded pulse arrivals."""

from functools import cache
from itertools import product

from ..model import validate
from .change import Change
from .clock import gains, loaded
from .transfer import Curve, UNIT, branches, ceil, fixed, floor


class Checks:
    strict = {"phase", "output_gap", "timing_gap", "hold",
              "window_trigger", "window_fall", "window_reset"}

    def __init__(self):
        self.worst = {}
        self.outside = set()
        self.clipped = set()

    def check(self, name, ticks, node):
        if name not in self.worst or ticks < self.worst[name][0]:
            self.worst[name] = (ticks, node)
        if ticks < 0:
            if name == "table":
                self.outside.add(node)
            if name == "clip":
                self.clipped.add(node)

    def result(self):
        uncertain = sorted(k for k, (t, _) in self.worst.items() if k != "clip" and
                           (t < 0 or (t == 0 and k in self.strict)))
        return dict(bounded=not uncertain, inconclusive=uncertain,
                    margins_ps={k: v/UNIT for k, (v, _) in self.worst.items() if k != "clip"},
                    limiting={k: n for k, (_, n) in self.worst.items() if k != "clip"},
                    outside_table_nodes=len(self.outside), clipped_nodes=len(self.clipped),
                    max_clip_excess_ps=max(0, -self.worst.get("clip", (0,))[0])/UNIT)


def needed_ppm(deficit, narrow):
    return max(0, (deficit*UNIT + narrow-1)//narrow)


def evaluate(op, load, inputs, stage, gain, curves, period, change=None, quarter_window=False):
    """Check all rail patterns and compare independent prior and current waves."""
    check = Checks()
    dest = [None, None]
    trigger_lo = reset = None
    needs = [0] * len(inputs)
    hop, tap = stage.hop, stage.leaf
    for args in product(*(enumerate(rails) for rails in inputs)):
        pattern, pins = zip(*args)
        if None in pins:
            continue
        row = curves[op, pattern, load]
        if row.width:
            low, high = row.width
            check.check("input_width", min(min(p.narrow for p in pins) - ceil(low, gain[1]),
                                           floor(high, gain[0]) - max(p.wide for p in pins)), None)
        for bit, i, earlier, later in branches(op, pattern):
            active = (i,) + earlier
            # When all three majority inputs agree, the unused pin cannot
            # precede the second agreeing rise. Include ties in both orders.
            lo = max(pins[j].early for j in active)
            hi = min(pins[j].late for j in (i,) + later)
            if lo > hi:
                continue
            start, end = lo-hop[1]-tap[1], hi-hop[0]-tap[0]
            # A neighboring assist midpoint averages two local leaf
            # delays, still within tap. A change of frame between waves
            # can shift that midpoint by another half origin span.
            check.check("phase", (period - stage.span)//2 + min(start, -end), None)
            check.check("table", min(start-row.knots[0], row.knots[-1]-end), None)
            if row.clip and earlier:
                check.check("clip", row.clip - hi + min(pins[j].early for j in earlier), None)
            required = ceil(row.overlap, gain[1])
            for j in active:
                duration = pins[j].narrow if j == i else pins[j].fall_lo - hi
                check.check("overlap", duration - required, None)
                if duration < required:
                    needs[j] = max(needs[j], needed_ppm(required-duration, pins[j].narrow))
            box = row.response(lo, hi, earlier, pins, tap, gain, hop)
            ready = hi + ceil(row.recovery, gain[1])
            if change is not None:
                box, ready = change.apply(box, ready)
            trigger_lo = lo if trigger_lo is None else min(trigger_lo, lo)
            reset = ready if reset is None else max(reset, ready)
            dest[bit] = box if dest[bit] is None else dest[bit].hull(box)
    all_pins = [p for pair in inputs for p in pair if p]
    first, last = min(p.early for p in all_pins), max(p.fall_hi for p in all_pins)
    outputs = [p for p in dest if p]
    check.check("separation", period - stage.prev_span + first - last, None)
    check.check("recovery", period - stage.prev_span + trigger_lo - reset, None)
    check.check("output_gap", period - stage.span + min(p.early for p in outputs) -
                max(p.fall_hi for p in outputs), None)
    if quarter_window:
        # The slice allocates each wave the interval between successive
        # assist edges shifted earlier by P/4. Trigger and reset use the
        # input tap's frame, output fall uses the current tap's frame.
        cut = 3*period//4 + tap[0]
        check.check("window_trigger", period//4 + trigger_lo - hop[1] - tap[1], None)
        check.check("window_reset", cut + hop[0] - stage.prev_span - reset, None)
        check.check("window_fall", cut - stage.span - max(p.fall_hi for p in outputs), None)
    return tuple(dest), check.worst, needs


def bound(graph, cells, chain, io, *, data_ppm=0, timing_ppm=0, cycles=None,
          grouped=False, extend_ppm=None, changes=None, trace=False, quarter_window=False):
    """Return ps lower margins for the two specified variation budgets.

    Each extend_ppm entry stretches one gate or operation's high time
    without changing its rise. Use changes for interval perturbations
    on individual gate IDs. Trace adds per-gate margins in ps, per-rail
    boxes in integer ticks and pulse extension targets in ppm. The
    optional quarter_window also checks the slice's earlier deadlines.
    """
    if cells["corner"] != chain["corner"]:
        raise ValueError("cell and timing corners differ")
    if cycles is None:
        cycles = 2 if graph["name"] in ("dot4", "tile") else 1
    if type(cycles) is not int or cycles < 1:
        raise ValueError("expected a positive integer capture latency")
    table, loads = validate(graph, cells)
    curves = {(op, tuple(map(int, pattern)), load): Curve(row)
              for (op, pattern, load), row in table.items()}
    gain = gains(data_ppm)
    period, tx, taps, gap = loaded(graph, chain, io, gain, gains(timing_ppm), grouped)

    extension = {} if extend_ppm is None else extend_ppm
    valid = set(g["op"] for g in graph["nodes"]) | set(g["id"] for g in graph["nodes"])
    if not extension.keys() <= valid or any(type(v) is not int or v < 0 for v in extension.values()):
        raise ValueError("expected a nonnegative width extension per operation or gate ID")

    effects = {} if changes is None else changes
    if extension and effects:
        raise ValueError("choose fixed extensions or interval changes")
    if not effects.keys() <= {g["id"] for g in graph["nodes"]}:
        raise ValueError("expected changes by gate ID")
    for effect in effects.values():
        if not isinstance(effect, Change):
            raise ValueError("expected a Change per modified gate")
        effect.validate()

    @cache
    def transfer(op, load, inputs, stage, extra):
        return evaluate(op, load, inputs, taps[stage-1], gain, curves, period, extra, quarter_window)

    checks = Checks()
    checks.check("timing_gap", gap, None)
    local, required = {}, {}
    wires = [(tx, tx)] * len(graph["inputs"])
    for gate in graph["nodes"]:
        node = gate["id"]
        args = tuple(wires[p] for p in gate["args"])
        width = extension.get(node, extension.get(gate["op"], 0))
        extra = Change(width, width) if width else effects.get(node)
        rails, margins, needs = transfer(gate["op"], max(1, loads[node]), args, gate["level"], extra)
        wires.append(rails)
        if trace:
            for pin, need in zip(gate["args"], needs):
                if need:
                    required[pin] = max(required.get(pin, 0), need)
            local[node] = {k: v/UNIT for k, (v, _) in margins.items()}
        for key, (limit, _) in margins.items():
            checks.check(key, limit, node)
    transfer.cache_clear()

    narrow, gap, settle, change = (fixed(io[k]) for k in
        ("min_width_ps", "min_gap_ps", "max_settle_ps", "min_contamination_ps"))
    if min(narrow, gap, settle, change) < 0 or settle < change:
        raise ValueError("invalid RX envelope")
    for node in graph["outputs"]:
        pins = [taps[-1].absolute(p) for p in wires[node] if p]
        low, high = min(p.early for p in pins), max(p.late for p in pins)
        width = min(p.narrow for p in pins)
        deficit = ceil(narrow, gain[1]) - width
        checks.check("rx_width", -deficit, node)
        if trace and deficit > 0:
            required[node] = needed_ppm(deficit, width)
        checks.check("rx_gap", period + low - max(p.fall_hi for p in pins) - ceil(gap, gain[1]), node)
        checks.check("setup", cycles*period - high - ceil(settle, gain[1]), node)
        # Strict hold and setup together bracket the intended launch even
        # when two consecutive rails are identical.
        checks.check("hold", low + floor(change, gain[0]) - (cycles-1)*period, node)
    report = dict(name=graph["name"], corner=chain["corner"], depth=graph["depth"],
                  period_ps=chain["period_ps"], cycles=cycles, data_ppm=data_ppm,
                  timing_ppm=timing_ppm, grouped=grouped, **checks.result())
    if extension:
        report["extend_ppm"] = extension
    if effects:
        report["changes"] = {k: v._asdict() for k, v in effects.items()}
    if quarter_window:
        report["quarter_window"] = True
    if trace:
        for gate in graph["nodes"]:
            node, stage = gate["id"], taps[gate["level"] - 1]
            wires[node] = tuple(stage.absolute(p) if p else None for p in wires[node])
        report.update(wires=wires, gates=local, needed_ppm=required)
    return report
