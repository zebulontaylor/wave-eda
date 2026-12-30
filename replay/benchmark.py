#!/usr/bin/env python3
"""Time matched continuous CPU and CUDA replay of independent word streams."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter

if __package__:
    from . import cases, engine, routed
    from .continuous import GATE
else:
    import cases
    import engine
    import routed
    from continuous import GATE


def verify(circuit, top, captures, stimulus, latency, traces):
    """Check every observed bit against the mathematical word at its launch ID."""
    width = len(stimulus.ports) // 2
    for lane, words in enumerate(stimulus.words):
        expected = [cases._result(top, width, word) for word in words]
        for bit, pin in enumerate(captures):
            queue = traces[lane][pin]
            start = stimulus.first_clock_fs + circuit.receivers[pin]
            j, value = 0, 2
            for launch, answer in enumerate(expected):
                t = start + (launch + latency) * stimulus.period_fs
                while j < len(queue) and queue[j][0] < t:
                    value = queue[j][1]
                    j += 1
                if value != (answer >> bit) & 1 or (j < len(queue) and queue[j][0] == t):
                    raise ValueError(f"stream {lane} launch {launch} {pin} at {t} fs: wrong sample")


def benchmark(options):
    start = perf_counter()
    root = options.trial or GATE
    if options.trial:
        manifest = json.loads((root / "manifest.json").read_text())
        if "custom" in manifest:
            raise ValueError("Random benchmarks need a built-in reference. Replay supplied vectors with continuous.py.")
        tag, period, latency = json.loads((root / "cases.json").read_text())[0]
        top = manifest["top"]
        captures = [f"{instance}/D" for instance in manifest["captures"]]
    else:
        tag, period, latency = "tt", 900, 2
        top, captures = "parity_wave", ["_126_/D"]
    sdf = root / f"{tag}.sdf"
    digest = sha256(sdf.read_bytes()).hexdigest()
    if options.trial and manifest["annotation"][tag]["sdf_sha256"] != digest:
        raise ValueError("SDF differs from the manifest")
    circuit = routed.load(sdf)
    if options.trial:
        ports = [circuit.sources[f"{q}/Q"].port for q in manifest["launches"]]
    else:
        ports = [f"data[{i}]" for i in range(64)]
    if set(ports) != {s.port for s in circuit.sources.values()} or set(captures) != circuit.receivers.keys():
        raise ValueError("Manifest and SDF ports differ")
    setup = perf_counter()
    rng = Random(options.seed)
    words = [[rng.getrandbits(len(ports)) for _ in range(options.words)] for _ in range(options.streams)]
    stimulus = engine.WordStreams(words, ports, cases.FIRST_CLOCK_FS, period * 1000)
    generated = perf_counter()
    capacity = options.capacity or (3 * options.words if options.trial else 5 * options.words // 4) + 16
    jobs = [("cpu", 1)]
    if options.threads > 1:
        jobs.append(("cpu", options.threads))
    jobs.append(("cuda", 1))
    samples = {}
    reference = None
    for run in range(options.repeat + 1):
        packed = engine.Packed(circuit, stimulus, capacity)
        # The initial full run warms each backend. Reverse timing order on alternate rounds.
        for backend, threads in (jobs if run % 2 else reversed(jobs)):
            result = packed.run(backend, threads=threads)
            metrics = result.stats
            counts = {key: metrics[key] for key in ("transitions", "cancellations", "overflow")}
            if reference is None:
                verify(circuit, top, captures, stimulus, latency, result.traces)
                reference = result.traces, counts
            elif (result.traces, counts) != reference:
                raise ValueError(f"{backend} run {run}: pin queues or event counts differ")
            if run:
                row = {k: v for k, v in metrics.items() if k.endswith("_ms")}
                row["total_ms"] = row["pack_ms"] + row["wall_ms"] + row["unpack_ms"]
                name = "cuda" if backend == "cuda" else f"cpu_{threads}"
                samples.setdefault(name, []).append(row)
        del packed
    medians = {}
    for name, rows in samples.items():
        times = {k: median(row[k] for row in rows) for k in rows[0]}
        times["words_per_s"] = 1000 * options.streams * options.words / times["total_ms"]
        medians[name] = times
    return dict(top=top, sdf_sha256=digest, corner=tag, period_ps=period, latency=latency,
                streams=options.streams, words=options.words, seed=options.seed,
                capacity=capacity, repeat=options.repeat, setup_ms=1000*(setup-start),
                generation_ms=1000*(generated-setup), counts=counts, samples=samples,
                medians=medians, captures=len(captures)*options.words*options.streams)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", type=Path, help="use the first entry in the trial's cases.json")
    parser.add_argument("--words", type=int, default=256, help="launches per stream")
    parser.add_argument("--streams", type=int, default=512)
    parser.add_argument("--threads", type=int, default=8, help="additional CPU comparison")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--capacity", type=int, help="event budget per signal per stream")
    parser.add_argument("--seed", type=int, default=731)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if (min(options.streams, options.words, options.repeat, options.threads) < 1
            or options.capacity is not None and options.capacity < 1):
        parser.error("counts must be positive")
    options.threads = min(options.threads, options.streams)
    report = benchmark(options)
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["medians"], indent=2))


if __name__ == "__main__":
    main()
