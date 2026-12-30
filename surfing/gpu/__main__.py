"""Compare complete CPU and CUDA pulse traces for measured arithmetic graphs."""

import argparse
import ctypes as c
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
from time import perf_counter, process_time

from .. import model, native, operating
from ..variation import fields
from ..variation.network import Network
from . import DEFAULT_BUDGET, _pack, _report, _solve


def nominal(graph, cells, count, cycles=2, assist=True):
    stream = native.words(graph, count)
    timing, inputs, receiver = operating.nominal(graph, cells["corner"], stream,
                                                 capture_cycles=cycles)
    return dict(graph=graph, cells=cells, timing=timing, inputs=inputs, receiver=receiver,
                assist=assist)


PROFILES = {"tapered": ("fanout", "tapered", "tapered"),
            "wide": ("widths", "fanout/1.15", "tapered"),
            "cadence": ("cadence", "fanout/1.15", "accelerated"),
            "ss2450": ("fanout_ss_2450_1_15", "fanout/1.15", "ss2450")}


def fanout(name, tag, count, setting, transitions):
    from ..native.fanout import Experiment, PHYSICAL, optimized

    graph = optimized(name)
    cells = json.loads((PHYSICAL / "fitted" / f"{tag}.json").read_bytes())
    table, profile, tx = PROFILES[setting]
    run = Experiment(graph, cells, PHYSICAL / f"pulses/{table}.json",
                     profile=profile, tx=PHYSICAL / f"io/{tx}.json")
    if run.source["tx_period_ps"] != run.chain["period_ps"]:
        raise ValueError("Transmitter and tap spacing differ")
    source = dict(run.source, timing_table=table, transmitter_table=tx)
    if setting in ("cadence", "ss2450"):
        transmitter = json.loads((PHYSICAL / f"io/{tx}.json").read_bytes())
        row, = (item for item in transmitter["cases"] if item["corner"] == tag and
                item["pairs"] == source["tx_pairs"] and item["shared"] and
                not item.get("extracted") and item["wire_um"] == 0)
        source.update(tx_deck_sha256=row["deck_sha256"],
                      timing_deck_sha256=run.chain["deck_sha256"])
    if transitions:
        from ..native.transitions import transition
        stream = transition().burst(name)
        source["coverage"] = transition().summarize(graph, stream)
        if source["coverage"]["incomplete_cells"]:
            raise ValueError("Transition burst missed ordered operand pairs")
        timing, inputs, receiver = operating.schedule(graph, run.chain, run.io, stream)
    else:
        timing, inputs, receiver = run.stimuli(count)
    job = dict(graph=graph, cells=cells, timing=timing, inputs=inputs, receiver=receiver)
    cases = {"assisted": job}
    if not transitions and tag == "tt" and name == "tile":
        if setting == "wide":
            cases["off"] = dict(job, assist=False)
        if setting == "cadence":
            early = dict(receiver, capture_ps=receiver["capture_ps"] - 100)
            cases["early_100ps"] = dict(job, receiver=early)
    return cases, source


def variation(graph, cells, count, profile, dies, *, numpy=False):
    tag = cells["corner"]
    if profile == "short":
        chain = json.loads(operating.CHAIN.read_bytes())["short"][tag]
    else:
        chain = json.loads(operating.CHAIN.with_name("sizing.json").read_bytes())["tapered"][tag]
    io = json.loads(operating.BOUNDARY.read_bytes())["envelope"][tag]
    network = Network(graph, cells, chain, io, by_output=True)
    stream = fields.words(count)
    jobs = {"nominal": network.prepare(stream, numpy=numpy)[0]}
    for field in fields.FIELDS:
        for percent in (-5, 5):
            jobs[f"{field}{percent:+d}"] = network.prepare(stream, field, percent, numpy=numpy)[0]
    for die in range(dies):
        jobs[f"independent{die}"] = network.prepare(stream, "independent", 5, die, numpy=numpy)[0]
    return jobs


def cpu(batch):
    solve = native.binding.library().replay_native_v4
    for job in batch:
        status = solve(c.byref(job.run), job.rx, job.stats, job.actual, job.valid, job.trace)
        if status:
            raise RuntimeError(f"CPU pulse solver failed ({status})")
    return {}


