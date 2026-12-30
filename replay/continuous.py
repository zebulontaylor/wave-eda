#!/usr/bin/env python3
"""Replay propagation queues and check every D transition and capture against VCS."""

import argparse
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import re
import sys

if __package__:
    from . import cases, engine, raw, routed, stress
else:
    import cases
    import engine
    import raw
    import routed
    import stress

GATE = Path(__file__).resolve().parents[2] / "wave-physical/build/gate"
CONTROLS = [("tt", 900, 2), ("ff", 570, 2), ("ss", 3576, 2), ("tt", 2000, 1)]


def fixtures():
    """Match the absolute-fs stimulus in wave-physical/gate/fixtures/replay_tb.sv."""
    for name, delay, count, events, first, expected, end in (
        ("pulse", 2000, 1, [(0, 0), (65000, 1), (66000, 0), (68000, 1)],
         64000, "01", 160000),
        ("delay", 45000, 3, [(0, 0), (192000, 1), (256000, 0), (320000, 1),
                              (448000, 0), (512000, 1)], 336000, "101101", 688000),
    ):
        previous, nodes = "in", []
        for i in range(count):
            pin = "D" if i == count - 1 else f"tap{i+1}"
            nodes.append(routed.Gate(pin, (previous,), 2, ((delay, delay),) * 2))
            previous = pin
        circuit = routed.Circuit({"in": routed.Source("in", 0, 0, 0)}, nodes, {"D": 0})
        captures = [(first + i * 64000, i, int(bit)) for i, bit in enumerate(expected)]
        yield name, circuit, cases.Case({"in": events}, {"D": captures}, end)


def overflow(backend):
    # Each input fits, but the XOR produces 16 events. A budget of 15 must fail.
    circuit = routed.Circuit({s: routed.Source(s, 0, 0, 0) for s in "ab"},
                             [routed.Gate("D", ("a", "b"), 6, ((1, 1),) * 8)], {"D": 0})
    queues = {"a": [(i * 20, i % 2) for i in range(9)],
              "b": [(0, 0)] + [(i * 20 - 10, i % 2) for i in range(1, 8)]}
    # Alternate from 10 through 140 fs. The final change comes from a at 160 fs.
    expected = [(10 * i + 1, i % 2) for i in range(15)] + [(161, 1)]
    full = engine.Packed(circuit, [queues], 16).run(backend)
    if full.traces != [{"D": expected}]:
        raise ValueError(f"{backend}: expected 16 XOR changes, got {full.traces}")
    try:
        engine.Packed(circuit, [queues], 15).run(backend)
    except OverflowError:
        return {"capacity": 15, "overflow_detected": True, "retry_changes": len(expected)}
    raise ValueError(f"{backend}: lost the sixteenth transition without reporting overflow")


def _dump(folder, name, case, predicted):
    folder.mkdir(parents=True, exist_ok=True)
    for pin, samples in case.captures.items():
        path = folder / f"{name}_{pin.replace('/', '_')}.log"
        end = case.pin_ends.get(pin, case.end_fs)
        rows = [(t, f"D {t} {cases.BITS[b]}") for t, b in predicted[pin] if t <= end]
        rows.extend((t, f"C {t} {i} {b}") for t, i, b in samples)
        rows.sort(key=lambda row: row[0])
        path.write_text("".join(row + "\n" for _, row in rows) + f"E {end}\n")


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def alternate_index(case, traces, latency):
    """Try the other launch on the same physical capture edges as the VCS bench."""
    other = 3 - latency
    bad = set()
    for pin, captures in case.captures.items():
        queue = traces[pin]
        j, value = 0, 2
        for edge in range(2, len(captures)):
            t = captures[edge - latency][0]
            while j < len(queue) and queue[j][0] < t:
                value = queue[j][1]
                j += 1
            if value != captures[edge - other][2] or (j < len(queue) and queue[j][0] == t):
                bad.add(edge)
    return dict(latency=other, words=len(captures) - 2, mismatches=len(bad),
                first_bad_launch=min(bad) - other if bad else None)


