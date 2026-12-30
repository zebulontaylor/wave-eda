"""Pack Python surfing graphs and pulse tables for the C++17 solver."""

from collections import Counter
import ctypes as c
from functools import cache
from itertools import product
from math import isfinite
from pathlib import Path
import os


DEFAULT_DIR = Path(__file__).resolve().parents[2] / "build" / "surfing"
LIB = Path(os.environ.get("SURFING_NATIVE_DIR", DEFAULT_DIR)).resolve() / "pulses.so"
ARITY = {"sbuf": 1, "sand": 2, "sxor": 2, "smaj": 3, "sxor3": 3}
OP = tuple(ARITY)
I, D = c.c_int32, c.c_double


class Gate(c.Structure):
    _fields_ = [("op", I), ("stage", I), ("arg", I * 3), ("row", I * 8),
                ("scale", D), ("skew", D)]


class Point(c.Structure):
    _fields_ = [("phase", D), ("delay", D), ("width", D)]


class Curve(c.Structure):
    _fields_ = [("offset", I), ("length", I), ("off", D), ("off_width", D),
                ("recovery", D), ("overlap", D), ("low", D), ("high", D),
                ("clip", D), ("delay_coeff", D*3), ("width_coeff", D*3)]


def finite(x):
    value = float(x)
    if not isfinite(value):
        raise ValueError("Pulse table values and times must be finite")
    return value


def positive(x):
    value = finite(x)
    if value <= 0:
        raise ValueError("Expected a positive pulse parameter")
    return value


def curves(cells):
    index, rows, points = {}, [], []
    for row in cells["cells"]:
        op, pattern, load = row["op"], row["pattern"], row["fanout"]
        key = op, pattern, load
        if row.get("failures"):
            raise ValueError(f"Cell characterization failed for {key}")
        if key in index or op not in ARITY or load not in (1, 2):
            raise ValueError(f"Duplicate or unsupported cell row {key}")
        if len(pattern) != ARITY[op] or set(pattern) - set("01"):
            raise ValueError(f"Invalid input pattern {pattern}")
        index[key] = len(rows)
        start = len(points)
        for x, d, w in zip(row["phase_ps"], row["delay_ps"], row["width_ps"], strict=True):
            x = finite(x)
            if start < len(points) and x <= points[-1].phase:
                raise ValueError(f"Unordered phase table {key}")
            points.append(Point(x, positive(d), positive(w)))
        overlap = finite(row["min_overlap_ps"])
        if len(points) - start < 2 or overlap < 0:
            raise ValueError(f"Bad phase or overlap data at {key}")
        low, high = 0, 0
        if "width_test_ps" in row:
            bounds = [positive(x) for x in row["width_test_ps"]]
            valid = row["width_pass"]
            if (not any(valid) or len(valid) != len(bounds) or
                    any(a >= b for a, b in zip(bounds, bounds[1:]))):
                raise ValueError(f"Bad pulse width sweep at {key}")
            left, right = valid.index(True), len(valid)-valid[::-1].index(True)
            if not all(valid[left:right]):
                raise ValueError(f"Disjoint pulse widths at {key}")
            low, high = bounds[left], bounds[right-1]
        clip, coeffs = 0, [(D*3)(), (D*3)()]
        if "skew_limit_ps" in row:
            clip = finite(row["skew_limit_ps"])
            keys = ("delay_per_ps", "width_per_ps")
            if clip < 0 or any(len(row[k]) != len(pattern) for k in keys):
                raise ValueError(f"Bad skew correction at {key}")
            coeffs = [(D*3)(*map(finite, row[k])) for k in keys]
        rows.append(Curve(start, len(points) - start, positive(row["unassisted_ps"]),
                          positive(row["unassisted_width_ps"]), positive(row["recovery_ps"]), overlap,
                          low, high, clip, *coeffs))
    return index, (Curve * len(rows))(*rows), (Point * len(points))(*points)