def signature(cases, batch):
    """Hash raw output-major Pulse records, including each selected launch ID."""
    trace, valid, waveforms = sha256(), sha256(), sha256()
    rows = {}
    for (label, case), job in zip(cases.items(), batch, strict=True):
        size = job.run.n * job.run.outputs * c.sizeof(native.binding.Pulse)
        trace.update(c.string_at(job.trace, size))
        valid.update(c.string_at(job.valid, 8*job.run.n))
        r = job.run
        waveforms.update(c.string_at(r.src, 16*r.n*r.inputs))
        waveforms.update(c.string_at(r.taps, 16*r.n*r.depth))
        waveforms.update(c.string_at(job.rx, 8*(1+4*r.outputs)))
        waveforms.update(c.string_at(r.gates, r.nodes*c.sizeof(native.binding.Gate)))
        rows[label] = _report(case, job, 0, 0, False)
    return dict(waveforms=waveforms.hexdigest(), trace=trace.hexdigest(),
                valid=valid.hexdigest(), reports=native.digest(rows)), rows


def measure(cases, solve):
    start = perf_counter()
    batch = _pack(list(cases.values()), trace=True, capacity=None)
    packed = perf_counter()
    prior = process_time()
    times = solve(batch)
    used = process_time() - prior
    solved = perf_counter()
    hashes, rows = signature(cases, batch)
    end = perf_counter()
    times.update(pack_ms=1000*(packed-start), solve_ms=1000*(solved-packed),
                 solve_process_ms=1000*used, unpack_hash_ms=1000*(end-solved),
                 wall_ms=1000*(end-start))
    return hashes, rows, times


def compare(label, make_cases, *, fanout_data=False):
    start = perf_counter()
    if fanout_data:
        cases, measurements = make_cases()
    else:
        cases = make_cases()
    setup_ms = 1000*(perf_counter()-start)
    expected, cpu_rows, cpu_ms = measure(cases, cpu)
    actual, gpu_rows, gpu_ms = measure(cases, lambda b: _solve(b, DEFAULT_BUDGET))
    if actual != expected or cpu_rows != gpu_rows:
        raise ValueError(f"{label}: CPU and GPU trace, valid mask or report mismatch")
    sample = next(iter(cases.values()))
    row = next(iter(cpu_rows.values()))
    passed = [k for k, r in cpu_rows.items() if r["passed"]]
    failures = {k: r["first_failure"] for k, r in cpu_rows.items() if not r["passed"]}
    if "nominal" in cases and "nominal" not in passed:
        raise ValueError(f"Unexpected nominal failure {failures['nominal']}")
    if "early" in cases and not cpu_rows["early"]["errors"]["mixed"]:
        raise ValueError("One-cycle receiver missed a launch-index slip")
    if fanout_data and ({"off", "early_100ps"} & set(passed)):
        raise ValueError("Expected a failing fanout control")
    print(f"{label:24} {len(passed):2}/{len(cases)} passed, traces match, "
          f"CPU {cpu_ms['wall_ms']:.1f} ms, GPU {gpu_ms['wall_ms']:.1f} ms", flush=True)
    source = dict(graph=native.digest(sample["graph"]), cells=native.digest(sample["cells"]),
                  timing=native.digest(sample["timing"]), words=row["words_sha256"],
                  expected=row["expected_sha256"])
    detail = {}
    if fanout_data:
        detail = dict(measurements=measurements,
                      margins_ps={k: v["margins_ps"] for k, v in cpu_rows.items()},
                      errors={k: {c: n for c, n in v["errors"].items() if n}
                              for k, v in cpu_rows.items()})
    return dict(name=row["name"], corner=row["corner"], period_ps=row["period_ps"],
                launches_per_case=row["launches"], cases=list(cases), passed=passed,
                fired=sum(r["fired"] for r in cpu_rows.values()),
                bit_checks=sum(r["bit_checks"] for r in cpu_rows.values()),
                good=sum(r["good"] for r in cpu_rows.values()),
                first_failures=failures,
                input_sha256=source, cpu_sha256=expected, gpu_sha256=actual,
                setup_ms=setup_ms, cpu=cpu_ms, gpu=gpu_ms, **detail)


