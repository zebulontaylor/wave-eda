"""Test held-out words at both ends of the routed tile clock and data budgets."""

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from . import cases, engine, routed, stress, variation

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "wave-lab/reports/calibration"
VALIDATION = REPORTS / "robust/validation"
RESULTS = Path(__file__).resolve().parent / "results"
SEED = 0x67C100C42A7E8D58
STREAMS, LENGTH = 8, 256
CAPACITY = 4 * LENGTH + 16
MEMORY_MIB = 192
LAYOUTS = ("tile_cm3100", "tile_r3")
TAGS = ("tt", "ff", "ss")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inputs():
    """Six random streams, one complement train and one alternating nibble train."""
    streams = [stress.stream(SEED, i, LENGTH, 64) for i in range(STREAMS)]
    words = set().union(*streams)
    reference = cases._words("tiledcompact_wave", 64, 10000, 0xd1b54a32d192ed03)
    if len(words) != STREAMS * LENGTH or words.intersection(reference):
        raise ValueError("Held-out words overlap the VCS test or each other")
    return streams


def word_hash(streams):
    return sha256(b"".join(w.to_bytes(8, "little") for row in streams for w in row)).hexdigest()


def records(layout):
    if layout == "tile_cm3100":
        folder, inputs = REPORTS / layout, VALIDATION / "reference_inputs.json"
    else:
        folder = VALIDATION / layout
        inputs = folder / "launch_inputs.json"
    return {"measured": folder / "ocv/measured.json", "launch": inputs,
            "replay": RESULTS / f"auto_{layout}_ocv.json"}


def ratio(t, percent):
    return (t * (100 + percent) + 50) // 100


def perturb(circuit, floor, percent, shift):
    """Perturb data arcs coherently, leaving the receiver clock and requirements fixed."""
    def scaled(pair):
        return tuple(ratio(t, percent) for t in pair)

    sources = {}
    for pin, src in circuit.sources.items():
        # Move the external D wires against the internal data-path change.
        sources[pin] = replace(src, clock_fs=floor + ratio(src.clock_fs - floor, percent) + shift,
                               rise_fs=ratio(src.rise_fs, percent), fall_fs=ratio(src.fall_fs, percent),
                               input_rise_fs=ratio(src.input_rise_fs, -percent),
                               input_fall_fs=ratio(src.input_fall_fs, -percent))
    nodes = [replace(g, delays=tuple(map(scaled, g.delays))) for g in circuit.nodes]
    return replace(circuit, sources=sources, nodes=nodes)


def launch_check(circuit, reference, period_ps):
    """Check both D polarities on every input under the half-period drive convention."""
    anchor = circuit.receivers[reference["capture"] + "/D"]
    half = period_ps * 500
    guard = reference["uncertainty_ps"] * 1000
    setup, hold, offsets = [], [], []
    for pin, source in circuit.sources.items():
        row = reference["pins_fs"][pin[:-2]]
        skew = source.clock_fs - anchor
        offsets.append(skew)
        for i, wire in enumerate((source.input_rise_fs, source.input_fall_fs)):
            setup.append(half + skew - wire - max(0, guard + row["SETUP"][i]))
            hold.append(half - skew + wire - max(0, guard + row["HOLD"][i]))
    return dict(offset_fs=[min(offsets), max(offsets)], input_setup_fs=min(setup),
                input_hold_fs=min(hold))