def launch_clocks(lines, circuit, manifest, period_ps, first_fs=cases.FIRST_CLOCK_FS):
    """Require the first and last edge from every launch monitor, including static inputs."""
    count = manifest["words"]
    observed = sorted(tuple(map(int, line.split()[1:])) for line in lines if line.startswith("LAUNCH "))
    expected = []
    for i, instance in enumerate(manifest["launches"]):
        first = first_fs + circuit.sources[f"{instance}/Q"].clock_fs
        expected.append((i, first, first + (count-1) * period_ps * 1000, count))
    if observed != expected:
        raise ValueError("VCS launch clock times or counts disagree with SDF")
    return len(observed)


def add_restart(circuit, case, lines, first, period_ps):
    """Append the bench's four restart launches without resetting the propagation queues."""
    period = period_ps * 1000
    bursts = []
    for line in lines:
        row = line.split()
        if not row:
            continue
        if row[0] == "REQUEST":
            if len(row) != 4 or int(row[3]) != period_ps:
                raise ValueError("Expected the same requested frequency after restart")
            bursts.append([])
        if row[0] == "CLK":
            if not bursts or len(row) != 4 or row[2] != str(1 - len(bursts[-1]) % 2):
                raise ValueError("Unexpected tile clock level")
            burst = bursts[-1]
            t = int(row[1])
            if burst and t != burst[-1] + period // 2:
                raise ValueError("Unexpected tile period during drain or restart")
            burst.append(t)
    if (len(bursts) != 2 or not bursts[0] or bursts[0][0] != first or len(bursts[0]) % 2
            or len(bursts[1]) < 12 or len(bursts[1]) % 2 or bursts[1][0] <= bursts[0][-1]):
        raise ValueError("Missing or incomplete restart clock")
    restart = bursts[1][0]
    for pin, events in case.inputs.items():
        stop = first + circuit.sources[pin].clock_fs + 4 * period
        for t, bit in events.copy():
            if t >= stop:
                break
            if bit != events[-1][1]:
                events.append((restart + t - first, bit))
    return bursts[0][::2], bursts[1][::2]


def compare_q(circuit, case, traces, clocks, path, physical=None):
    """Sample D on actual leaf clocks and compare all Q changes through drain and restart."""
    before, after = clocks
    edges = physical.rises if physical else before + after
    restart = edges.index(after[0])
    shortest = min(b - a for a, b in zip(edges, edges[1:]))
    pins = list(case.captures)
    observed = [[] for _ in pins]
    previous = -1
    with path.open() as f:
        for line in f:
            kind, t, bit, value = line.split()
            t, bit = int(t), int(bit)
            if (kind != "Q" or t < previous or not 0 <= bit < len(pins)
                    or value not in ("0", "1", "x", "z")):
                raise ValueError(f"Invalid Q record at {t} fs")
            previous = t
            observed[bit].append((t, cases.BITS.index(value)))
    report = dict(q_changes=0, q_errors=0, first_q_error=None, q_sha256=_digest(path),
                  restart_fs=after[0], restart_captures=0, restart_errors=0)
    outputs = []
    for bit, pin in enumerate(pins):
        queue = traces[pin]
        rise, fall = circuit.capture_delays[pin]
        if max(rise, fall) >= shortest:
            raise ValueError(f"{pin}: overlapping CLK-to-Q delay")
        j, d, q = 0, 2, 2
        predicted = []
        for i, root in enumerate(edges):
            edge = root + circuit.receivers[pin]
            while j < len(queue) and queue[j][0] < edge:
                d = queue[j][1]
                j += 1
            if j < len(queue) and queue[j][0] == edge:
                raise ValueError(f"{pin}: D change on receiver clock at {edge} fs")
            if d != q:
                delay = (fall, rise, min(rise, fall))[d]
                if not physical or edge + delay < physical.stop_fs:
                    predicted.append((edge + delay, d))
                q = d
            launch = i - restart - 2
            if 0 <= launch < 4:
                report["restart_captures"] += 1
                if d != case.captures[pin][launch][2]:
                    report["restart_errors"] += 1
        report["q_changes"] += len(predicted)
        if physical:
            outputs.append(predicted)
        for a, b in zip_longest(predicted, observed[bit]):
            if a != b:
                report["q_errors"] += 1
                t = min(x[0] for x in (a, b) if x is not None)
                if not report["first_q_error"] or t < report["first_q_error"]["time_fs"]:
                    report["first_q_error"] = dict(time_fs=t, bit=bit, pin=pin, replay=a, vcs=b)
    if physical:
        report.update(physical.compare(case, outputs))
    return report


