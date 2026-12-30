"""Drive the same arithmetic into a routed tile at different clock periods."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from .. import cases, continuous, engine, routed, stress


FIRST = cases.FIRST_CLOCK_FS
COUNT = 10000
SEED = 0x53E6DA4102BC89A7
CAPACITY = 32016
RESULTS = Path(__file__).resolve().parent / "results"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def encode(values):
    return sha256(b"".join(v.to_bytes(8, "little") for v in values)).hexdigest()


def held_out(exclude):
    """Keep both words of every transition pair absent from the VCS burst."""
    seen = set(exclude)
    words = []
    rng = Random(SEED)
    mask = 0xeeeeeeeeeeeeeeee
    while len(words) < COUNT:
        a, b = rng.getrandbits(64), rng.getrandbits(64)
        slot = (len(words) // 2) % 8
        if slot == 6:
            b = a ^ cases.MASK64
        if slot == 7:
            a, b = a & ~mask, b | mask
        if a == b or a in seen or b in seen:
            continue
        words.extend((a, b))
        seen.update((a, b))
    return words


def load_json(path):
    return json.loads(path.read_bytes())


def save(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if isinstance(report, dict) and "periods_ps" in report:
        header = {k: v for k, v in report.items() if k != "periods_ps"}
        body = ",\n".join(f'    "{t}": ' + json.dumps(row, separators=(",", ":"), allow_nan=False)
                          for t, row in report["periods_ps"].items())
        text = json.dumps(header, indent=2, allow_nan=False)[:-2] + ',\n  "periods_ps": {\n' + body + '\n  }\n}'
    else:
        text = json.dumps(report, indent=2, allow_nan=False)
    tmp.write_text(text + "\n")
    tmp.replace(path)


class Tile:
    def __init__(self, folder, corner="tt"):
        info = self.info = load_json(folder / "manifest.json")
        meta = info.get("depth")
        if meta is None:
            trial = continuous.GATE.parents[1] / info["route"] / "trial.json"
            layout = load_json(trial)
            if layout["bits"] != [64, 40, 0] or not info["source_sha256"].items() <= layout["sha256"].items():
                raise ValueError("Gate export differs from the routed tile")
            meta = dict(nominal=layout.get("wave_cycles", 2), trial=trial.parents[2].name,
                        trial_sha256=digest(trial), windows=layout["windows"],
                        stage_widths=[64, 40], phase_ps=0)
        self.k, self.phase = meta["nominal"], meta["phase_ps"]
        self.drive_launch = meta.get("drive_launch", False)
        self.options = {k: meta[k] for k in ("high_ps", "directed", "directed_sha256") if k in meta}
        self.name, self.tag = meta["trial"], corner
        if (not 1 < self.k <= 16 or info["middles"] or meta["stage_widths"] != [64, 40]
                or not isinstance(self.phase, int) or info["top"] != "tiledcompact_wave" or info["words"] != COUNT):
            raise ValueError("Expected a 64-to-40 tile without internal register banks")
        paths = {f"{corner}.sdf": info["annotation"][corner]["sdf_sha256"],
                 "timing.json": info["sha256"]["timing.json"], "routed.v": info["sha256"]["routed.v"]}
        for name, expected in paths.items():
            if digest(folder / name) != expected:
                raise ValueError(f"{name} differs from the staged manifest")
        self.hashes = dict(paths, trial=meta["trial_sha256"])
        self.circuit = routed.load(folder / f"{corner}.sdf")
        self.ports, self.pins = cases.interface(self.circuit, info)
        timing = load_json(folder / "timing.json")
        self.limits = stress.margins(timing, corner, self.pins)
        self.window, = [v for k, v in meta["windows"].items() if k.startswith(corner + "_")]
        directional = continuous.GATE / self.name / "directional.json"
        self.directional = load_json(directional)[corner]
        if self.phase:
            base = continuous.GATE / self.name / f"{corner}.sdf"
            if self.directional["sdf_sha256"] != digest(base):
                raise ValueError("No matching unshifted SDF")
            reference = routed.load(base)
            # Only the leaf clocks change in the synthetic experiment.
            launch, capture = max(0, -self.phase*1000), max(0, self.phase*1000)
            shifted = replace(reference,
                              sources={p: replace(v, clock_fs=v.clock_fs+launch)
                                       for p, v in reference.sources.items()},
                              receivers={p: t+capture for p, t in reference.receivers.items()})
            if shifted != self.circuit:
                raise ValueError("Synthetic clock shift also changed the data or delay model")
        elif self.directional["sdf_sha256"] != paths[f"{corner}.sdf"]:
            raise ValueError("Directional screen uses different timing")
        seeded = cases._words(info["top"], 64, COUNT, int(info["seed"], 16))
        if "directed" in meta:
            prefix = meta["directed"]
            supplied = "".join(w + "\n" for w in prefix).encode()
            if (sha256(supplied).hexdigest() != meta["directed_sha256"]
                    or not 0 < len(prefix) <= COUNT-16
                    or any(w != f"{int(w,16):016x}" for w in prefix)):
                raise ValueError("Directed prefix differs from the vector file")
            seeded[16:16+len(prefix)] = [int(w, 16) for w in prefix]
        self.words = dict(bench=seeded, holdout=held_out(seeded))
        self.answers = {label: [cases._result(info["top"], 32, w) for w in row]
                        for label, row in self.words.items()}

    def metadata(self):
        drive = {"drive_launch": True} if self.drive_launch else {}
        return dict(**drive, **self.options, trial=self.name, corner=self.tag, k=self.k, phase_ps=self.phase, words=COUNT,
                    route_sha256=self.hashes, window=self.window, directional=self.directional,
                    seeds=dict(bench=self.info["seed"], holdout=hex(SEED)),
                    words_sha256={key: encode(values) for key, values in self.words.items()},
                    answers_sha256={key: encode(values) for key, values in self.answers.items()})

    def edges(self, period, k=None):
        return {pin: FIRST + self.circuit.receivers[pin] + 1000 * period * (self.k if k is None else k)
                for pin in self.pins}

    def drive_anchor(self):
        if self.drive_launch:
            return self.circuit.sources[self.info["launches"][0] + "/Q"].clock_fs
        return self.circuit.receivers[self.pins[0]]

    def drive_margin(self, period):
        """Minimum distance from either D polarity to the adjacent launch clocks."""
        anchor = self.drive_anchor()
        return min(period*500 - abs(anchor - s.clock_fs + wire)
                   for s in self.circuit.sources.values() for wire in (s.input_rise_fs, s.input_fall_fs))

    def simulate(self, period, labels, *, probes=(), verify_cpu=False):
        if self.drive_margin(period) <= 0:
            raise ValueError("Drive crosses a launch edge at this period")
        circuit = self.circuit
        if probes:
            circuit = replace(circuit, receivers={**circuit.receivers, **dict.fromkeys(probes, 0)})
        source = engine.WordStreams([self.words[label] for label in labels], self.ports, FIRST, period*1000)
        packed = engine.Packed(circuit, source, CAPACITY)
        gpu = packed.run("cuda")
        stats = {k: gpu.stats[k] for k in ("transitions", "cancellations", "overflow")}
        if verify_cpu:
            cpu = packed.run()
            if cpu.traces != gpu.traces or any(cpu.stats[k] != v for k, v in stats.items()):
                raise ValueError(f"CPU/CUDA queue or count mismatch at {period} ps")
        return dict(zip(labels, gpu.traces, strict=True)), stats

    def score(self, period, traces, label, *, k=None, phase_ps=0, alternatives=False):
        words, expected = self.words[label], self.answers[label]
        checks = dict(sample_errors=0, aperture_errors=0, setup_min_fs=None, hold_min_fs=None)
        first = {p: t + phase_ps*1000 for p, t in self.edges(period, k).items()}
        for bit, pin in enumerate(self.pins):
            stress.check(checks, 0, words, traces[pin], pin, bit, first[pin], period*1000,
                         self.limits[pin], expected)
        if alternatives:
            checks["wrong_depth"] = neighbors(self.pins, traces, first, period, expected)
        return checks


def neighbors(pins, traces, first, period, expected):
    """Compare the sampled bus with the following and preceding launches."""
    bad = [set(), set()]
    for bit, pin in enumerate(pins):
        q = traces[pin]
        j, value = 0, 2
        for i in range(len(expected)):
            t = first[pin] + i * period * 1000
            while j < len(q) and q[j][0] < t:
                value = q[j][1]
                j += 1
            v = 2 if j < len(q) and q[j][0] == t else value
            if i+1 < len(expected) and v != (expected[i+1] >> bit) & 1:
                bad[0].add(i)
            if i and v != (expected[i-1] >> bit) & 1:
                bad[1].add(i)
    return dict(words=len(expected)-1, earlier_k=len(bad[0]), later_k=len(bad[1]))
