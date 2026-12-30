"""Pack ordered signal queues for the CPU and CUDA replay libraries."""

import ctypes as ct
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

if __package__:
    from .routed import Circuit, Gate
else:
    from routed import Circuit, Gate

BUILD = Path(__file__).resolve().parents[1] / "build/continuous"
U32 = ct.c_uint32
U64 = ct.c_uint64


class Node(ct.Structure):
    _fields_ = [("lut", U64), ("width", U32), ("delay", U32), ("src", U32 * 6)]


class Batch(ct.Structure):
    _fields_ = ([(name, U32) for name in "sources nodes layers streams capacity pins delays".split()]
                + [(name, ct.c_void_p) for name in
                   "gates arcs levels select input_counts inputs output_counts outputs".split()])


class Stats(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("kernel_ms", "h2d_ms", "d2h_ms")] + [
        ("transitions", U64), ("cancellations", U64), ("overflow", U32)]


@dataclass
class Result:
    traces: list[dict[str, list[tuple[int, int]]]]
    stats: dict


@dataclass
class WordStreams:
    """Dense binary stimulus ordered by stream, then launch ID."""

    words: list[list[int]]
    ports: list[str]
    first_clock_fs: int
    period_fs: int

    def pack(self, circuit, batch, counts, values):
        length = len(self.words[0])
        if not 0 < length < 2**32 or any(len(row) != length for row in self.words):
            raise ValueError("Unequal or invalid stream lengths")
        if not 1 <= len(self.ports) <= 64 or len(set(self.ports)) != len(self.ports):
            raise ValueError("Expected 1–64 distinct word bits")
        bits = [self.ports.index(src.port) for src in circuit.sources.values()]
        clocks = [self.first_clock_fs + src.clock_fs for src in circuit.sources.values()]
        end = max(clocks) + (length - 1) * self.period_fs
        if (min(clocks) < 0 or not 0 < self.period_fs < 2**62
                or end >= 2**62 - (batch.layers + 1)*2**32):
            raise ValueError("Invalid word clock or stimulus duration")
        limit = 1 << len(self.ports)
        if any(not 0 <= word < limit for row in self.words for word in row):
            raise ValueError("Word outside launch bus")
        data = (U64 * (length * batch.streams))(*(w for row in self.words for w in row))
        pack = ct.CDLL(str(BUILD / "cpu.so")).pack_words
        pack.argtypes = [ct.POINTER(Batch), ct.POINTER(U64), U32, ct.POINTER(U32),
                         ct.POINTER(U64), U64, ct.POINTER(U32), ct.POINTER(U64)]
        if pack(ct.byref(batch), data, length, (U32 * len(bits))(*bits),
                (U64 * len(clocks))(*clocks), self.period_fs, counts, values):
            raise OverflowError(f"Word stream overflow at capacity {batch.capacity}")