def stopped_at(lines, manifest, period_ps, latency):
    """Identify a VCS Q mismatch and its exact observation cutoff."""
    row, = [s for s in lines if s.startswith("Launch ")]
    stamp, = [s for s in lines if s.startswith("Time: ")]
    match = re.fullmatch(r"Launch (\d+) output (\d+) Q=([01]) expected=([01]) on edge (\d+) at (\d+) fs", row)
    if not match or not re.fullmatch(r"Time: \d+ fs", stamp):
        raise ValueError("Expected the VCS fatal Q mismatch and stop time")
    launch, bit, value, expected, edge, t = map(int, match.groups())
    stop = int(stamp.split()[1])
    if (edge != launch + latency or stop != t + 900 * period_ps or value == expected
            or bit >= len(manifest["captures"])):
        raise ValueError("Inconsistent VCS fatal Q mismatch")
    return stop, dict(pin=manifest["captures"][bit] + "/D", time_fs=t, launch_id=launch,
                      expected=expected, actual=value, collision=False)


def check(name, circuit, case, logs, options, latency=None, period=None, limits=None, clocks=None,
          failure=None, physical=None):
    count = max(map(len, case.captures.values()))
    default = 3 * count if len(circuit.receivers) > 1 else count * 5 // 4
    if failure:
        default = 8 * count
    capacity = options.capacity or (default + 16)
    packed = engine.Packed(circuit, [case.inputs], capacity)
    cpu = packed.run()
    report = cases.compare(case, cpu.traces[0], logs, case.end_fs if failure else None)
    report.update(cpu=cpu.stats, capacity=capacity, receivers=list(case.captures),
                  words=count, checked_vcs=logs is not None)
    if logs:
        report["trace_sha256"] = {pin: _digest(path) for pin, path in logs.items()}
    if options.cuda:
        gpu = packed.run("cuda")
        for key in ("transitions", "cancellations", "overflow"):
            if cpu.stats[key] != gpu.stats[key]:
                raise ValueError(f"{name}: CPU/CUDA mismatch in {key}")
        if gpu.traces != cpu.traces:
            raise ValueError(f"{name}: CPU/CUDA pin event queues differ")
        report["cuda"] = gpu.stats
    if options.traces:
        _dump(options.traces, name, case, cpu.traces[0])
    report["passed"] = not (report["sample_errors"] or report["trace_errors"])
    if failure:
        report.update(stopped_fs=case.end_fs, vcs_failure=failure,
                      reproduced_failure=report["first_sample_error"] == failure and not report["trace_errors"],
                      passed=False)
        pin, edge = failure["pin"], failure["time_fs"]
        report["preceding_D"] = [e for e in cpu.traces[0][pin] if e[0] <= edge][-3:]
    if clocks:
        report.update(compare_q(circuit, case, cpu.traces[0], clocks, options.logs / f"{name}_q.log",
                                physical))
        if report["q_errors"] or report["restart_errors"] or report.get("read_errors"):
            report["passed"] = False
        print(f"{name}: {report['q_changes']} Q changes, {report['q_errors']} Q errors, "
              f"{report['restart_errors']} restart errors")
        if report["first_q_error"]:
            print(f"  first_q_error {report['first_q_error']}")
        if physical:
            print(f"{name}: {report['read_words']} bus reads, {report['read_errors']} read errors")
            if report["first_read_error"]:
                print(f"  first_read_error {report['first_read_error']}")
    if latency:
        report["alternate"] = alternate_index(case, cpu.traces[0], latency)
        if not report["alternate"]["mismatches"]:
            report["passed"] = False
            print(f"{name}: the alternative latency matches all overlapping captures")
        first = [samples[0][0] for samples in case.captures.values()]
        report["first_captures_fs"] = [min(first), max(first)]
    if limits:
        report.update(aperture_errors=0, setup_min_fs=None, hold_min_fs=None)
        for pin, samples in case.captures.items():
            queue = cpu.traces[0][pin]
            if failure:
                queue = [e for e in queue if e[0] <= case.end_fs]
            stress.apertures(report, 0, len(samples), queue, pin,
                             samples[0][0], 1000 * period, limits[pin])
            if clocks:
                # The second launch burst starts after a gap. Only its four
                # valid capture edges impose restart apertures.
                first = clocks[1][2] + circuit.receivers[pin]
                stress.apertures(report, 1, 4, queue, pin, first, 1000 * period, limits[pin])
        if report["aperture_errors"]:
            report["passed"] = False
            print(f"{name}: {report['aperture_errors']} aperture errors, "
                  f"first {report['first_aperture_error']}")
    print(f"{name}: {report['changes']} D changes, {report['captures']} captures, "
          f"{report['trace_errors']} trace errors, {report['sample_errors']} sample errors")
    for key in ("first_trace_error", "first_sample_error"):
        if report[key]:
            print(f"  {key} {report[key]}")
    return report


