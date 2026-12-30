"""Check two-cycle dot-product and tile values and receiver apertures on CUDA."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from random import Random
import sys

if __package__:
    from . import cases, engine, routed
else:
    import cases
    import engine
    import routed


def stream(seed, index, length, bits=32):
    """Seed each stream independently so batch size never changes the stimulus."""
    rng = Random(seed + index)
    words = []
    mask = (1 << bits) - 1
    high = 0xeeeeeeeeeeeeeeee & mask
    for i in range(length):
        word = rng.getrandbits(bits)
        if index % 8 == 6 and i % 2:
            word = words[-1] ^ mask
        if index % 8 == 7:
            # Alternate operand nibbles from {0, 1} and {14, 15} on every multiplier.
            word = (word | high) if i % 2 else (word & ~high)
        words.append(word)
    return words


def margins(timing, tag, pins):
    uncertainty = timing["uncertainty_ps"]
    corner, = (c for c in timing["corners"] if c["name"].startswith(tag + "_"))
    rows = {r["name"]: r for r in corner["endpoints"]}
    return {pin: [tuple(max(0, rows[pin + direction][key] + uncertainty) * 1000
                        for key in ("setup_ps", "hold_ps"))
                  for direction in (":fall", ":rise")] for pin in pins}


def record_error(report, kind, index, launch, pin, **details):
    # Pins are checked separately, so a later pin can reveal an earlier failing launch.
    report[kind + "_errors"] += 1
    key = f"first_{kind}_error"
    previous = report.get(key)
    if previous is None or (index, launch) < (previous["stream"], previous["launch"]):
        report[key] = dict(stream=index, launch=launch, pin=pin, **details)


def check(report, index, words, queue, pin, bit, first, period, limits, expected):
    """Sample D immediately before each edge and check both sides of every transition."""
    j, value = 0, 2
    for launch, answer in enumerate(expected):
        edge = first + launch * period
        while j < len(queue) and queue[j][0] < edge:
            value = queue[j][1]
            j += 1
        collision = j < len(queue) and queue[j][0] == edge
        if value != (answer >> bit) & 1 or collision:
            record_error(report, "sample", index, launch, pin, actual=value, collision=collision,
                         expected=(answer >> bit) & 1, edge_fs=edge,
                         words=words[max(0, launch-3):launch+4], events=queue[max(0, j-2):j+2])
    apertures(report, index, len(words), queue, pin, first, period, limits)


def apertures(report, index, count, queue, pin, first, period, limits):
    """Accumulate transition-specific setup and hold slack at one receiver."""
    if max(max(limit) for limit in limits) >= period:
        raise ValueError("Each setup and hold margin must be shorter than one period")
    before, after = report["setup_min_fs"], report["hold_min_fs"]
    # A non-nearest transition can impose a larger polarity-specific margin.
    # Each aperture is shorter than one period, so only adjacent edges matter.
    for t, value in queue:
        setup, hold = limits[value] if value < 2 else map(max, zip(*limits))
        prev, dt = divmod(t - first, period)
        if 0 <= prev < count:
            slack = dt - hold
            if after is None or slack < after:
                after = slack
            if slack < 0 or dt == 0:
                record_error(report, "aperture", index, prev, pin,
                             time_fs=t, bit=value, dt_fs=dt, slack_fs=slack)
        if 0 <= prev + 1 < count:
            slack = period - dt - setup
            if before is None or slack < before:
                before = slack
            if slack < 0:
                record_error(report, "aperture", index, prev + 1, pin,
                             time_fs=t, bit=value, dt_fs=dt-period, slack_fs=slack)
    report.update(setup_min_fs=before, hold_min_fs=after)


def batch_limit(circuit, capacity, memory_mib):
    """Bound CUDA queues and transposition buffers, reserving room for the graph."""
    inputs, pins = len(circuit.sources), len(circuit.receivers)
    # Every launch has a source queue and a delayed Q. CUDA gathers into
    # the same scratch buffer that held the incoming dense source queues.
    rows = 2 * inputs + len(circuit.nodes)
    per_stream = (rows + max(pins, inputs)) * 8 * capacity + (rows + pins) * 4
    graph = 40 * (rows - inputs) + 8 * (2 * inputs + sum(len(g.delays) for g in circuit.nodes))
    available = (memory_mib << 20) - graph - 4 * pins - 4096
    if available < per_stream:
        raise ValueError("One stream exceeds the memory budget. Reduce --words or raise --memory-mib")
    return available // per_stream


def run(trial, tag, period_ps, streams, length, batch, seed, memory_mib=2048, capacity=None):
    manifest = json.loads((trial / "manifest.json").read_text())
    if "custom" in manifest:
        raise ValueError("Random stress needs a built-in reference. Replay supplied vectors with continuous.py.")
    sdf = trial / f"{tag}.sdf"
    timing = trial / "timing.json"
    digest = sha256(sdf.read_bytes()).hexdigest()
    timing_digest = sha256(timing.read_bytes()).hexdigest()
    if digest != manifest["annotation"][tag]["sdf_sha256"] or (
            timing_digest != manifest["sha256"]["timing.json"]):
        raise ValueError("Trial SDF or timing digest differs from manifest")
    circuit = routed.load(sdf)
    period = 1000 * period_ps
    top = manifest["top"]
    ports, pins = cases.interface(circuit, manifest)
    width = len(ports) // len(manifest["inputs"])
    limits = margins(json.loads(timing.read_text()), tag, pins)
    if capacity is None:
        capacity = (8 if top in cases.TILES else 4) * length + 16
    batch = min(batch, batch_limit(circuit, capacity, memory_mib))
    report = dict(tag=tag, period_ps=period_ps, seed=seed, sdf_sha256=digest,
                  timing_sha256=timing_digest, launches=streams*length,
                  streams=streams, words=length, batch=batch, capacity=capacity, sample_errors=0,
                  aperture_errors=0, hold_min_fs=None, setup_min_fs=None, captures=0,
                  transitions=0, cancellations=0, overflow=0)
    for start in range(0, streams, batch):
        words = [stream(seed, i, length, len(ports)) for i in range(start, min(start+batch, streams))]
        stimulus = engine.WordStreams(words, ports, cases.FIRST_CLOCK_FS, period)
        result = engine.Packed(circuit, stimulus, capacity).run("cuda")
        for key in ("transitions", "cancellations", "overflow"):
            report[key] += result.stats[key]
        for lane, row in enumerate(words):
            expected = [cases._result(top, width, word) for word in row]
            for bit, pin in enumerate(pins):
                first = cases.FIRST_CLOCK_FS + 2 * period + circuit.receivers[pin]
                check(report, start+lane, row, result.traces[lane][pin], pin, bit,
                      first, period, limits[pin], expected)
                report["captures"] += length
        if "cpu_confirmed_stream" not in report:
            errors = [report[k] for k in ("first_sample_error", "first_aperture_error") if k in report]
            if errors:
                index = min(e["stream"] for e in errors)
                single = engine.WordStreams([words[index-start]], ports, cases.FIRST_CLOCK_FS, period)
                cpu = engine.Packed(circuit, single, capacity).run()
                if cpu.traces[0] != result.traces[index-start]:
                    raise ValueError(f"CPU and CUDA disagree on failing stream {index}")
                report["cpu_confirmed_stream"] = index
    report["passed"] = not (report["sample_errors"] or report["aperture_errors"] or report["overflow"])
    return report


def trial_periods(trial):
    """Select two-cycle presets from a fixed export or a combined controller bench."""
    fixed = trial / "cases.json"
    if fixed.exists():
        plan = json.loads(fixed.read_text())
    else:
        raw = (trial / "table.json").read_bytes()
        manifest = json.loads((trial / "manifest.json").read_text())
        if sha256(raw).hexdigest() != manifest["sha256"]["table.json"]:
            raise ValueError("Clock table hash differs from manifest")
        table = json.loads(raw)
        if table["feasible"] is not True or len(table["entries"]) != 3:
            raise ValueError("Expected a feasible three-corner clock table")
        plan = [(entry["tag"], entry["period_ps"], 2) for entry in table["entries"]]
    periods = {}
    for tag, period, latency in plan:
        if latency != 2:
            continue
        if tag in periods or tag not in ("tt", "ff", "ss") or type(period) is not int or period <= 0:
            raise ValueError("Expected a unique positive two-cycle period per corner")
        periods[tag] = period
    if not periods:
        raise ValueError("No two-cycle cases found")
    return periods


def operating_points(periods, jitter_ps, drift_ppm):
    """Replay each constant interval separately, including both divider guard limits."""
    if jitter_ps < 0 or not 0 <= drift_ppm < 1_000_000:
        raise ValueError("Expected nonnegative jitter and drift below one million ppm")
    points = {}
    for tag, period in periods.items():
        delta = jitter_ps + (period * drift_ppm + 999_999) // 1_000_000
        if period <= delta:
            raise ValueError(f"{tag}: guard consumes the entire clock period")
        points[tag] = tag, period
        if delta:
            points[tag + "_short"] = tag, period - delta
            points[tag + "_long"] = tag, period + delta
    return points


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path, help="gate export with manifest.json, SDFs and timing.json")
    parser.add_argument("--streams", type=int, default=6144)
    parser.add_argument("--words", type=int, default=256, help="launches per stream")
    parser.add_argument("--batch", type=int, default=128, help="maximum streams per CUDA call")
    parser.add_argument("--memory-mib", type=int, default=2048, help="CUDA buffer budget per batch")
    parser.add_argument("--capacity", type=int, help="maximum events per signal per stream")
    parser.add_argument("--seed", type=int, default=239817)
    parser.add_argument("--trial-periods", action="store_true", help="read presets from cases.json or table.json")
    parser.add_argument("--tt-ps", type=int)
    parser.add_argument("--ff-ps", type=int)
    parser.add_argument("--ss-ps", type=int, help="also exercise the slow corner at this period")
    parser.add_argument("--jitter-ps", type=int, default=0, help="absolute period error in ps")
    parser.add_argument("--drift-ppm", type=int, default=0, help="relative period error in ppm")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.trial_periods:
        if any(p is not None for p in (args.tt_ps, args.ff_ps, args.ss_ps)):
            parser.error("choose either --trial-periods or explicit periods")
        periods = trial_periods(args.trial)
    else:
        periods = {"tt": 3000 if args.tt_ps is None else args.tt_ps,
                   "ff": 2000 if args.ff_ps is None else args.ff_ps}
        if args.ss_ps is not None:
            periods["ss"] = args.ss_ps
    if (min(args.streams, args.words, args.batch, args.memory_mib, *periods.values()) <= 0 or
            args.seed < 0 or (args.capacity is not None and args.capacity < 1)):
        parser.error("counts and periods must be positive and the seed nonnegative")
    results = {}
    for name, (tag, period) in operating_points(periods, args.jitter_ps, args.drift_ppm).items():
        results[name] = run(args.trial, tag, period, args.streams, args.words, args.batch,
                            args.seed, args.memory_mib, args.capacity)
        row = results[name]
        print(f"{name}: {row['period_ps']} ps, {row['captures']} samples, "
              f"{row['sample_errors']} sample errors, {row['aperture_errors']} aperture errors",
              file=sys.stderr, flush=True)
    text = json.dumps(results, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)
    return int(not all(r["passed"] for r in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
