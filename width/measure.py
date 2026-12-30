"""Measure isolated launches and check the same stream at a requested cadence."""

import ctypes as ct
from functools import cache
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from replay import cases, engine
from replay.engine import U32, U64

HERE = Path(__file__).resolve().parent
BUILD = HERE.parent / "build/width"
NEVER = 2**64 - 1


class Source(ct.Structure):
    _fields_ = [("clock_fs", U64), ("bit", U32)]


class Wave(ct.Structure):
    _fields_ = [(key, U64) for key in ("first", "last", "output")] + [
        (key, U32) for key in ("first_pin", "last_pin", "transitions", "glitches")]


class NodePeak(ct.Structure):
    _fields_ = [("earliest", U64), ("latest", U64), ("width", U64)] + [
        (key, U32) for key in ("launch", "first_launch", "last_launch")]


@cache
def _library():
    """Reuse the CPU replay ABI and install the compiled library atomically."""
    replay = HERE.parent / "replay"
    sources = [HERE / "sim.cpp", replay / "cpu.cpp"]
    target = BUILD / "cpu.so"
    if not target.exists() or any(p.stat().st_mtime_ns > target.stat().st_mtime_ns
                                  for p in [*sources, replay / "engine.hpp"]):
        BUILD.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as tmp:
            output = Path(tmp) / target.name
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O3", "-fPIC",
                            "-shared", "-pthread", *sources, "-o", output], check=True)
            output.replace(target)
    lib = ct.CDLL(str(target))
    lib.measure_waves.argtypes = [ct.POINTER(engine.Batch), ct.POINTER(Source), ct.POINTER(U64),
                                  U32, U64, ct.POINTER(Wave), ct.POINTER(NodePeak)]
    return lib


def _bounds(circuit):
    """Bound every event by adding the smallest and largest arc per input."""
    bounds = {name: (s.clock_fs + min(s.rise_fs, s.fall_fs),
                     s.clock_fs + max(s.rise_fs, s.fall_fs))
              for name, s in circuit.sources.items()}
    for gate in circuit.nodes:
        states = 1 << len(gate.inputs)
        starts, ends = [], []
        for i, pin in enumerate(gate.inputs):
            delays = gate.delays[i * states:(i + 1) * states]
            starts.append(bounds[pin][0] + min(map(min, delays)))
            ends.append(bounds[pin][1] + max(map(max, delays)))
        bounds[gate.name] = min(starts), max(ends)
    return bounds


def _simulate(circuit, ports, words, origin):
    names = []
    gates, arcs, _, select = engine._layout(circuit, names=names)
    delays = (U32 * len(arcs))(*arcs)
    receivers = (U32 * len(select))(*select)
    sources = (Source * len(ports))(*(Source(s.clock_fs, ports.index(s.port))
                                      for s in circuit.sources.values()))
    data = (U64 * len(words))(*words)
    batch = engine.Batch(sources=len(ports), nodes=len(gates), pins=len(select),
                         gates=ct.addressof(gates), arcs=ct.addressof(delays),
                         select=ct.addressof(receivers), capacity=8)
    while True:
        waves = (Wave * (len(words) - 1))()
        peaks = (NodePeak * len(gates))()
        for peak in peaks:
            peak.earliest = NEVER
        status = _library().measure_waves(ct.byref(batch), sources, data, len(waves),
                                          origin, waves, peaks)
        if status == 0:
            return waves, dict(zip(names, peaks))
        if status != 1:
            raise RuntimeError("Wave replay failed to settle" if status == 2 else "Wave replay failed")
        if batch.capacity >= 65536:
            raise OverflowError("More than 65536 events on one signal in a single wave")
        batch.capacity *= 2


def _launch(wave, pins, index, before, after, digits):
    row = dict(launch=index, from_hex=f"{before:0{digits}x}", to_hex=f"{after:0{digits}x}",
               transitions=wave.transitions, glitches=wave.glitches, width_fs=0,
               first_fs=None, last_fs=None, first_pin=None, last_pin=None,
               first_bit=None, last_bit=None)
    if wave.transitions:
        row.update(first_fs=wave.first >> 2, last_fs=wave.last >> 2,
                   first_pin=pins[wave.first_pin], last_pin=pins[wave.last_pin],
                   first_bit=wave.first & 1, last_bit=wave.last & 1,
                   width_fs=(wave.last >> 2) - (wave.first >> 2))
    return row


