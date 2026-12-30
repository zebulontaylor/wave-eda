"""Replay a Waveflow selection with fixed data delay changes and capture skew."""

import argparse
import csv
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sys

from replay import cases, engine, stress
from . import route
from .measure import BUILD, _library


def _strobe_roots(sdf, code):
    """Measure delay to each strobe output before the separate CTS trees."""
    if str(route.PHYSICAL) not in sys.path:
        sys.path.insert(0, str(route.PHYSICAL))
    from gate.integrated import clock_insertions

    # Tap both roots as zero-delay leaves for the gate bench's path reader.
    banks = ("launch", "capture")
    zero = "(0.000000:0.000000:0.000000)"
    probes = "".join(f"\n    (INTERCONNECT wp_strobe_{b}/X {b}/CLK {zero} {zero})"
                     for b in banks)
    text = sdf.read_text().replace("(ABSOLUTE", "(ABSOLUTE" + probes, 1)
    return clock_insertions(text, banks, code)[0]


def _shift_clocks(circuit, launch, capture):
    sources = {pin: replace(s, clock_fs=s.clock_fs + launch) for pin, s in circuit.sources.items()}
    receivers = {pin: clock + capture for pin, clock in circuit.receivers.items()}
    return replace(circuit, sources=sources, receivers=receivers)


def _derate(circuit, rise_ppm, fall_ppm, seed=None):
    """Scale the data cone, including CLK to Q. Clock insertion stays unchanged."""
    rng = Random(seed) if seed is not None else None
    if rng:
        # Apply one sign to each instance and all its incoming wires. Name
        # order keeps the field the same across corners and graph traversals.
        names = {name.split("/")[0] for name in circuit.sources}
        names.update(node.name.split("/")[0] for node in circuit.nodes)
        signs = {name: rng.choice((-1, 1)) for name in sorted(names)}

    def scale(name, pair):
        sign = signs[name.split("/")[0]] if rng else 1
        return tuple((delay * (1_000_000 + sign * ppm) + 500_000) // 1_000_000
                     for delay, ppm in zip(pair, (rise_ppm, fall_ppm)))

    sources = {}
    for name, source in circuit.sources.items():
        rise, fall = scale(name, (source.rise_fs, source.fall_fs))
        sources[name] = replace(source, rise_fs=rise, fall_fs=fall)
    nodes = [replace(node, delays=tuple(scale(node.name, pair) for pair in node.delays))
             for node in circuit.nodes]
    return replace(circuit, sources=sources, nodes=nodes)


def _inputs(circuit, ports, words, period_fs):
    # Words are already sampled at the launch bank. Only model the timed region.
    inputs = {}
    for name, source in circuit.sources.items():
        bit = ports.index(source.port)
        inputs[name] = [(n * period_fs + source.clock_fs, (word >> bit) & 1)
                        for n, word in enumerate(words)
                        if n == 0 or (word ^ words[n-1]) & (1 << bit)]
    return inputs


def _replay(circuit, inputs, words, expected, limits, period_ps, cycles, skew_ps):
    period = 1000 * period_ps
    capacity = 3 * len(words) + 16
    _library()
    while True:
        try:
            result = engine.Packed(circuit, [inputs], capacity).run(build=BUILD)
            break
        except OverflowError:
            if capacity >= 32 * len(words):
                raise
            capacity *= 2

    row = dict(captures=len(words) * len(circuit.receivers),
               sample_errors=0, aperture_errors=0, setup_min_fs=None, hold_min_fs=None,
               cancellations=result.stats["cancellations"])
    for bit, (pin, clock) in enumerate(circuit.receivers.items()):
        first = cycles * period + clock + skew_ps * 1000
        stress.check(row, 0, words, result.traces[0][pin], pin, bit, first, period,
                     limits[pin], expected)
    row["passed"] = not (row["sample_errors"] or row["aperture_errors"])
    return row


@dataclass(frozen=True)
class _Profile:
    period_ps: int
    rise_ppm: int = 0
    fall_ppm: int = 0
    capture_skew_ps: int = 0
    launch_shift_fs: int = 0
    capture_shift_fs: int = 0
    field_seed: int | None = None


def _profiles(point, ppm, skew, samples, seed, roots):
    nominal, short, long = (point[k] for k in ("period_ps", "short_ps", "long_ps"))
    if not all(type(p) is int for p in (short, nominal, long)) or not 0 < short <= nominal <= long:
        raise ValueError("Invalid period limits")
    if 2 * skew >= short:
        raise ValueError("Skew must be less than half a period")
    setup = _Profile(short, ppm, ppm, -skew)
    hold = _Profile(long, -ppm, -ppm, skew)
    yield "nominal", _Profile(nominal)
    yield "slow", _Profile(nominal, ppm, ppm)
    yield "fast", _Profile(nominal, -ppm, -ppm)
    yield "setup", setup
    yield "hold", hold
    if roots:
        launch = (roots["launch"] * ppm + 500_000) // 1_000_000
        capture = (roots["capture"] * ppm + 500_000) // 1_000_000
        yield "strobe_setup", replace(setup, launch_shift_fs=launch, capture_shift_fs=-capture)
        yield "strobe_hold", replace(hold, launch_shift_fs=-launch, capture_shift_fs=capture)
    yield "slow_rise", _Profile(short, ppm, -ppm)
    yield "slow_fall", _Profile(short, -ppm, ppm)
    for i in range(samples):
        yield f"sample_{i}", _Profile(short, ppm, ppm, field_seed=seed + i)


