"""Reconstruct gate-bench launches and compare receiver events in integer fs."""

from dataclasses import dataclass, field
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import re

FIRST_CLOCK_FS = 50_001_000
MASK64 = (1 << 64) - 1
BITS = "01xz"
TILES = {"tiled_wave", "tiledcsa_wave", "tiledcompact_wave"}


@dataclass
class Case:
    """Q events start at the leaf clock, before clock-to-Q. Each D capture
    records (time in fs, expected launch ID, expected bit). Individual logs
    can close earlier than end_fs because of receiver clock skew.
    """

    inputs: dict[str, list[tuple[int, int]]]
    captures: dict[str, list[tuple[int, int, int]]]
    end_fs: int
    pin_ends: dict[str, int] = field(default_factory=dict)


def _build(circuit, ports, pins, words, results, period_ps, latency, tail, first_source_fs=FIRST_CLOCK_FS):
    if (type(period_ps) is not int or period_ps <= 0
            or type(latency) is not int or latency not in (1, 2)):
        raise ValueError("expected a positive period in ps and latency of 1 or 2")
    if len(pins) != len(circuit.receivers) or set(pins) != circuit.receivers.keys():
        raise ValueError("capture pins do not match the routed receivers")
    if sorted(ports) != sorted(s.port for s in circuit.sources.values()):
        raise ValueError("launch ports do not match the routed sources")
    period = period_ps * 1000
    inputs = {}
    for pin, source in circuit.sources.items():
        bit = ports.index(source.port)
        start = first_source_fs + source.clock_fs
        # After the first word, the bench drives on the half period measured
        # from receiver 0. Each change must reach D between launch edges.
        skew = circuit.receivers[pins[0]] - source.clock_fs
        wires = (source.input_fall_fs, source.input_rise_fs)
        changes = []
        previous = 2
        for i, word in enumerate(words):
            value = (word >> bit) & 1
            if value != previous:
                delay = wires[value]
                if (i == 0 and 1000 + delay >= start) or (
                        i > 0 and abs(skew + delay) >= period // 2):
                    raise ValueError(f"{source.port}: drive misses launch {i}")
                changes.append((start + i * period, value))
                previous = value
        inputs[pin] = changes

    captures, ends = {}, {}
    for bit, pin in enumerate(pins):
        first = first_source_fs + circuit.receivers[pin] + latency * period
        captures[pin] = [(first + i * period, i, (value >> bit) & 1)
                         for i, value in enumerate(results)]
        ends[pin] = captures[pin][-1][0] + tail
    return Case(inputs, captures, max(ends.values()), ends)


def _words(top, width, count, seed, benchmark=False):
    """Reproduce stream_tb's directed prefix and 64-bit xorshift tail."""
    if type(count) is not int or count <= 0:
        raise ValueError("expected a positive number of launches")
    if type(seed) is not int or not 0 < seed <= MASK64:
        raise ValueError("expected a nonzero unsigned 64-bit seed")
    mask = (1 << width) - 1
    if benchmark:
        stream = [seed]
    elif top == "parity_wave":
        stream = [(1 << i) - 1 for i in range(65)]
    else:
        # For Hamming distance, full scale requires opposite operands.
        full = 0xfff if top == "small_hd_wave" else mask
        stream = [0, full] * 8
        stream.extend(1 << i for i in range(width))
        stream.extend(mask ^ (1 << i) for i in range(width))
        alternating = 0x55555555aaaaaaaa if top in TILES else 0x5555aaaa & mask
        stream.extend([alternating, mask ^ alternating] * 8)
    word = seed
    while len(stream) < count:
        word ^= (word << 13) & MASK64
        word ^= word >> 7
        word ^= (word << 17) & MASK64
        stream.append(word & mask)
    return stream[:count]


def parity(circuit, period_ps, latency, words=10000, seed=None):
    """Use the parity bench stream, or start xorshift at seed for benchmarks."""
    stream = _words("parity_wave", 64, words, MASK64 if seed is None else seed,
                    benchmark=seed is not None)
    results = [word.bit_count() & 1 for word in stream]
    ports = [f"data[{i}]" for i in range(64)]
    return _build(circuit, ports, ["_126_/D"], stream, results,
                  period_ps, latency, 750 * period_ps)


def _dot4(a, b):
    return sum(((a >> i) & 15) * ((b >> i) & 15) for i in range(0, 16, 4))


def _result(top, width, word):
    if top == "parity_wave":
        return word.bit_count() & 1
    a = word & ((1 << width) - 1)
    b = word >> width
    if top == "small_hd_wave":
        return sum((((a ^ b) >> (3*i)) & 7).bit_count() << (2*i) for i in range(4))
    if top in TILES:
        # Each row and column contains four nibbles. Pack the four sums
        # in row-major order with row 0, column 0 at the low end.
        return sum(_dot4(a >> (16*r), b >> (16*c)) << (10*(2*r + c))
                   for r in range(2) for c in range(2))
    return _dot4(a, b)


def _check_drives(path, start, period_ps, words, results):
    with Path(path).open() as f:
        for i, (line, word) in enumerate(zip_longest(f, words)):
            if line is None or word is None:
                raise ValueError(f"unexpected stimulus length at launch {i}")
            row = line.split()
            drive = 1000 if i == 0 else start + (2*i - 1) * 500 * period_ps
            if (len(row) != 5 or row[:3] != ["W", str(drive), str(i)]
                    or not all(re.fullmatch("[0-9a-fA-F]+", token) for token in row[3:])):
                raise ValueError(f"invalid W record at launch {i}")
            if int(row[3], 16) != word or int(row[4], 16) != results[i]:
                raise ValueError(f"unexpected input or result at launch {i}")


def _custom_banks(design):
    """Expand ports in packed bit order, keeping scalar routed names unindexed."""
    names, banks = {"clk"}, []
    if not isinstance(design, dict):
        raise ValueError("expected a custom design manifest")
    for key in ("launch", "capture"):
        entries = design.get(key)
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"expected a nonempty custom {key} bank")
        ports = []
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != 2:
                raise ValueError(f"expected a name and width in the {key} bank")
            name, width = entry
            if (not isinstance(name, str) or not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", name)
                    or name in names):
                raise ValueError(f"invalid or repeated {key} port name")
            if type(width) is not int or not 1 <= width <= 64 - len(ports):
                raise ValueError(f"expected 1..64 total {key} bits")
            names.add(name)
            ports.extend([name] if width == 1 else [f"{name}[{i}]" for i in range(width)])
        banks.append(ports)
    return banks