def _summarize(launches, top):
    active = [row for row in launches if row["transitions"]]
    earliest = min(active, key=lambda row: row["first_fs"], default=None)
    latest = max(active, key=lambda row: row["last_fs"], default=None)
    seen, witnesses = set(), []
    for row in sorted(active, key=lambda r: -r["width_fs"]):
        pair = row["from_hex"], row["to_hex"]
        if pair not in seen:
            seen.add(pair)
            witnesses.append(row)
            if len(witnesses) == top:
                break
    return dict(observed_width_fs=witnesses[0]["width_fs"] if witnesses else 0,
                pooled_width_fs=latest["last_fs"] - earliest["first_fs"] if active else 0,
                earliest=earliest, latest=latest, witnesses=witnesses,
                transitions=sum(row["transitions"] for row in active),
                glitches=sum(row["glitches"] for row in active),
                active_launches=len(active), quiet_launches=len(launches) - len(active))


def _peak(name, peak, bounds, launches):
    lo, hi = bounds[name]
    if peak.earliest == NEVER:
        return dict(pin=name, observed_width_fs=0, pooled_width_fs=0, bound_width_fs=hi - lo,
                    first_fs=None, last_fs=None, witness=None)
    if not lo <= peak.earliest <= peak.latest <= hi:
        raise RuntimeError(f"{name}: measured event outside the path envelope")
    row = launches[peak.launch]
    return dict(pin=name, observed_width_fs=peak.width, pooled_width_fs=peak.latest - peak.earliest,
                bound_width_fs=hi - lo, first_fs=peak.earliest, last_fs=peak.latest,
                first_launch=launches[peak.first_launch]["launch"],
                last_launch=launches[peak.last_launch]["launch"],
                witness={k: row[k] for k in ("launch", "from_hex", "to_hex")})


def _continuous(circuit, ports, words, answers, period_fs, cycles, phase_fs, previous, origin):
    """Check samples against the actual stream, keeping pending events across launches."""
    if (type(period_fs) is not int or period_fs <= 0 or type(cycles) is not int or cycles < 1
            or type(phase_fs) is not int or cycles * period_fs + phase_fs <= 0):
        raise ValueError("Expected a positive period, latency and capture offset")
    shift = origin if previous is not None else 0
    inputs = {}
    for name, src in circuit.sources.items():
        bit = ports.index(src.port)
        events = []
        last = None if previous is None else (previous >> bit) & 1
        if last is not None:
            events.append((0, last))
        for index, word in enumerate(words):
            value = (word >> bit) & 1
            if value != last:
                events.append((shift + index * period_fs + src.clock_fs, value))
                last = value
        inputs[name] = events
    captures = {}
    for bit, (pin, clock) in enumerate(circuit.receivers.items()):
        first = shift + cycles * period_fs + phase_fs + clock
        captures[pin] = [(first + n * period_fs, n, (word >> bit) & 1)
                         for n, word in enumerate(answers)]
    cap = max(16, 3 * len(words))
    while True:
        try:
            replay = engine.Packed(circuit, [inputs], cap).run(build=BUILD)
            break
        except OverflowError:
            if cap > 32 * len(words):
                raise
            cap *= 2
    end = max(samples[-1][0] for samples in captures.values())
    last = max((events[-1][0] for events in replay.traces[0].values() if events), default=0)
    end = max(end, last)
    result = cases.compare(cases.Case(inputs, captures, end), replay.traces[0])
    if result["first_sample_error"]:
        result["first_sample_error"]["time_fs"] -= shift
    result.update(period_fs=period_fs, capture_cycles=cycles, phase_fs=phase_fs,
                  cancellations=replay.stats["cancellations"])
    return result