def _timing(sdf, tag, point, table, manifest):
    timing_path = sdf.with_name("timing.json")
    code = point["code"]
    integrated = table.get("integrated")
    if integrated:
        selected = table["scenarios"][tag]["codes"][code]
        timing_hash = selected["timing_sha256"]
    else:
        if code is not None or point["phase_ps"] != 0:
            raise ValueError("Expected fixed zero phase or a jointly routed strobe")
        timing_hash = table["sha256"]["timing.json"]
        if timing_hash != manifest["sha256"]["timing.json"]:
            raise ValueError(f"{tag}: settings refer to different timing checks")
    timing_data = timing_path.read_bytes()
    if sha256(timing_data).hexdigest() != timing_hash:
        raise ValueError(f"{timing_path}: timing hash mismatch")
    timing = json.loads(timing_data)
    if integrated and ("paths_sha256" in selected or sdf.with_name("normalized.tsv").exists()):
        # Undo the arrival offset applied by the joint exporter. This shifts
        # the library margins back to the actual receiver edge before clipping.
        from strobe.integrate.measure import normalization

        paths = sdf.with_name("paths.tsv").read_bytes()
        if sha256(paths).hexdigest() != selected["paths_sha256"]:
            raise ValueError(f"{tag}: paths hash mismatch")
        shift = normalization(csv.DictReader(paths.decode().splitlines(), delimiter="\t"))
        for endpoint in timing["corners"][0]["endpoints"]:
            endpoint["setup_ps"] += shift
            endpoint["hold_ps"] -= shift
    return timing, timing_hash


def screen(gate, settings, *, ppm=50000, skew_ps=20, samples=0, seed=1, limit=None, corners=None):
    """Run each field against the same uninterrupted reference stream and selected clock."""
    if (any(type(n) is not int or n < 0 for n in (ppm, skew_ps, samples, seed))
            or ppm >= 1_000_000 or (limit is not None and (type(limit) is not int or limit < 2))):
        raise ValueError("Expected nonnegative parameters, ppm below 1e6 and at least two words")
    gate, settings = Path(gate), Path(settings)
    path = gate / "manifest.json"
    manifest_data, settings_data = path.read_bytes(), settings.read_bytes()
    manifest, table = json.loads(manifest_data), json.loads(settings_data)
    integrated = bool(table.get("integrated"))
    if (manifest.get("middles") or manifest.get("integrated") or manifest.get("synthetic")
            or table.get("top", manifest["top"]) != manifest["top"]):
        raise ValueError("Expected matching settings and a nominal single-region preflight")
    cycles = table["capture_cycles"]
    if type(cycles) is not int or cycles < 1:
        raise ValueError("Expected a positive capture latency")
    tags = list(manifest["annotation"] if corners is None else corners)
    if not tags or len(set(tags)) != len(tags) or not set(tags) <= manifest["annotation"].keys():
        raise ValueError("Expected distinct corners in the gate manifest")
    report = dict(top=manifest["top"], integrated=integrated, capture_cycles=cycles,
                  manifest_sha256=sha256(manifest_data).hexdigest(),
                  settings_sha256=sha256(settings_data).hexdigest(),
                  ppm=ppm, skew_ps=skew_ps, samples=samples, seed=seed, corners={})
    for tag in tags:
        sdf, point, digest = route._source(gate, manifest, table, settings.parent, tag)
        code = point["code"]
        roots = _strobe_roots(sdf, code) if integrated else None
        timing, timing_hash = _timing(sdf, tag, point, table, manifest)
        circuit = route.load(sdf, manifest, code)
        ports, pins = cases.interface(circuit, manifest)
        circuit.receivers = {pin: circuit.receivers[pin] for pin in pins}
        limits = stress.margins(timing, tag, pins)
        words, expected = route._stimulus(path, manifest, ports, pins)
        words, expected = words[:limit], expected[:limit]
        runs, stimuli = {}, {}
        for name, profile in _profiles(point, ppm, skew_ps, samples, seed, roots):
            field = _shift_clocks(circuit, profile.launch_shift_fs, profile.capture_shift_fs)
            field = _derate(field, profile.rise_ppm, profile.fall_ppm, profile.field_seed)
            key = profile.period_ps, profile.launch_shift_fs
            if key not in stimuli:
                stimuli[key] = _inputs(field, ports, words, profile.period_ps * 1000)
            row = _replay(field, stimuli[key], words, expected, limits, profile.period_ps,
                          cycles, profile.capture_skew_ps)
            runs[name] = dict(row, **asdict(profile))
        report["corners"][tag] = dict(sdf_sha256=digest, timing_sha256=timing_hash,
                                      strobe_rise_fs=roots,
                                      code=code, words=len(words), uncertainty_ps=timing["uncertainty_ps"],
                                      runs=runs, passed=all(r["passed"] for r in runs.values()))
    report["passed"] = all(c["passed"] for c in report["corners"].values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", type=Path)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ppm", type=int, default=50000)
    parser.add_argument("--skew-ps", type=int, default=20)
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--corner", action="append", dest="corners")
    args = vars(parser.parse_args())
    output = args.pop("output")
    try:
        report = screen(**args)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n")
    except (KeyError, ValueError, RuntimeError, OSError, OverflowError) as error:
        parser.error(str(error))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