def run(quick, corners, profiles):
    # Initialize both libraries before the first measured batch.
    warm = model.arithmetic().build("dot4")
    cells = json.loads((operating.PHYSICAL / "cells/tt.json").read_bytes())
    warmup = {"warmup": nominal(warm, cells, 16)}
    cold_start = perf_counter()
    if measure(warmup, cpu)[0] != measure(warmup, lambda b: _solve(b, DEFAULT_BUDGET))[0]:
        raise ValueError("CUDA warmup disagrees with CPU")
    warmup_ms = 1000*(perf_counter()-cold_start)
    results = {}
    count, dies = (512, 1) if quick else (10240, fields.DIES)
    for tag in corners or (("ff",) if quick else ("tt", "ff", "ss")):
        if profiles:
            for name in ("dot4", "tile"):
                for setting in profiles:
                    for pairs in (False, True):
                        key = f"{setting}_{name}_{tag}" + ("_pairs" if pairs else "")
                        results[key] = compare(key, lambda: fanout(name, tag, count, setting, pairs),
                                               fanout_data=True)
            continue
        cells = json.loads((operating.PHYSICAL / "cells" / f"{tag}.json").read_bytes())
        for name in ("dot4", "tile"):
            graph = model.arithmetic().build(name)
            key = f"{name}_{tag}"
            results[key] = compare(key, lambda: {"nominal": nominal(graph, cells, count)})
        if tag == "tt":
            results["controls_tt"] = compare("controls_tt", lambda: dict(
                early=nominal(graph, cells, count, cycles=1),
                off=nominal(graph, cells, count, assist=False)))
        for profile in (("short",) if quick else ("short", "tapered")):
            key = f"ocv_{profile}_{tag}"
            results[key] = compare(key, lambda: variation(graph, cells, fields.SHORT, profile, dies))
    if profiles:
        return dict(word_seed=hex(native.SEED), warmup_ms=warmup_ms, batches=results)
    if not results["ocv_short_ff"]["first_failures"]:
        raise ValueError("Missing failing FF variation control")
    return dict(word_seed=hex(native.SEED), independent_seed=fields.SEED, sigma_pct=5,
                independent_dies=dies, warmup_ms=warmup_ms, batches=results)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--quick", action="store_true", help="smoke test at FF with 512 launches")
    group.add_argument("--fanout", nargs="+", choices=("tt", "ff", "ss"),
                       help="run the optimized multi-output TX graphs at selected corners")
    group.add_argument("--accelerated", nargs="+", choices=("tt", "ff", "ss"),
                       help="run the 1.15 µm graphs with shorter transmitter and tap periods")
    group.add_argument("--ss2450", action="store_true", help="check the 2450 ps SS alternative")
    p.add_argument("--compare", type=Path, help="require matching saved inputs, traces and failures")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.ss2450:
        results = run(False, ["ss"], ["ss2450"])
    elif args.accelerated:
        results = run(False, args.accelerated, ["cadence"])
    elif args.fanout:
        results = run(False, args.fanout, ["tapered", "wide"])
    else:
        results = run(args.quick, None, None)
    if args.compare:
        previous = json.loads(args.compare.read_bytes())["batches"]
        if previous.keys() != results["batches"].keys():
            p.error("selected workloads differ from the saved comparison")
        for label, row in results["batches"].items():
            for key in row.keys() - {"cpu", "gpu", "setup_ms"}:
                if row[key] != previous[label][key]:
                    p.error(f"{label} differs from the saved comparison in {key}")
    cpu_name = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                    if line.startswith("model name"))
    results.update(host=cpu_name, python=platform.python_version(),
                   nvcc=subprocess.check_output([os.environ.get("NVCC", "nvcc"), "--version"],
                                                text=True).splitlines()[-1],
                   compiler=subprocess.check_output(["g++", "--version"], text=True).splitlines()[0])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
