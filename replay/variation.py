"""Replay fixed spatial changes to cell delays in a routed tile SDF."""

import argparse
import csv
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import cases, engine, routed, stress
else:
    import cases
    import engine
    import routed
    import stress


def placements(text):
    """Read DEF placement origins and die dimensions in database units."""
    area = re.search(r"DIEAREA \( 0 0 \) \( (\d+) (\d+) \) ;", text)
    if not area or min(map(int, area.groups())) <= 0:
        raise ValueError("Expected a rectangular DEF die starting at (0,0)")
    width, height = map(int, area.groups())
    positions = {}
    for inst, x, y in re.findall(
            r"- (\w+) \w+ .*?\+ (?:PLACED|FIXED) \( (\d+) (\d+) \)", text):
        if inst in positions or int(x) > width or int(y) > height:
            raise ValueError(f"Duplicate or out-of-bounds DEF placement for {inst}")
        positions[inst] = (int(x), int(y))
    return positions, width, height


def factors(def_text, mode, percent):
    """Return each cell's delay multiplier as a ratio of integers."""
    if mode not in ("upper", "split", "x", "y") or type(percent) is not int or abs(percent) >= 100:
        raise ValueError("Expected upper, split, x or y and a signed integer percent in (-100,100)")
    positions, width, height = placements(def_text)
    ratios = {}
    for instance, (x, y) in positions.items():
        upper = 2 * y > height
        n, d = {"upper": (int(upper), 1), "split": (1 if upper else -1, 1),
                "x": (2*x - width, width), "y": (2*y - height, height)}[mode]
        ratios[instance] = (100*d + n*percent, 100*d)
    return ratios


def derate(sdf_text, def_text, mode, percent):
    """Return the modified SDF and count of cell instances with a non-unit factor.

    For upper and split, the signed percentage applies above the horizontal
    midline. Below it, upper leaves cells unchanged and split reverses sign.
    Linear x and y gradients run from -percent to +percent across the die.
    """
    if "(TIMESCALE 1ns)" not in sdf_text:
        raise ValueError("Expected a 1 ns propagation SDF")
    ratios = factors(def_text, mode, percent)
    seen, changed = set(), 0
    lines = []
    instance = None
    for line in sdf_text.splitlines(keepends=True):
        if "(INSTANCE" in line:
            match = re.fullmatch(r"\(INSTANCE(?: (\w+))?\)", line.strip())
            if not match:
                raise ValueError("Expected a flat SDF instance")
            instance = match[1]
            if instance is None:
                lines.append(line)
                continue
            if instance in seen or instance not in ratios:
                raise ValueError(f"Duplicate SDF instance or missing DEF placement for {instance}")
            seen.add(instance)
            numerator, denominator = ratios[instance]
            changed += numerator != denominator
        if "(IOPATH" in line:
            if instance is None:
                raise ValueError("IOPATH outside an instance")

            def scale(match):
                fs = int(match[0].replace(".", ""))
                scaled = (fs * numerator + denominator // 2) // denominator
                return f"{scaled // 1000000}.{scaled % 1000000:06}"

            # These exports use six decimal places in ns for both triplets.
            # Round each arc once in integer fs, including conditional arcs.
            line, count = re.subn(r"(?<=[(:])\d+\.\d{6}(?=[:)])", scale, line)
            if count != 6:
                raise ValueError(f"Expected two nonnegative delay triplets at {instance}")
        lines.append(line)
    if not seen or not sdf_text.count("(IOPATH") or (percent and not changed):
        raise ValueError("Empty SDF or spatial selection")
    return "".join(lines), changed


def load(trial, tag, mode, percent, route=None):
    """Load a generated spatial delay field without editing the original export."""
    manifest = json.loads((trial / "manifest.json").read_text())
    if "synthetic" in manifest:
        raise ValueError("A spatial field must start from a nominal gate export")
    if route is None:
        route = Path(__file__).resolve().parents[2] / "wave-physical" / manifest["route"]
    netlist = trial / "routed.v"
    timing = trial / "timing.json"
    sdf = trial / f"{tag}.sdf"
    layout = route / "routed.def"
    hashes = manifest["sha256"]
    sdf_hash = manifest["annotation"][tag]["sdf_sha256"]
    for path, digest in ((netlist, hashes["routed.v"]), (timing, hashes["timing.json"]),
                         (sdf, sdf_hash), (route / "routed.v", hashes["routed.v"])):
        if sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"{path}: hash differs from the gate manifest")
    data, count = derate(sdf.read_text(), layout.read_text(), mode, percent)
    digest = sha256(data.encode()).hexdigest()
    with TemporaryDirectory() as directory:
        path = Path(directory) / sdf.name
        path.write_text(data)
        path.with_name("routed.v").write_bytes(netlist.read_bytes())
        circuit = routed.load(path)
    cases.interface(circuit, manifest)
    return circuit, dict(tag=tag, mode=mode, percent=percent, changed_cells=count,
                         sdf_sha256=digest, source_sdf_sha256=sdf_hash,
                         routed_def_sha256=sha256(layout.read_bytes()).hexdigest(),
                         timing_sha256=hashes["timing.json"], netlist_sha256=hashes["routed.v"])