def scenarios(period, spread, *, fallback=False):
    """Pair slow data with the shortest clock, and fast data with the longest."""
    yield "nominal", 0, period, 0
    guard = 5 + (period + 999) // 1000
    for sign, name in ((1, "late"), (-1, "early")):
        for amount in (2, 5):
            yield f"{name}_{amount}", sign*amount, period-sign*guard, sign*20000
        # Deliberately count the offset change again, beyond the static budget.
        shift = sign*(20000 + (spread*5+99)//100)
        yield f"{name}_extra", sign*5, period-sign*guard, shift
        if fallback:
            slower = period + 100
            yield f"{name}_fallback", sign*5, slower-sign*(5+(slower+999)//1000), shift


def witnesses(queue, first, period, limits, index, pin, bit, words, answers):
    """Preserve the signed distance to the capture edge and the surrounding operands."""
    for j, (time, value) in enumerate(queue):
        setup, hold = limits[value] if value < 2 else map(max, zip(*limits))
        i, dt = divmod(time - first, period)
        for launch, margin, distance in ((i, hold, dt), (i+1, setup, dt-period)):
            if not (0 <= launch < len(words) and abs(distance) <= margin):
                continue
            if distance and abs(distance) == margin:
                continue
            start = max(0, launch - 2)
            yield dict(stream=index, launch=launch, pin=pin, output_bit=bit, capture_fs=time-distance,
                       expected=(answers[launch] >> bit) & 1, distance_fs=distance,
                       required_fs=margin, slack_fs=abs(distance)-margin,
                       first_word=start, words=[hex(w) for w in words[start:launch+3]],
                       events_fs=queue[max(0, j-1):j+2])


def exercise(circuit, words, answers, ports, pins, limits, period, first):
    batch = min(4, stress.batch_limit(circuit, CAPACITY, MEMORY_MIB))
    report = dict(batch=batch, sample_errors=0, aperture_errors=0, setup_min_fs=None,
                  hold_min_fs=None, transitions=0, cancellations=0)
    for start in range(0, len(words), batch):
        block = words[start:start+batch]
        drive = engine.WordStreams(block, ports, first, period*1000)
        traces, stats = variation.replay(circuit, drive, CAPACITY, True)
        if stats["overflow"]:
            raise OverflowError("Truncated holdout queue")
        for key in ("transitions", "cancellations"):
            report[key] += stats[key]
        for i, queues in enumerate(traces, start):
            for bit, pin in enumerate(pins):
                t = first + circuit.receivers[pin] + period*2000
                before = report["aperture_errors"]
                stress.check(report, i, words[i], queues[pin], pin, bit, t, period*1000,
                             limits[pin], answers[i])
                if report["aperture_errors"] != before:
                    failures = list(witnesses(queues[pin], t, period*1000, limits[pin],
                                              i, pin, bit, words[i], answers[i]))
                    if len(failures) != report["aperture_errors"] - before:
                        raise ValueError("Could not reconstruct all aperture violations")
                    report.setdefault("witnesses", []).extend(failures)
    return report


def corner(trial, tag, manifest, recorded, timing, reference, words, answers):
    path = trial / f"{tag}.sdf"
    if digest(path) != recorded["sdf_sha256"] or digest(path) != reference["sdf_sha256"]:
        raise ValueError("Trial, nominal replay and launch SDF differ")
    circuit = routed.load(path)
    ports, pins = cases.interface(circuit, manifest)
    anchor = circuit.receivers[pins[0]]
    if (anchor != reference["clocks_fs"][reference["capture"]]
            or pins[0] != reference["capture"] + "/D"):
        raise ValueError("Wrong drive reference clock")
    for pin, src in circuit.sources.items():
        if (src.clock_fs != reference["clocks_fs"][pin[:-2]]
                or [src.input_rise_fs, src.input_fall_fs] != reference["pins_fs"][pin[:-2]]["wire"]):
            raise ValueError(f"{pin}: clock or wire differs from the measured launch bank")
    floor = (min(*circuit.receivers.values(), *(s.clock_fs for s in circuit.sources.values())) // 1000 - 1) * 1000
    spread = max(abs(source.clock_fs - anchor) for source in circuit.sources.values())
    limits = stress.margins(timing, tag, pins)
    result = dict(sdf_sha256=digest(path), clock_floor_fs=floor, reference_fs=anchor, runs={})
    fallback = trial.name == "auto_tile_r3_ocv"
    for key, p, period, shift in scenarios(recorded["period_ps"], spread, fallback=fallback):
        dut = perturb(circuit, floor, p, shift)
        row = dict(delta_percent=p, period_ps=period, shift_fs=shift, **launch_check(dut, reference, period))
        row.update(exercise(dut, words, answers, ports, pins, limits, period, recorded["first_source_fs"]))
        row["passed"] = (min(row["input_setup_fs"], row["input_hold_fs"]) > 0
                         and not row["sample_errors"] and not row["aperture_errors"])
        result["runs"][key] = row
        print(trial.name, tag, key, row["passed"], row["setup_min_fs"], row["hold_min_fs"],
              row["input_hold_fs"], flush=True)
    return result


def run(layout):
    trial = ROOT / "wave-physical/build/gate" / f"auto_{layout}_ocv"
    paths = records(layout)
    reports = {k: json.loads(p.read_bytes()) for k, p in paths.items()}
    manifest = json.loads((trial / "manifest.json").read_bytes())
    if (manifest != reports["measured"]["manifest"] or manifest["top"] != "tiledcompact_wave"
            or not reports["replay"]["passed"] or digest(trial / "timing.json") != manifest["sha256"]["timing.json"]):
        raise ValueError("Gate export and nominal CAE comparison differ")
    timing = json.loads((trial / "timing.json").read_bytes())
    words = inputs()
    answers = [[cases._result(manifest["top"], 32, w) for w in row] for row in words]
    result = dict(layout=layout, streams=STREAMS, words=LENGTH, seed=hex(SEED), cuda_checked=True,
                  capacity=CAPACITY, memory_mib=MEMORY_MIB, words_sha256=word_hash(words),
                  answers_sha256=word_hash(answers), sources={k: digest(p) for k, p in paths.items()},
                  netlist_sha256=manifest["sha256"]["routed.v"], corners={})
    for tag in TAGS:
        result["corners"][tag] = corner(trial, tag, manifest, reports["replay"]["cases"][tag],
                                         timing, reports["launch"][tag], words, answers)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layout", choices=LAYOUTS, required=True)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    report = run(options.layout)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, indent=2) + "\n")
    raise SystemExit(int(any(not r["passed"] for c in report["corners"].values()
                             for k, r in c["runs"].items() if not k.endswith("_extra"))))