def topology(graph, index, scale, skew):
    nsrc = len(graph["inputs"])
    total = nsrc + len(graph["nodes"])
    if not nsrc or list(graph["inputs"]) != list(range(nsrc)):
        raise ValueError("Expected densely numbered sources")
    outputs = graph["outputs"]
    if not 1 <= len(outputs) <= 64 or len(set(outputs)) != len(outputs):
        raise ValueError("Expected 1–64 distinct output signals")
    gains = vector(1.0 if scale is None else scale, total, positive)
    shifts = vector(0.0 if skew is None else skew, total, finite)
    levels = [0] * nsrc
    fanout = Counter(arg for gate in graph["nodes"] for arg in gate["args"])
    gates = []
    lookup = {}
    for gate in graph["nodes"]:
        n, op, level, args = (gate[k] for k in ("id", "op", "level", "args"))
        if (n != len(levels) or type(level) is not int or level < levels[-1] or
                len(args) != ARITY.get(op) or any(type(a) is not int or not 0 <= a < n or
                                                levels[a]+1 != level for a in args)):
            raise ValueError(f"Expected level-ordered graph with unit-depth edges at node {n}")
        levels.append(level)
        load = max(1, fanout[n])
        if (op, load) not in lookup:
            try:
                hits = [index[op, "".join(p), load] for p in product("01", repeat=len(args))]
            except KeyError as ex:
                raise ValueError(f"Missing characterized cell {ex.args[0]}") from ex
            lookup[op, load] = (I * 8)(*hits)
        gates.append(Gate(OP.index(op), level-1, (I * 3)(*args), lookup[op, load],
                          gains[n], shifts[n]))
    if (not gates or levels[-1] != graph["depth"] or any(type(pin) is not int or
            not 0 <= pin < total or levels[pin] != levels[-1] for pin in outputs)):
        raise ValueError("Missing graph levels or unbalanced output stage")
    return (Gate * len(gates))(*gates), (I * len(outputs))(*outputs)


def reference(name, value):
    """Independent unsigned arithmetic on packed operands, including all carry bits."""
    if name == "fa":
        return value.bit_count()
    if name == "add2":
        return (value & 3) + (value >> 2)
    if name == "mul2":
        return (value & 3) * (value >> 2)
    if name not in ("dot4", "tile"):
        raise ValueError(f"Unknown arithmetic network {name!r}")
    size = 1 if name == "dot4" else 2
    half = 16 * size
    result = 0
    for i in range(size):
        for j in range(size):
            a, b = value >> (16 * i), value >> (half + 16 * j)
            result |= sum(((a >> k) & 15) * ((b >> k) & 15)
                          for k in range(0, 16, 4)) << (10 * (i * size + j))
    return result


def vector(raw, n, validate):
    if isinstance(raw, (float, int)):
        return [validate(raw)] * n
    if len(raw) != n:
        raise ValueError(f"Expected {n} pulse values")
    return list(map(validate, raw))


def input_bits(graph):
    """Return the logical operand bit driven onto each physical rail pair."""
    bits = graph.get("input_bits", graph["inputs"])
    if (not bits or len(bits) != len(graph["inputs"]) or
            any(type(b) is not int or not 0 <= b < 64 for b in bits) or
            set(bits) != set(range(max(bits) + 1))):
        raise ValueError("Expected 1–64 dense logical bits across the physical TX ports")
    return bits


def waveforms(graph, timing, inputs, *, _src=None):
    """Materialize the measured timing transient before extending the final period."""
    from array import array
    n = len(inputs)
    depth, ports = graph["depth"], len(graph["inputs"])
    if timing.get("per_node"):
        depth = ports + len(graph["nodes"])
    if 2*n*max(ports, depth) >= 1 << 31:
        raise ValueError("Source or timing array exceeds the native index range")
    bits = max(input_bits(graph)) + 1
    period = positive(timing["period_ps"])
    measured = timing["pulses"]
    if not measured or not n:
        raise ValueError("Expected a timing trace and at least one launch")
    # GPU batches can provide an already validated array of absolute
    # input times, laid out as rise[ports], width[ports] for each launch.
    if _src is not None and not isinstance(_src, D * (2*n*ports)):
        raise ValueError("Expected a packed double array of shape (launches, 2, ports)")
    src, taps = array("d"), array("d")
    packed, expected = [], []
    for item in inputs:
        word = item["word"]
        if type(word) is not int or not 0 <= word < 1 << bits:
            raise ValueError(f"Invalid packed word for {bits} inputs")
        packed.append(word)
        expected.append(item["expected"] if "expected" in item else reference(graph["name"], word))
        if not 0 <= expected[-1] < 1 << len(graph["outputs"]):
            raise ValueError("Arithmetic reference does not fit the output bus")
        if _src is None:
            src.extend(vector(item["rise_ps"], ports, finite))
            src.extend(vector(item["width_ps"], ports, positive))
    for row in measured[:n]:
        x = vector(row["rise_ps"], depth, finite)
        w = vector(row["width_ps"], depth, positive)
        if taps and any(v <= taps[-2*depth+j]+taps[-depth+j] for j, v in enumerate(x)):
            raise ValueError("Missing reset interval between successive timing pulses")
        taps.extend(x)
        taps.extend(w)
    if n > len(measured):
        if max(w) >= period:
            raise ValueError("Repeated timing pulses overlap")
        for i in range(1, n - len(measured) + 1):
            taps.extend(t + i * period for t in x)
            taps.extend(w)
    return ((c.c_uint64 * n)(*packed), (c.c_uint64 * n)(*expected),
            (D * len(src)).from_buffer(src) if _src is None else _src,
            (D * len(taps)).from_buffer(taps))