def scaled_margins(timing, tag, pins, paths, ratios):
    """Scale the signed library requirement before rounding to ps and adding uncertainty."""
    corner, = (c for c in timing["corners"] if c["name"].startswith(tag + "_"))
    rows = {r["name"]: r for r in corner["endpoints"]}
    seen = set()
    with paths.open() as source:
        for row in csv.DictReader(source, delimiter="\t"):
            pin = row["pin"]
            key = pin + ":" + row["edge"]
            check = {"min": "hold_ps", "max": "setup_ps"}[row["sense"]]
            raw = float(row["margin_ps"])
            if (key, check) in seen or ceil(raw) != rows[key][check]:
                raise ValueError(f"Duplicate or inconsistent {check} at {key}")
            seen.add((key, check))
            n, d = ratios[pin.split("/")[0]]
            rows[key] = dict(rows[key], **{check: ceil(raw * n / d)})
    if len(seen) != 4 * len(pins) or len(rows) != 2 * len(pins):
        raise ValueError("Incomplete endpoint margins")
    scaled = dict(timing, corners=[dict(corner, endpoints=list(rows.values()))])
    return stress.margins(scaled, tag, pins)


def replay(circuit, inputs, capacity, cuda):
    packed = engine.Packed(circuit, inputs, capacity)
    cpu = packed.run()
    stats = {k: cpu.stats[k] for k in ("transitions", "cancellations", "overflow")}
    if cuda:
        gpu = packed.run("cuda")
        if cpu.traces != gpu.traces or any(gpu.stats[k] != v for k, v in stats.items()):
            raise ValueError("CPU and CUDA disagree on pin events or counts")
    return cpu.traces, stats


def apertures(case, traces, period, limits):
    report = dict(setup_min_fs=None, hold_min_fs=None, aperture_errors=0)
    for pin, captures in case.captures.items():
        stress.apertures(report, 0, len(captures), traces[pin], pin, captures[0][0],
                         1000 * period, limits[pin])
    return report


def exercise(trial, circuit, period, tag, limits, nominal, logs, cuda):
    prefix = f"{tag}_{period}"
    stimulus = logs / f"{prefix}_stimulus.log" if logs else None
    case = cases.arithmetic(circuit, trial / "manifest.json", stimulus, period, 2)
    refs = {p: logs / f"{prefix}_bit{i}_events.log"
            for i, p in enumerate(case.captures)} if logs else None
    capacity = 3 * len(next(iter(case.captures.values()))) + 16
    (traces,), counts = replay(circuit, [case.inputs], capacity, cuda)
    report = cases.compare(case, traces, refs)
    if report["trace_errors"]:
        raise ValueError(f"Nominal VCS trace mismatch: {report['first_trace_error']}")
    report.update(counts, period_ps=period, capacity=capacity, checked_vcs=bool(refs))
    report.update(apertures(case, traces, period, limits))
    if limits != nominal:
        report["nominal_aperture_errors"] = apertures(case, traces, period, nominal)["aperture_errors"]
    report["passed"] = not (report["sample_errors"] or report["aperture_errors"])
    return report