def calibrated_clock(lines, count):
    """Recover the first launched burst's clock from the tile's logged root transitions."""
    period = None
    edges = []
    for line in lines:
        row = line.split()
        if not row:
            continue
        if row[0] == "RETUNE":
            break
        if row[0] == "REQUEST":
            if period is not None or len(row) != 4:
                raise ValueError("Expected a single request before retuning")
            period = int(row[3])
        elif row[0] == "CLK":
            if (not period or period < 0 or len(row) != 4 or row[3] != "1"
                    or row[2] != str(1 - len(edges) % 2)):
                raise ValueError("Malformed or disabled tile clock during the launch burst")
            t = int(row[1])
            if t <= 0 or (edges and t != edges[-1] + period * 500):
                raise ValueError("Tile clock differs from the selected period")
            edges.append(t)
            if len(edges) == 2 * (count + 2):
                return edges[0], period
    raise ValueError("Incomplete calibrated clock burst")


def routed_cases(options):
    trial = options.trial
    root = trial or options.gate
    manifest = json.loads((trial / "manifest.json").read_text()) if trial else {}
    if options.closed_loop:
        plan = [(tag, None, 2) for tag in ("tt", "ff", "ss")]
    else:
        plan = json.loads((trial / "cases.json").read_text()) if trial else CONTROLS
    timing = None
    if options.apertures:
        path = trial / "timing.json"
        if _digest(path) != manifest["sha256"]["timing.json"]:
            raise ValueError("Timing hash differs from trial manifest")
        timing = json.loads(path.read_text())
    if options.case:
        plan = [row for row in plan if (row[0] if options.closed_loop else f"{row[0]}_{row[1]}") == options.case]
    if not plan:
        raise ValueError("No matching simulation cases")
    if options.stopped and len(plan) != 1:
        raise ValueError("Select a single failed trial with --case")
    circuits = {}
    for tag, period, latency in plan:
        first_source = cases.FIRST_CLOCK_FS
        name = tag if options.closed_loop else f"{tag}_{period}"
        clocks = physical = None
        if options.closed_loop:
            cal_log = options.logs / f"{name}_calibration.log"
            lines = cal_log.read_text().splitlines()
            first_source, period = calibrated_clock(lines, manifest["words"])
        sdf = root / f"{tag}.sdf"
        digest = _digest(sdf)
        if trial and digest != manifest["annotation"][tag]["sdf_sha256"]:
            raise ValueError(f"{sdf}: SDF hash differs from the manifest")
        if tag not in circuits:
            circuits[tag] = routed.load(sdf)
        circuit = circuits[tag]
        stop_fs, failure = None, None
        if trial:
            stimulus = options.logs / f"{name}_stimulus.log" if options.logs else None
            if options.stopped:
                sim = options.logs / f"{name}.log"
                stop_fs, failure = stopped_at(sim.read_text().splitlines(), manifest, period, latency)
            case = cases.arithmetic(circuit, trial / "manifest.json", stimulus, period, latency,
                                    first_source, stop_fs)
            if options.closed_loop:
                clocks = add_restart(circuit, case, lines, first_source, period)
                physical = raw.decode(circuit, case, lines, period, clocks)
            logs = ({pin: options.logs / f"{name}_bit{i}_events.log"
                     for i, pin in enumerate(case.captures)} if options.logs else None)
        else:
            case = cases.parity(circuit, period, latency)
            logs = {"_126_/D": options.logs / f"{name}_events.log"}
        limits = stress.margins(timing, tag, case.captures) if timing else None
        report = check(name, circuit, case, logs, options, latency, period, limits, clocks, failure,
                       physical)
        report.update(sdf_sha256=digest, period_ps=period, latency=latency)
        if options.closed_loop:
            report.update(first_source_fs=first_source, calibration_sha256=_digest(cal_log))
        if trial:
            report.update(top=manifest["top"], seed=manifest["seed"])
            if "custom" in manifest:
                report.update(custom=manifest["custom"], packed_vectors_sha256=manifest["sha256"]["vectors.hex"])
            if timing:
                report["timing_sha256"] = manifest["sha256"]["timing.json"]
            if stimulus:
                report["stimulus_sha256"] = _digest(stimulus)
                if failure:
                    report["simulation_sha256"] = _digest(sim)
                elif manifest.get("check_launch_clocks"):
                    sim = options.logs / f"{name}.log"
                    report["launch_clocks_checked"] = launch_clocks(
                        sim.read_text().splitlines(), circuit, manifest, period, first_source)
        else:
            report.update(top="parity_wave", seed="0xffffffffffffffff after the bit walk")
        yield name, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, help="VCS run directory for parity controls or a trial")
    parser.add_argument("--gate", type=Path, default=GATE, help="parity SDF directory")
    parser.add_argument("--trial", type=Path, help="generated gate trial directory with cases.json")
    parser.add_argument("--case", help="select one routed case, e.g. tt_3000")
    parser.add_argument("--fixture-logs", type=Path, help="VCS wave-fixtures run directory")
    parser.add_argument("--cuda", action="store_true", help="also require identical CUDA pin queues")
    parser.add_argument("--apertures", action="store_true", help="check setup and hold from trial timing.json")
    parser.add_argument("--closed-loop", action="store_true", help="read the clock from calibration logs")
    parser.add_argument("--stopped", action="store_true", help="compare a fatal Q mismatch prefix, still exits 1")
    parser.add_argument("--capacity", type=int, help="maximum events per net per stream")
    parser.add_argument("--traces", type=Path, help="save predicted D/C/E receiver logs")
    parser.add_argument("--output", type=Path, help="write the comparison summary as JSON")
    options = parser.parse_args()
    if options.case and not (options.trial or options.logs):
        parser.error("--case requires --trial or --logs")
    if options.apertures and not options.trial:
        parser.error("--apertures requires --trial")
    if options.closed_loop and not (options.trial and options.logs):
        parser.error("--closed-loop requires --trial and --logs")
    if options.stopped and (options.closed_loop or not options.logs or not options.trial):
        parser.error("--stopped requires a fixed-period trial with VCS logs")
    if options.capacity is not None and options.capacity <= 0:
        parser.error("capacity must be positive")
    result = {"overflow_test": {}, "cases": {}}
    try:
        for backend in (("cpu", "cuda") if options.cuda else ("cpu",)):
            result["overflow_test"][backend] = overflow(backend)
        for name, circuit, case in fixtures():
            logs = {"D": options.fixture_logs / f"{name}_events.log"} if options.fixture_logs else None
            result["cases"][name] = check(name, circuit, case, logs, options)
        if options.logs or options.trial:
            result["cases"].update(routed_cases(options))
        result["passed"] = all(row["passed"] for row in result["cases"].values())
    except (OSError, KeyError, ValueError, OverflowError, RuntimeError) as error:
        result.update(passed=False, error=str(error))
        print(error, file=sys.stderr)
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(result, indent=2) + "\n")
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