def _custom_stream(path, manifest, inputs, outputs):
    """Read the staged reference, independently of the VCS stimulus log."""
    count = manifest["words"]
    if type(count) is not int or count <= 0 or manifest["seed"] is not None:
        raise ValueError("expected a positive custom vector count and a null seed")
    for key in ("manifest_sha256", "vectors_sha256"):
        value = manifest["custom"].get(key)
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError(f"missing or malformed custom {key}")
    data = Path(path).with_name("vectors.hex").read_bytes()
    if sha256(data).hexdigest() != manifest["sha256"]["vectors.hex"]:
        raise ValueError("vectors.hex hash differs from the trial manifest")
    digits = (inputs + outputs + 3) // 4
    if len(data) != count * (digits + 1):
        raise ValueError("unexpected vectors.hex length")
    words, results = [], []
    record = re.compile(rb"[0-9a-f]{%d}\n" % digits)
    for i in range(count):
        row = data[i*(digits+1):(i+1)*(digits+1)]
        if not record.fullmatch(row) or (value := int(row, 16)) >> (inputs+outputs):
            raise ValueError(f"invalid vectors.hex word at launch {i}")
        words.append(value & ((1 << inputs) - 1))
        results.append(value >> inputs)
    return words, results


def interface(circuit, manifest):
    """Verify launch bit order and return ordered input ports and capture pins."""
    top = manifest["top"]
    names = ["a", "b"]
    if "custom" in manifest:
        ports, captures = _custom_banks(manifest["custom"])
        names = [name for name, _ in manifest["custom"]["launch"]]
        outputs = len(captures)
    elif top == "parity_wave":
        names, width, outputs = ["data"], 64, 1
    elif top in TILES:
        names, width, outputs = ["rows", "cols"], 32, 40
    elif top == "small_hd_wave":
        width, outputs = 12, 8
    elif top in ("dot4_wave", "dot4csa_wave", "dot4compact_wave"):
        width, outputs = 16, 10
    else:
        raise ValueError(f"unsupported arithmetic top {top}")
    if "custom" not in manifest:
        ports = [f"{name}[{i}]" for name in names for i in range(width)]
    if manifest["inputs"] != names or len(manifest["captures"]) != outputs:
        raise ValueError(f"unexpected ports for {top}")
    pins = [f"{name}/D" for name in manifest["captures"]]
    sources = {f"{name}/Q": port for name, port in zip(manifest["launches"], ports)}
    if len(sources) != len(ports) or len(manifest["launches"]) != len(ports) or sources != {
            pin: source.port for pin, source in circuit.sources.items()}:
        raise ValueError("manifest launch order disagrees with routed ports")
    if len(pins) != len(circuit.receivers) or set(pins) != circuit.receivers.keys():
        raise ValueError("manifest capture pins disagree with the routed receivers")
    return ports, pins