def witnesses(circuit, manifest, period, cuda):
    """Isolate the tile_joint2 SS transitions from two consecutive operand pairs."""
    ports, pins = cases.interface(circuit, manifest)
    words = cases._words(manifest["top"], len(ports), manifest["words"], int(manifest["seed"], 16))
    a, b = words[142:144]
    x, y = words[1263:1265]
    # Run a second copy with no next input change. For the other pin, hold
    # each operand long enough to separate its transitions from startup.
    inputs = engine.WordStreams([[a, b], [a, a]], ports, cases.FIRST_CLOCK_FS, 1000 * period)
    (pair, repeated), _ = replay(circuit, inputs, 64, cuda)
    pin = pins[16]
    capture = cases.FIRST_CLOCK_FS + circuit.receivers[pin] + 2000 * period
    (rise, high), (fall, low) = pair[pin]
    if ((high, low) != (1, 0) or rise >= capture or fall == capture
            or repeated[pin] != pair[pin][:1]):
        raise ValueError("Expected a rising then falling two-word witness on bit 16")
    expected = (cases._result(manifest["top"], 32, a) >> 16) & 1
    old = dict(pin=pin, bit=16, words=[hex(a), hex(b)], expected=expected,
               actual=int(fall > capture), capture_fs=capture, fall_fs=fall,
               dt_fs=fall-capture, repeated_actual=repeated[pin][0][1])
    inputs = engine.WordStreams([[a]*3 + [b]*3, [x]*3 + [y]*3], ports,
                                cases.FIRST_CLOCK_FS, 1000 * period)
    (held, settled), _ = replay(circuit, inputs, 64, cuda)
    if held[pin] != [(rise, high), (fall + 2000 * period, low)]:
        raise ValueError("Bit 16 overwrite depends on the initial unknown state")
    pin = pins[38]
    reference = cases.FIRST_CLOCK_FS + circuit.receivers[pin] + 3000 * period
    expected = (cases._result(manifest["top"], 32, y) >> 38) & 1
    late = dict(pin=pin, bit=38, words=[hex(x), hex(y)], expected=expected,
                events_fs=[[t-reference, v] for t, v in settled[pin] if t >= reference])
    return dict(pair=old, settling=late)


def run(trial, extra, logs=None, cuda=False, isolate=False):
    manifest = json.loads((trial / "manifest.json").read_text())
    if manifest["top"] not in cases.TILES:
        raise ValueError("Expected a 2×2 tile")
    route = Path(__file__).resolve().parents[2] / "wave-physical" / manifest["route"]
    timing = json.loads((trial / "timing.json").read_text())
    periods = stress.trial_periods(trial)
    if "ss" not in periods and (extra or isolate):
        raise ValueError("The extra operating points require a two-cycle SS case")
    fields = {}
    report = dict(trial=trial.name, top=manifest["top"], seed=manifest["seed"],
                  words=manifest["words"], uncertainty_ps=timing["uncertainty_ps"],
                  cuda_checked=cuda, latency=2, phase_ps=0, fields=fields)
    for tag, period in periods.items():
        paths = trial / tag / "paths.tsv"
        modes = [("upper", 0), ("x", 5), ("y", 5), ("x", -5), ("y", -5),
                 ("upper", -5), ("split", -5)]
        if tag == "ss":
            modes.extend(("upper", -p) for p in (2, 3, 4))
        for mode, percent in modes:
            label = f"{tag}_{mode if percent else 'nominal'}_{percent}"
            circuit, meta = load(trial, tag, mode, percent, route)
            ratios = factors((route / "routed.def").read_text(), mode, percent)
            nominal = stress.margins(timing, tag, circuit.receivers)
            limits = scaled_margins(timing, tag, circuit.receivers, paths, ratios)
            runs = {}
            fields[label] = dict(meta, paths_sha256=sha256(paths.read_bytes()).hexdigest(), runs=runs)
            step = tag == "ss" and mode in ("upper", "split") and percent == -5
            for p in sorted({period, *extra} if step else {period}, reverse=True):
                row = exercise(trial, circuit, p, tag, limits, nominal, logs if not percent else None, cuda)
                runs[str(p)] = row
                if isolate and tag == "ss" and (step or not percent):
                    row.update(witnesses(circuit, manifest, p, cuda))
                print(f"{label} {p} ps: {row['sample_errors']} bits, {row['aperture_errors']} "
                      f"aperture errors, setup/hold {row['setup_min_fs']}/{row['hold_min_fs']} fs",
                      flush=True, file=sys.stderr)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path, help="gate trial under wave-physical/build/gate")
    parser.add_argument("--logs", type=Path, help="nominal CAE run for all trial periods")
    parser.add_argument("--cuda", action="store_true", help="require CPU and CUDA agreement")
    parser.add_argument("--ss-ps", type=int, nargs="+", default=[],
                        help="additional SS periods for both stepped fields")
    parser.add_argument("--witnesses", action="store_true", help="isolate the tile_joint2 SS examples")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if any(p <= 0 for p in args.ss_ps):
        parser.error("Expected positive periods")
    try:
        report = run(args.trial, args.ss_ps, args.logs, args.cuda, args.witnesses)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    except (KeyError, OSError, ValueError, OverflowError, RuntimeError) as error:
        parser.error(str(error))
    return int(any(not row["passed"] for field in report["fields"].values()
                   for row in field["runs"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