CHECKS = ("separation", "overlap", "recovery", "output_gap", "phase", "rx_width", "rx_gap", "setup", "hold",
          "input_width", "missing", "extra", "wrong", "mixed")
U64 = c.c_uint64
Ptr = c.POINTER


class Pulse(c.Structure):
    _fields_ = [("rise", D), ("width", D), ("rail", I), ("launch", I)]


class Run(c.Structure):
    _fields_ = [("n", I), ("inputs", I), ("nodes", I), ("depth", I), ("outputs", I),
                ("assist", I), ("period", D), ("gates", Ptr(Gate)), ("curves", Ptr(Curve)),
                ("points", Ptr(Point)), ("pins", Ptr(I)), ("words", Ptr(U64)),
                ("expected", Ptr(U64)), ("src", Ptr(D)), ("taps", Ptr(D)),
                ("frozen", Ptr(D)), ("record", Ptr(D)), ("input_bits", Ptr(I))]


class Stats(c.Structure):
    _fields_ = [("minimum", D * len(CHECKS)), ("errors", c.c_int64 * len(CHECKS)),
                ("limit_launch", I*len(CHECKS)), ("limit_node", I*len(CHECKS)),
                ("bad_launch", I), ("bad_node", I), ("bad_kind", I), ("good", I),
                ("bad_time", D), ("bad_margin", D), ("min_delay", D), ("max_delay", D),
                ("min_phase", D), ("max_phase", D), ("fired", c.c_int64), ("outside", c.c_int64)]


@cache
def library():
    lib = c.CDLL(str(LIB))
    lib.replay_native_v4.argtypes = [Ptr(Run), Ptr(D), Ptr(Stats), Ptr(U64), Ptr(U64), Ptr(Pulse)]
    lib.replay_native_v4.restype = I
    return lib


def nullable(x):
    return x if isfinite(x) else None


class Frozen:
    """Store one reference phase per gate and launch for the feedback control."""
    def __init__(self, graph, cells, inputs):
        from . import digest
        self.signature = digest((graph, cells, [row["word"] for row in inputs]))
        self.data = (D * (len(inputs) * len(graph["nodes"])))()


def freeze(graph, cells, timing, inputs):
    """Record the unperturbed assist phase independently of receiver timing."""
    phases = Frozen(graph, cells, inputs)
    replay(graph, cells, timing, inputs, _record=phases)
    return phases


def receiver_params(receiver, m):
    """Pack per-pin minima and settling bounds in receiver order."""
    if receiver is None:
        return None
    limits = [vector(receiver[key], m, finite) for key in
              ("min_width_ps", "min_gap_ps", "max_settle_ps", "min_contamination_ps")]
    if min(map(min, limits)) < 0 or any(a < b for a, b in zip(*limits[2:])):
        raise ValueError("Invalid receiver widths, settle or contamination time")
    return (D * (1+4*m))(finite(receiver["capture_ps"]), *(v for row in zip(*limits) for v in row))


def prepare(graph, cells, timing, inputs, *, assist=True, scale=None, skew=None,
            receiver=None, frozen=None, _record=None, _src=None):
    """Validate pulse data and return the owning ctypes arguments and RX array."""
    if cells["corner"] != timing["corner"]:
        raise ValueError("Timing and data tables use different corners")
    index, table, points = curves(cells)
    gates, pins = topology(graph, index, scale, skew)
    words, expected, src, taps = waveforms(graph, timing, inputs, _src=_src)
    n, m, period = len(inputs), len(pins), timing["period_ps"]
    args = Run(n, len(graph["inputs"]), len(gates), graph["depth"], m, bool(assist),
               period, gates, table, points, pins, words, expected, src, taps)
    args.input_bits = (I * args.inputs)(*input_bits(graph))
    if timing.get("per_node"):
        # For distinct physical leaves use the signal ID as the tap column.
        args.depth = args.inputs + args.nodes
        for node, gate in enumerate(gates, args.inputs):
            gate.stage = node
    if frozen is not None:
        from . import digest
        if (not assist or not isinstance(frozen, Frozen) or
                frozen.signature != digest((graph, cells, [row["word"] for row in inputs]))):
            raise ValueError("Frozen phases require the same graph, cells, words and assistance")
        args.frozen = frozen.data
    if _record is not None:
        args.record = _record.data
    params = receiver_params(receiver, m)
    return args, params