def arithmetic(circuit, manifest_path, stimulus_path, period_ps, latency, first_source_fs=FIRST_CLOCK_FS,
               stop_fs=None):
    """Generate stream_tb launches and check its W log unless stimulus_path is None."""
    manifest = json.loads(Path(manifest_path).read_text())
    top = manifest["top"]
    ports, pins = interface(circuit, manifest)
    if "custom" in manifest:
        words, results = _custom_stream(manifest_path, manifest, len(ports), len(pins))
    else:
        width = len(ports) // len(manifest["inputs"])
        seed = manifest["seed"]
        if not isinstance(seed, str) or not re.fullmatch("0x[0-9a-fA-F]{1,16}", seed):
            raise ValueError("expected a hexadecimal seed in the trial manifest")
        words = _words(top, len(ports), manifest["words"], int(seed, 16))
        results = [_result(top, width, word) for word in words]
    start = first_source_fs + circuit.receivers[pins[0]]
    if stop_fs is not None:
        # The bench drives on falling edges. Include even words still in flight
        # when a failed Q check stops the simulation.
        n = 1 + (stop_fs - start + 500 * period_ps) // (1000 * period_ps)
        if n <= latency or n >= len(words):
            raise ValueError("Expected an early stop while launches were active")
        words, results = words[:n], results[:n]
    if stimulus_path is not None:
        _check_drives(stimulus_path, start, period_ps, words, results)
    case = _build(circuit, ports, pins, words, results, period_ps, latency, 900 * period_ps,
                  first_source_fs)
    if stop_fs is not None:
        case.end_fs = stop_fs
        case.pin_ends.clear()
        # The last recorded drive can still be waiting for its launch clock.
        for changes in case.inputs.values():
            changes[:] = [e for e in changes if e[0] <= stop_fs]
        for samples in case.captures.values():
            samples[:] = [row for row in samples if row[0] <= stop_fs]
    return case


def _read_trace(path, stop_fs=None):
    changes, captures = [], []
    end = None
    last = -1
    with Path(path).open() as f:
        for number, line in enumerate(f, 1):
            row = line.split()
            if end is not None or len(row) < 2 or not re.fullmatch("[0-9]+", row[1]):
                raise ValueError(f"{path}:{number}: malformed event or record after E")
            t = int(row[1])
            if t < last:
                raise ValueError(f"{path}:{number}: decreasing timestamp")
            last = t
            if row[0] == "D" and len(row) == 3 and re.fullmatch("[01xz]", row[2]):
                changes.append((t, BITS.index(row[2])))
            elif (row[0] == "C" and len(row) == 4 and re.fullmatch("[0-9]+", row[2])
                  and row[3] in ("0", "1")):
                captures.append((t, int(row[2]), int(row[3])))
            elif row[0] == "E" and len(row) == 2:
                end = t
            else:
                raise ValueError(f"{path}:{number}: invalid D/C/E record")
    if stop_fs is not None:
        if end is not None or last > stop_fs:
            raise ValueError(f"{path}: expected unfinished trace through {stop_fs} fs")
        end = stop_fs
    elif end is None:
        raise ValueError(f"{path}: missing E record")
    return changes, captures, end


def compare(case, predicted, logs: dict[str, Path] | None = None, stop_fs=None):
    """Count wrong samples separately from differences with recorded gate events."""
    if predicted.keys() != case.captures.keys() or (
            logs is not None and logs.keys() != case.captures.keys()):
        raise ValueError("expected one replay queue and, if supplied, one trace per receiver")
    report = dict(changes=0, captures=0, sample_errors=0, first_sample_error=None,
                  trace_errors=0, first_trace_error=None)
    for pin, captures in case.captures.items():
        end = case.pin_ends.get(pin, case.end_fs)
        changes = []
        previous = -1
        for t, b in predicted[pin]:
            if t < previous or t < 0 or b not in (0, 1, 2, 3):
                raise ValueError(f"{pin}: invalid replay event at {t} fs")
            if t <= end:
                changes.append((t, b))
            previous = t
        report["changes"] += len(changes)
        report["captures"] += len(captures)
        j = 0
        value = 2
        for time, launch, bit in captures:
            while j < len(changes) and changes[j][0] < time:
                value = changes[j][1]
                j += 1
            collision = j < len(changes) and changes[j][0] == time
            if collision or value != bit:
                report["sample_errors"] += 1
                first = report["first_sample_error"]
                if first is None or time < first["time_fs"]:
                    report["first_sample_error"] = dict(
                        pin=pin, time_fs=time, launch_id=launch, expected=bit,
                        actual=value, collision=collision)

        if logs is None:
            continue
        d, c, e = _read_trace(logs[pin], stop_fs)
        for kind, replay, vcs in (("D", changes, d), ("C", captures, c),
                                  ("E", [(end,)], [(e,)])):
            for i, (a, b) in enumerate(zip_longest(replay, vcs)):
                if a != b:
                    report["trace_errors"] += 1
                    time = min(row[0] for row in (a, b) if row is not None)
                    first = report["first_trace_error"]
                    if first is None or time < first["time_fs"]:
                        report["first_trace_error"] = dict(
                            pin=pin, time_fs=time, record=kind, index=i, replay=a, vcs=b)
    return report