def _gaps(circuit, receivers, nodes, period, cycles, phase):
    """Compare isolated extremes to the two capture edges bracketing a wave."""
    setup, hold = [], []
    for row in receivers:
        if row["first_fs"] is None:
            continue
        pin = row["pin"]
        edge = cycles * period + phase + circuit.receivers[pin]
        setup.append(dict(gap_fs=edge - row["last_fs"], pin=pin, launch=row["last_launch"]))
        hold.append(dict(gap_fs=row["first_fs"] - (edge - period), pin=pin, launch=row["first_launch"]))
    return dict(before_capture=min(setup, key=lambda row: row["gap_fs"], default=None),
                after_prior_capture=min(hold, key=lambda row: row["gap_fs"], default=None),
                internal_gap_fs=period - max((row["pooled_width_fs"] for row in nodes), default=0))


def measure(circuit, ports, words, *, top=8, previous=None, period_fs=None, capture_cycles=2,
            phase_fs=0, expected=None):
    """Measure all consecutive pairs, with optional initial state and continuous samples."""
    words = list(words)
    pins = list(circuit.receivers)
    if (not 1 <= len(ports) <= 64 or len(set(ports)) != len(ports)
            or sorted(ports) != sorted(src.port for src in circuit.sources.values())
            or not 1 <= len(pins) <= 64):
        raise ValueError("Expected matching 1–64 bit launch and capture banks")
    if type(top) is not int or top < 1:
        raise ValueError("Expected a positive witness count")
    if not words or (previous is None and len(words) < 2):
        raise ValueError("Expected two input words or a supplied previous word")
    stream = words if previous is None else [previous, *words]
    if len(stream) >= 2**32 or any(type(w) is not int or not 0 <= w < 1 << len(ports)
                                   for w in stream):
        raise ValueError("Invalid launch word or stream length")
    if expected is not None and (len(expected) != len(words) or any(
            type(v) is not int or not 0 <= v < 1 << len(pins) for v in expected)):
        raise ValueError("Expected one valid output word per launch")
    if any(type(s.clock_fs) is not int or s.clock_fs < 0 for s in circuit.sources.values()):
        raise ValueError("Expected nonnegative launch clock times in fs")
    bounds = _bounds(circuit)
    if any(lo < 0 or hi >= 2**61 - 1 for lo, hi in bounds.values()):
        raise ValueError("Invalid path time in fs")
    origin = max(hi for _, hi in bounds.values()) + 1
    waves, peaks = _simulate(circuit, ports, stream, origin)
    start = int(previous is None)
    digits = (len(ports) + 3) // 4
    launches = [_launch(wave, pins, n + start, stream[n], stream[n + 1], digits)
                for n, wave in enumerate(waves)]
    outputs = [wave.output for wave in waves]
    if start and (expected is not None or period_fs is not None):
        outputs.insert(0, _simulate(circuit, ports, [0, words[0]], origin)[0][0].output)
    if expected is not None:
        for n, word in enumerate(outputs):
            if word != expected[n]:
                raise ValueError(f"Incorrect settled output at launch {n}: {word:x} != {expected[n]:x}")
    early = min(bounds[pin][0] for pin in pins)
    late = max(bounds[pin][1] for pin in pins)
    nodes = [_peak(node.name, peaks[node.name], bounds, launches)
             for node in circuit.nodes if node.name not in circuit.receivers]
    internal = sorted(nodes, key=lambda row: -row["observed_width_fs"])
    result = dict(_summarize(launches, top), launches=launches,
                  bound_width_fs=late - early, bound_first_fs=early, bound_last_fs=late,
                  receivers=[_peak(pin, peaks[pin], bounds, launches) for pin in pins],
                  internal=internal[:top], internal_bound_width_fs=max(
                      (row["bound_width_fs"] for row in nodes), default=0))
    if period_fs is not None:
        result["continuous"] = _continuous(circuit, ports, words, outputs, period_fs,
                                           capture_cycles, phase_fs, previous, origin)
        result["isolated_gaps"] = _gaps(circuit, result["receivers"], nodes, period_fs,
                                       capture_cycles, phase_fs)
    return result