def replay(graph, cells, timing, inputs, *, assist=True, scale=None, skew=None,
           receiver=None, trace=False, frozen=None, _record=None):
    """Replay a finite burst and check every output bit at its own receiver."""
    from time import perf_counter
    start = perf_counter()
    args, params = prepare(graph, cells, timing, inputs, assist=assist, scale=scale,
                           skew=skew, receiver=receiver, frozen=frozen, _record=_record)
    n, m = args.n, args.outputs
    stats = Stats()
    actual, valid = (U64 * n)(), (U64 * n)()
    out = (Pulse * (n*m))() if trace else None
    solve = library().replay_native_v4
    middle = perf_counter()
    status = solve(c.byref(args), params, c.byref(stats), actual, valid, out)
    end = perf_counter()
    if status == -3:
        raise ValueError("Nonpositive or nonfinite adjusted pulse")
    if status:
        raise RuntimeError(f"Native solver failed ({status})")
    return report(graph, cells, timing, inputs, receiver, args, stats, actual, valid, out,
                  1000*(middle-start), 1000*(end-middle))


def report(graph, cells, timing, inputs, receiver, args, stats, actual, valid, out,
           pack_ms, solve_ms):
    """Unpack the same result layout after either CPU or CUDA execution."""
    from hashlib import sha256
    n, m = args.n, args.outputs
    words, expected = args.words, args.expected
    i = stats.bad_launch
    first = None
    if i >= 0:
        first = dict(kind=CHECKS[stats.bad_kind], check=CHECKS[stats.bad_kind], launch=i, node=stats.bad_node,
                     time_ps=nullable(stats.bad_time), margin_ps=nullable(stats.bad_margin),
                     word=words[i], expected=expected[i], observed=actual[i], valid_mask=valid[i])
        if first["check"] == "hold":
            # The offending incoming launch can contaminate the previous sample.
            first["affected_capture"] = i - 1
    result = dict(name=graph["name"], corner=cells["corner"], period_ps=timing["period_ps"],
                  assist=bool(args.assist), depth=graph["depth"], frozen=bool(args.frozen),
                  launches=n, good=stats.good, passed=i < 0,
                  bit_checks=n*m, fired=stats.fired, outside_table=stats.outside,
                  first_error=first, first_failure=first, errors=dict(zip(CHECKS, stats.errors)),
                  margins_ps={k: nullable(v) for k, v in zip(CHECKS[:10], stats.minimum) if isfinite(v)},
                  limiting={k: dict(node=stats.limit_node[j], launch=stats.limit_launch[j])
                            for j, k in enumerate(CHECKS[:10]) if isfinite(stats.minimum[j])},
                  latency_ps=[nullable(stats.min_delay), nullable(stats.max_delay)],
                  phase_ps=[nullable(stats.min_phase), nullable(stats.max_phase)],
                  words_sha256=sha256(c.string_at(words, n*8)).hexdigest(),
                  expected_sha256=sha256(c.string_at(expected, n*8)).hexdigest(),
                  observed_sha256=sha256(c.string_at(actual, n*8)).hexdigest(),
                  pack_ms=pack_ms, solve_ms=solve_ms)
    if out is not None:
        outputs = []
        for bit, pin in enumerate(args.pins[:m]):
            rails = [[], []]
            for j in range(n):
                p = out[n*bit+j]
                if p.rail >= 0:
                    rails[p.rail].append([p.rise, p.rise + p.width])
            outputs.append(dict(id=pin, bit=bit, rails=rails))
        samples = [[out[n*b+j] for b in range(m)] for j in range(n)]
        events = [dict(word=sum(p.rail << b for b, p in enumerate(row)),
                       rise_ps=[p.rise for p in row], width_ps=[p.width for p in row])
                  for row in samples]
        ids = [[p.launch if p.launch >= 0 else None for p in row] for row in samples]
        result.update(sampled_ids=ids if receiver else None, outputs=events, rails=outputs,
                      inputs=inputs, timing=timing, receiver=receiver,
                      observed=actual[:n], valid=valid[:n], expected=expected[:n])
    return result
