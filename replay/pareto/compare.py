"""Check a K-cycle CAE run or an early fatal prefix against both queue engines."""

import argparse
from collections import defaultdict
from pathlib import Path
import re

from .. import cases, continuous
from .workload import CAPACITY, COUNT, FIRST, Tile, digest, load_json, save


def fill(tile, lines, period, k):
    """Match all launch-Q changes in the alternating prefix, including X to zero."""
    expected, last = [], []
    for i in range(k):
        current = []
        for bit, port in enumerate(tile.info["launches"]):
            src = tile.circuit.sources[port + "/Q"]
            value = (tile.words["bench"][i] >> bit) & 1
            t = FIRST + src.clock_fs + i*period*1000 + (src.rise_fs if value else src.fall_fs)
            expected.append((bit, i, t, value))
            current.append(t)
        last.append(max(current))
    found = [tuple(map(int, s.split()[1:])) for s in lines if s.startswith("FILL ")]
    if sorted(found) != sorted(expected):
        raise ValueError("Launch Q changes during fill differ from SDF clock and clock-to-Q delays")
    first = min(tile.edges(period, k).values())
    return dict(changes=len(found), last_launch_q_fs=last, first_capture_fs=first,
                overlap_fs=first - last[-1])


def clocks(tile, period, k, stop):
    """Form a separate capture train per pin, truncating only at the VCS fatal time."""
    ends, captures = {}, {}
    first = tile.edges(period, k)
    for bit, pin in enumerate(tile.pins):
        count = COUNT if stop is None else max(0, 1 + (stop-first[pin])//(period*1000))
        captures[pin] = [(first[pin] + i*period*1000, i, (answer >> bit) & 1)
                         for i, answer in enumerate(tile.answers["bench"][:count])]
        ends[pin] = stop if stop else captures[pin][-1][0] + period*900
    return cases.Case({}, captures, max(ends.values()), ends)


def probes(tile, traces, pins, path, end):
    observed = defaultdict(list)
    for line in path.read_text().splitlines():
        tag, time, pin, value = line.split()
        if tag != "P" or pin not in pins or value not in ("x", "0", "1"):
            raise ValueError("Invalid internal waveform")
        observed[pin].append((int(time), cases.BITS.index(value)))
    report = dict(sha256=digest(path), edges={})
    for pin in pins:
        predicted = [(t, v) for t, v in traces[pin] if t <= end]
        if not predicted or observed[pin] != predicted:
            raise ValueError(f"Internal replay differs from CAE at {pin}")
        report["edges"][pin] = len(predicted)
    return report


WITNESSES = {"tile_k3": (1931, 5, "wp_delay_99_0"), "tile_k3b": (6217, 3, "wp_delay_150_0")}


def cancellation(tile, period, k, traces, *, offset=0, phase_ps=0):
    """Locate the marginal high pulse at the first delay cell feeding the failed D pin."""
    launch, bit, gate_name = WITNESSES[tile.name]
    launch -= offset
    pin, out = gate_name + "/A", gate_name + "/X"
    gate, = [g for g in tile.circuit.nodes if g.name == out]
    delay = gate.delays[1][0]
    edge = tile.edges(period, k)[tile.pins[bit]] + (launch*period + phase_ps)*1000
    source = traces[pin]
    candidates = [(a, b) for (a, v), (b, w) in zip(source, source[1:])
                  if edge - 2*period*1000 < a < edge and v == 1 and w == 0]
    rise, fall = min(candidates, key=lambda pair: abs(pair[1]-pair[0]-delay))
    emitted = (rise + delay, 1) in traces[out]
    if emitted != (fall-rise >= delay):
        raise ValueError("Pending event differs from the observed pulse-width threshold")
    d = [e for e in traces[tile.pins[bit]] if edge-period*1000 < e[0] < edge+period*1000]
    return dict(launch=launch, output_bit=bit, receiver=tile.pins[bit], capture_fs=edge, receiver_events=d,
                expected=(tile.answers["bench"][launch] >> bit) & 1, first_word=launch-2,
                words=[hex(x) for x in tile.words["bench"][launch-2:launch+3]],
                pin=pin, high_fs=[rise, fall], width_fs=fall-rise, delay_fs=delay,
                margin_fs=fall-rise-delay, due_fs=rise+delay, emitted=emitted)


def compare(tile, trial, logs, period, k):
    name = f"{tile.tag}_{period}"
    for source in ("manifest.json", "cases.json", f"{tile.tag}.sdf", "timing.json", "gate_tb.sv"):
        if digest(trial / source) != digest(logs / source):
            raise ValueError(f"{source} differs from CAE")
    lines = (logs / f"{name}.log").read_text().splitlines()
    end, = [int(line.split()[1]) for line in lines if line.startswith("Time: ")]
    failures = [line for line in lines if line.startswith("Launch ")]
    stop = end if failures else None
    anchor = FIRST + tile.drive_anchor()
    drives = COUNT if stop is None else 1 + (stop-anchor+500*period)//(1000*period)
    stimulus = logs / f"{name}_stimulus.log"
    cases._check_drives(stimulus, anchor, period, tile.words["bench"][:drives], tile.answers["bench"][:drives])
    watched = tile.info["depth"].get("probes", [])
    queues, counts = tile.simulate(period, ("bench",), probes=watched, verify_cpu=True)
    trace = queues["bench"]
    observed = clocks(tile, period, k, stop)
    pins = {p: logs / f"{name}_bit{bit}_events.log" for bit, p in enumerate(tile.pins)}
    result = cases.compare(observed, {p: trace[p] for p in pins}, pins, stop)
    if result["trace_errors"]:
        raise ValueError(f"D/C/E trace differs from CAE: {result['first_trace_error']}")
    result.update(period_ps=period, expected_latency=k, stimulus_count=drives, stopped_fs=stop,
                  fill=fill(tile, lines, period, k), stimulus_sha256=digest(stimulus),
                  log_sha256=digest(logs / f"{name}.log"), trace_sha256=[digest(f) for f in pins.values()],
                  gate_manifest_sha256=digest(trial / "manifest.json"), cpu_cuda_verified=True,
                  full_replay=dict(counts, capacity=CAPACITY, **tile.score(period, trace, "bench", k=k,
                                                                           alternatives=True)))
    if failures:
        fatal, = failures
        match = re.fullmatch(r"Launch (\d+) output (\d+) Q=([01x]) expected=([01]) on edge (\d+) at (\d+) fs",
                             fatal)
        if not match:
            raise ValueError("Unexpected VCS failure")
        i, bit, actual, expected, index, time = match.groups()
        failure = dict(pin=tile.pins[int(bit)], launch_id=int(i), expected=int(expected),
                       actual=cases.BITS.index(actual), time_fs=int(time), collision=False)
        if (failure != result["first_sample_error"] or int(index) != int(i)+k
                or int(time)+period*900 != stop):
            raise ValueError(f"First sample error disagrees with VCS fatal: {failure}")
    else:
        wrong = result["full_replay"]["wrong_depth"]["earlier_k"]
        marker = (f"PASS gate_tb period_ps={period} expect_cycles={k} checked={COUNT} "
                  f"other_epoch_mismatches={wrong}")
        if marker not in lines or wrong == 0 or result["sample_errors"]:
            raise ValueError("Unexpected VCS result or wrong-depth control")
        result["launch_clocks_checked"] = continuous.launch_clocks(lines, tile.circuit, tile.info, period)
    if watched:
        result["probes"] = probes(tile, trace, watched, logs / f"{name}_probe.log", end)
        if tile.name in WITNESSES and WITNESSES[tile.name][2]+"/A" in watched:
            result["pulse"] = cancellation(tile, period, k, trace)
    print(name, k, "captures", result["captures"], "errors", result["sample_errors"], flush=True)
    return result


def generate(pairs, tag):
    results, meta = [], None
    for trial, logs in pairs:
        tile = Tile(trial, tag)
        if meta is not None and meta != tile.metadata():
            raise ValueError("Trials use different routes or vectors")
        meta = tile.metadata()
        entries = [case for case in load_json(trial / "cases.json") if case[0] == tag]
        if not entries:
            raise ValueError("Missing requested corner")
        for _, period, k in entries:
            results.append(compare(tile, trial, logs, period, k))
    return dict(meta, cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", nargs=2, type=Path, action="append", required=True, metavar=("TRIAL", "LOGS"))
    parser.add_argument("--corner", default="tt", choices=("tt", "ff", "ss"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    save(args.output, generate(args.trial, args.corner))
