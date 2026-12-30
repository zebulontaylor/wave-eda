"""Run one dual-rail graph over one or more independent pulse trains on CUDA."""

import ctypes as c
from functools import cache
from pathlib import Path
from time import perf_counter

from ..native import binding as native
from .packing import prepare, prepare_like


LIB = Path(__file__).resolve().parents[2] / "build/surfing/gpu/surfing.so"
DEFAULT_BUDGET = 1536 * 1024**2
I, D, U, Ptr = native.I, native.D, native.U64, c.POINTER


class Job(c.Structure):
    _fields_ = [("run", native.Run), ("rx", Ptr(D)), ("rows", I), ("points", I),
                ("stats", Ptr(native.Stats)), ("actual", Ptr(U)), ("valid", Ptr(U)),
                ("trace", Ptr(native.Pulse))]


class Metrics(c.Structure):
    _fields_ = [("h2d_ms", D), ("kernel_ms", D), ("kernel_wall_ms", D),
                ("d2h_ms", D), ("merge_ms", D),
                ("allocated", U), ("uploaded", U), ("downloaded", U),
                ("device", c.c_char * 128)]


@cache
def _library():
    lib = c.CDLL(str(LIB))
    lib.replay_cuda_v4.argtypes = [Ptr(Job), I, U, Ptr(Metrics)]
    lib.replay_cuda_v4.restype = I
    return lib


def _pack(cases, trace, capacity, *, share=True):
    if not cases:
        raise ValueError("Expected a nonempty replay batch")
    graph, n = cases[0]["graph"], len(cases[0]["inputs"])
    if capacity is not None and (type(capacity) is not int or capacity < 1):
        raise ValueError("Expected positive integer wire capacity")
    if capacity is not None and n > capacity:
        raise OverflowError(f"Need {n} pulse slots per wire, capacity is {capacity}")
    batch = (Job * len(cases))()
    for i, case in enumerate(cases):
        if graph != case["graph"] or len(case["inputs"]) != n:
            raise ValueError("A batch must use one graph and a common launch count")
        if "_record" in case or "_src" in case:
            raise ValueError("Raw storage overrides are private to the native packer")
        if not share:
            args, params = native.prepare(**case)
        elif i:
            args, params = prepare_like(cases[0], batch[0].run, case)
        else:
            args, params = prepare(case)
        rows = case["cells"]["cells"]
        batch[i] = Job(args, params, len(rows), sum(len(row["phase_ps"]) for row in rows),
                       c.pointer(native.Stats()), (U*n)(), (U*n)(),
                       (native.Pulse * (n*args.outputs))() if trace else None)
    return batch


def _solve(batch, budget_bytes):
    if type(budget_bytes) is not int or not 0 < budget_bytes <= 2**64-1:
        raise ValueError("Expected a positive device memory budget in bytes")
    metrics = Metrics()
    status = _library().replay_cuda_v4(batch, len(batch), budget_bytes, c.byref(metrics))
    if status == -3:
        raise ValueError("Nonpositive or nonfinite adjusted pulse")
    if status == -4:
        raise OverflowError(f"CUDA batch exceeds grid or memory capacity "
                            f"({metrics.allocated} bytes requested, {budget_bytes} allowed)")
    if status:
        raise RuntimeError(f"CUDA pulse solver failed ({status})")
    result = dict((k, getattr(metrics, k)) for k, _ in Metrics._fields_)
    result["device"] = metrics.device.decode()
    return result


def _report(case, job, pack_ms, solve_ms, trace):
    return native.report(case["graph"], case["cells"], case["timing"], case["inputs"],
                         case.get("receiver"), job.run, job.stats.contents,
                         c.cast(job.actual, Ptr(U*job.run.n)).contents,
                         c.cast(job.valid, Ptr(U*job.run.n)).contents,
                         job.trace if trace else None, pack_ms, solve_ms)


def replay_batch(cases, *, trace=False, capacity=None, budget_bytes=DEFAULT_BUDGET):
    """Return results in input order and timings for the complete CUDA batch.

    Each case contains the keyword arguments to replay. Cases share graph and
    launch count. Per-case pack and solve times are amortized over the batch.
    """
    start = perf_counter()
    batch = _pack(cases, trace, capacity)
    packed = perf_counter()
    metrics = _solve(batch, budget_bytes)
    solved = perf_counter()
    metrics.update(pack_ms=1000*(packed-start), solve_ms=1000*(solved-packed))
    rows = [_report(case, job, metrics["pack_ms"]/len(batch), metrics["solve_ms"]/len(batch),
                    trace) for case, job in zip(cases, batch)]
    end = perf_counter()
    metrics.update(unpack_ms=1000*(end-solved), wall_ms=1000*(end-start))
    return rows, metrics


def replay(graph, cells, timing, inputs, *, assist=True, scale=None, skew=None, receiver=None,
           trace=False, frozen=None, capacity=None, budget_bytes=DEFAULT_BUDGET):
    """Use the native pulse and receiver contracts for a single CUDA run."""
    case = dict(graph=graph, cells=cells, timing=timing, inputs=inputs, assist=assist,
                scale=scale, skew=skew, receiver=receiver, frozen=frozen)
    rows, metrics = replay_batch([case], trace=trace, capacity=capacity, budget_bytes=budget_bytes)
    return dict(rows[0], gpu=metrics)
