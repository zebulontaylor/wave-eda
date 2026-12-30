"""Replay the routed controls with shared, static instance delays."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from replay import cases, engine, routed, stress, variation

from .fields import DIES, FIELDS, LONG, SEED, SHORT, STEPS, Site, factors, stimulus, words

EDA = Path(__file__).resolve().parents[2]
PHYSICAL = EDA.parent / "wave-physical"
PRESETS = {"tile_cm2700": dict(tt=2800),
           "compact_cut15": dict(tt=3000, ff=1900, ss=12800),
           "tile_cm3100": dict(tt=3200, ff=2100, ss=12400)}
GUARDED = {"compact_cut15": dict(tt=3200, ff=2000, ss=13500),
           "tile_cm3100": dict(tt=3100, ff=2000, ss=12500)}


def bank(gates, flops, ports, start, end, middle=False):
    """Extract the logic and clock paths for a complete flop-to-flop stage."""
    terminals = [name + "/CLK" for name in start + end] + [name + "/D" for name in end]
    region = {}
    used = set()
    while terminals:
        name = terminals.pop()
        if name == "clk" or name in region:
            continue
        if name.endswith("/Q") and name[:-2] in start:
            used.add(name[:-2])
            continue
        if name not in gates:
            raise ValueError(f"unexpected source {name} in stage")
        region[name] = gates[name]
        terminals.extend(gates[name].inputs)
    if used != set(start):
        raise ValueError("incomplete launch bank")
    for name in start:
        pin = name + "/D"
        if middle:
            # These values are already sampled at the middle flop's local edge.
            region[pin] = routed.Gate(pin, (name,), 2, ((0, 0), (0, 0)))
        else:
            region[pin] = gates[pin]
    return routed._region(region, {x: flops[x] for x in start + end}, start if middle else ports)


def stages(gates, flops, ports, manifest):
    launch, mid, capture = (manifest.get(k, []) for k in ("launches", "middles", "captures"))
    names = launch + mid + capture
    if set(names) != flops.keys() or len(set(names)) != len(names):
        raise ValueError("SDF and manifest flop inventories differ")
    first = bank(gates, flops, ports, launch, mid or capture)
    if mid:
        second = bank(gates, flops, ports, mid, capture, True)
        for name in mid:
            if first.receivers[name + "/D"] != second.sources[name + "/Q"].clock_fs:
                raise ValueError(f"{name} sees two different clocks")
        return first, second
    return (first,)


def sample(queue, first, period, count):
    """Return sparse sampled logic events before clock-to-Q. D starts at X."""
    last = value = 2
    j = 0
    for i in range(count):
        t = first + period * i
        while j < len(queue) and queue[j][0] < t:
            value = queue[j][1]
            j += 1
        if last != value:
            yield t, value
            last = value


def exercise(regions, manifest, stream, period_ps, limits, logs=None, *, base=cases.FIRST_CLOCK_FS):
    period = 1000 * period_ps
    count = len(stream)
    ports = [f"{name}[{i}]" for name in ("rows", "cols") for i in range(32)]
    if [regions[0].sources[n + "/Q"].port for n in manifest["launches"]] != ports:
        raise ValueError("launch order differs from the input packing")
    stimulus = engine.WordStreams([stream], ports, base, period)
    report = dict(period_ps=period_ps, launches=count, setup_min_fs=None, hold_min_fs=None,
                  sample_errors=0, aperture_errors=0)
    for index, region in enumerate(regions):
        packed = engine.Packed(region, stimulus, 3 * count + 16)
        queue, = packed.run().traces
        stimulus = {}
        if index == 0 and len(regions) == 2:
            for pin, clock in region.receivers.items():
                first = base + period + clock
                stress.apertures(report, 0, count, queue[pin], pin, first, period, limits[pin])
                stimulus[pin[:-2] + "/Q"] = list(sample(queue[pin], first, period, count))
            stimulus = [stimulus]
    expected = [cases._result("tiledcompact_wave", 32, w) for w in stream]
    for i, name in enumerate(manifest["captures"]):
        pin = name + "/D"
        first = base + 2 * period + region.receivers[pin]
        stress.check(report, 0, stream, queue[pin], pin, i, first, period, limits[pin], expected)
    first = [report[key] for key in ("first_aperture_error", "first_sample_error") if key in report]
    report["first_bad_launch"] = min((row["launch"] for row in first), default=None)
    report["passed"] = not first
    if logs:
        pins = [x + "/D" for x in manifest["captures"]]
        combined = routed.Circuit(regions[0].sources, [], region.receivers)
        case = cases._build(combined, ports, pins, stream, expected, period_ps, 2, 900 * period_ps, base)
        inputs = logs.with_name(logs.name + "_stimulus.log")
        cases._check_drives(inputs, base + region.receivers[pins[0]], period_ps, stream, expected)
        files = {p: logs.with_name(f"{logs.name}_bit{i}_events.log") for i, p in enumerate(pins)}
        evidence = cases.compare(case, queue, files)
        if evidence["trace_errors"] or evidence["sample_errors"]:
            raise ValueError(f"CAE trace differs: {evidence}")
        digest = sha256()
        for path in [inputs, *files.values()]:
            digest.update(sha256(path.read_bytes()).digest())
        report["cae"] = dict(evidence, sha256=digest.hexdigest())
    return report


def scale(gates, flops, ratios):
    """Scale IOPATH entries in fs once, keeping all INTERCONNECT delays fixed."""
    def pair(name, arc):
        n, d = ratios[name]
        return tuple((t * n + d // 2) // d for t in arc)

    changed = {}
    for pin, gate in gates.items():
        instance = pin.split("/")[0]
        if all(s.startswith(instance + "/") for s in gate.inputs):
            delays = tuple(pair(instance, arc) for arc in gate.delays)
            changed[pin] = replace(gate, delays=delays)
        else:
            changed[pin] = gate
    return changed, {name: pair(name, arc) for name, arc in flops.items()}


class Control:
    def __init__(self, trial, tag):
        self.trial, self.tag = trial, tag
        self.manifest = json.loads((trial / "manifest.json").read_text())
        route = PHYSICAL / self.manifest["route"]
        timing = trial / "timing.json"
        self.paths = trial / tag / "paths.tsv"
        layout = route / "routed.def"
        sdf = trial / f"{tag}.sdf"
        self.hashes = {p.name: sha256(p.read_bytes()).hexdigest()
                       for p in (timing, self.paths, layout, sdf, trial / "routed.v")}
        hashes = self.manifest["sha256"]
        if (self.hashes[sdf.name] != self.manifest["annotation"][tag]["sdf_sha256"]
                or any(self.hashes[k] != hashes[k] for k in ("timing.json", "routed.v"))
                or sha256((route / "routed.v").read_bytes()).hexdigest() != hashes["routed.v"]):
            raise ValueError("stale gate export")
        self.timing = json.loads(timing.read_text())
        self.gates, self.flops, self.ports = routed.read_raw(sdf)
        positions, width, height = variation.placements(layout.read_text())
        self.sites = {name: Site(x / width, y / height, name.startswith(("clkbuf_", "wp_launch_delay_")))
                      for name, (x, y) in positions.items()}

    def prepare(self, mode, percent, die=0):
        f = factors(self.sites, mode, percent, die)
        ratios = {name: (round(value * 10**12), 10**12) for name, value in f.items()}
        if mode in ("x", "y", "split"):
            layout = PHYSICAL / self.manifest["route"] / "routed.def"
            ratios = variation.factors(layout.read_text(), mode, percent)
        g, flops = scale(self.gates, self.flops, ratios)
        regions = stages(g, flops, self.ports, self.manifest)
        pins = [pin for c in regions for pin in c.receivers]
        limits = variation.scaled_margins(self.timing, self.tag, pins, self.paths, ratios)
        return regions, limits, ratios

    def run(self, mode, percent, period_ps, count, die=0, logs=None):
        regions, limits, _ = self.prepare(mode, percent, die)
        return exercise(regions, self.manifest, words(count), period_ps, limits, logs)


def sweep(control, period):
    """Check both stress signs without assuming monotonic failure."""
    first_bad = {}
    for mode in FIELDS:
        first_bad[mode] = {
            str(p): control.run(mode, p, period, SHORT)["first_bad_launch"]
            for e in STEPS for p in (-e, e)
        }
    samples = [control.run("independent", 5, period, SHORT, die) for die in range(DIES)]
    first_bad["independent"] = [r["first_bad_launch"] for r in samples]
    return first_bad


def streams(control, period):
    checks = {"nominal": control.run("common", 0, period, LONG)}
    for mode in FIELDS:
        for p in (-5, 5):
            checks[f"{mode}{p:+d}"] = control.run(mode, p, period, LONG)
    return checks


def main():
    import sys

    report = dict(seed=SEED, sigma_pct=5, long=stimulus(LONG), short=stimulus(SHORT),
                  uncertainty_ps=20, layouts={})
    for name, presets in PRESETS.items():
        cases_by_corner = report["layouts"][name] = {}
        for tag, period in presets.items():
            control = Control(PHYSICAL / "build/gate" / name, tag)
            if control.timing["uncertainty_ps"] != report["uncertainty_ps"]:
                raise ValueError("unexpected timing uncertainty")
            row = dict(sha256=control.hashes, preset_ps=period)
            cases_by_corner[tag] = row
            print(f"Replaying {name} {tag} at {period} ps", file=sys.stderr, flush=True)
            row["short"] = sweep(control, period)
            row["long"] = streams(control, period)
            if not row["long"]["nominal"]["passed"]:
                raise ValueError("nominal arithmetic failed")
            guard = GUARDED.get(name, {}).get(tag)
            if guard:
                print(f"Replaying {name} {tag} at {guard} ps", file=sys.stderr, flush=True)
                row["guarded_ps"] = guard
                row["guarded"] = streams(control, guard)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