def _layout(circuit: Circuit, *, names=None):
    # The inputs are D values sampled at the launch clock, before CLK->Q.
    # Include CLK->Q as an ordinary inertial delay on each source.
    ids = {key: i for i, key in enumerate(circuit.sources)}
    depth = {}
    nodes = []
    for key, src in circuit.sources.items():
        depth[key] = 1
        nodes.append(Gate(key, (key,), 2, ((src.rise_fs, src.fall_fs),) * 2))
    for gate in circuit.nodes:
        if gate.name in depth or not 1 <= len(gate.inputs) <= 6:
            raise ValueError(f"{gate.name}: duplicate driver or invalid fan-in")
        depth[gate.name] = 1 + max(depth[pin] for pin in gate.inputs)
        nodes.append(gate)
    nodes.sort(key=lambda gate: depth[gate.name])
    if names is not None:
        names.extend(gate.name for gate in nodes)
    gates = (Node * len(nodes))()
    levels, arcs = [0], []
    for i, gate in enumerate(nodes):
        if depth[gate.name] > len(levels):
            levels.append(i)
        width = len(gate.inputs)
        if not 0 <= gate.lut < (1 << (1 << width)) or len(gate.delays) != width << width:
            raise ValueError(f"{gate.name}: invalid LUT or delay table")
        gates[i] = Node(gate.lut, width, len(arcs) // 2, (U32 * 6)(*(ids[x] for x in gate.inputs)))
        for rise, fall in gate.delays:
            if not (0 <= rise < 2**32 and 0 <= fall < 2**32):
                raise ValueError(f"{gate.name}: delay outside uint32 fs")
            arcs.extend((rise, fall))
        ids[gate.name] = len(circuit.sources) + i
    levels.append(len(nodes))
    return gates, arcs, levels, [ids[key] for key in circuit.receivers]


class Packed:
    """Own the buffers for repeated CPU and CUDA runs of the same input."""

    def __init__(self, circuit: Circuit, inputs: list[dict] | WordStreams, capacity: int):
        start = perf_counter()
        streams = len(inputs.words if isinstance(inputs, WordStreams) else inputs)
        if not streams or not circuit.sources or not circuit.receivers or not 0 < capacity < 2**32:
            raise ValueError("Need sources, streams, receivers and a positive capacity")
        gates, arcs, levels, select = _layout(circuit)
        if (len(circuit.sources) + len(gates)) * streams >= 2**32:
            raise ValueError("Too many signal queues")
        n_in, n_out = len(circuit.sources) * streams, len(select) * streams
        self.counts = (U32 * n_out)()
        self.events = (U64 * (n_out * capacity))()
        sizes = (U32 * n_in)()
        values = (U64 * (n_in * capacity))()
        self.pins = tuple(circuit.receivers)
        self.buffers = (gates, (U32 * len(arcs))(*arcs), (U32 * len(levels))(*levels),
                        (U32 * len(select))(*select), sizes, values, self.counts, self.events)
        self.batch = Batch(len(circuit.sources), len(gates), len(levels) - 1, streams, capacity,
                           len(select), len(arcs) // 2, *map(ct.addressof, self.buffers))
        if isinstance(inputs, WordStreams):
            inputs.pack(circuit, self.batch, sizes, values)
        else:
            self._sparse(circuit, inputs, sizes, values)
        self.pack_ms = (perf_counter() - start) * 1000

    def _sparse(self, circuit, inputs, sizes, values):
        streams, capacity = self.batch.streams, self.batch.capacity
        for lane, stream in enumerate(inputs):
            if stream.keys() != circuit.sources.keys():
                raise ValueError("Input keys must match the launch bank")
            for i, name in enumerate(circuit.sources):
                queue = stream[name]
                if len(queue) > capacity:
                    raise OverflowError(f"{name}: input queue overflow at capacity {capacity}")
                row = i * streams + lane
                sizes[row] = len(queue)
                previous = -1
                for pos, (t, bit) in enumerate(queue):
                    # Leave enough headroom for one uint32 delay per level.
                    if (not previous < t < 2**62 - (self.batch.layers + 1) * 2**32
                            or bit not in (0, 1, 2, 3)):
                        raise ValueError(f"{name}: invalid or unordered input at {t} fs")
                    values[row * capacity + pos] = (t << 2) | bit
                    previous = t

    def run(self, engine="cpu", build=None, threads=1):
        if engine not in ("cpu", "cuda"):
            raise ValueError(f"Unknown engine {engine}")
        if not 1 <= threads <= self.batch.streams or (engine == "cuda" and threads != 1):
            raise ValueError("Invalid CPU thread count")
        lib = ct.CDLL(str((build or BUILD) / f"{engine}.so"))
        run = lib.replay_cpu_threads if engine == "cpu" else lib.replay_cuda
        extra = [threads] if engine == "cpu" else []
        run.argtypes = [ct.POINTER(Batch), ct.POINTER(Stats)] + [U32] * len(extra)
        stats = Stats()
        start = perf_counter()
        code = run(ct.byref(self.batch), ct.byref(stats), *extra)
        finish = perf_counter()
        b = self.batch
        if stats.overflow:
            raise OverflowError(f"{engine}: {stats.overflow} queue overflow(s) at capacity {b.capacity}")
        if code:
            raise RuntimeError(f"{engine}: replay failed with code {code}")
        traces = [{} for _ in range(b.streams)]
        for row, count in enumerate(self.counts):
            pin, lane = divmod(row, b.streams)
            data = self.events[row*b.capacity:row*b.capacity+count]
            traces[lane][self.pins[pin]] = [(x >> 2, x & 3) for x in data]
        result = {name: getattr(stats, name) for name, _ in stats._fields_}
        result.update(truncated=0, pack_ms=self.pack_ms, wall_ms=(finish - start) * 1000,
                      unpack_ms=(perf_counter() - finish) * 1000)
        return Result(traces, result)
