"""Sweep the shared ideal capture-clock offset over integer ps on real D queues."""

import argparse
import ctypes as ct
from itertools import accumulate
from pathlib import Path

from .. import engine
from .workload import CAPACITY, FIRST, Tile, load_json, save

I = ct.c_int64
U = engine.U32
P = ct.POINTER(engine.U64)
LABELS = ("bench", "holdout")
LIB = engine.BUILD.parent / "pareto" / "phase.so"


def intervals(scores, low):
    bounds = []
    for age, error in enumerate(scores, low):
        if error < 0:
            raise ArithmeticError("Negative error count")
        if error:
            continue
        if bounds and bounds[-1][-1] == age - 1:
            bounds[-1][-1] = age
        else:
            bounds.append([age, age])
    return bounds


def scan(tile, packed, lane, low, high, period, words):
    add = ct.CDLL(str(LIB)).score_pin
    add.restype = None
    add.argtypes = [P, U, P, U, U, I, I, I] + [ct.POINTER(I)] * 3
    length = high - low + 1
    if length <= 0 or not 1 <= len(words) < 2**32:
        raise ValueError("Invalid search range")
    answers = (engine.U64 * len(words))(*words)
    samples, apertures = [(I * (length+1))() for _ in range(2)]
    for bit, pin in enumerate(tile.pins):
        start = FIRST + tile.circuit.receivers[pin] + low*1000
        row = packed.pins.index(pin) * packed.batch.streams + lane
        offset = row * packed.batch.capacity * ct.sizeof(engine.U64)
        limits = (I * 4)(*(x for edge in tile.limits[pin] for x in edge))
        add(ct.cast(ct.byref(packed.events, offset), P), packed.counts[row], answers, len(words),
            bit, start, period*1000, length-1, limits, samples, apertures)
    return [list(accumulate(row))[:-1] for row in (samples, apertures)]


def run(tile, period, low, high):
    if tile.drive_margin(period) <= 0:
        raise ValueError("The original drive schedule crosses a launch edge")
    source = engine.WordStreams([tile.words[label] for label in LABELS], tile.ports, FIRST, period*1000)
    packed = engine.Packed(tile.circuit, source, CAPACITY)
    # Consume the retained CUDA queues in place instead of building Python tuples.
    replay = ct.CDLL(str(engine.BUILD / "cuda.so")).replay_cuda
    replay.argtypes = [ct.POINTER(engine.Batch), ct.POINTER(engine.Stats)]
    stats = engine.Stats()
    code = replay(ct.byref(packed.batch), ct.byref(stats))
    if stats.overflow or max(packed.counts) > CAPACITY:
        raise OverflowError(f"{stats.overflow} CUDA overflows at {period} ps")
    if code:
        raise RuntimeError(f"CUDA replay failed with code {code}")
    result = dict(overflow=stats.overflow)
    totals = [0] * (high-low+1)
    arithmetic = totals.copy()
    for i, label in enumerate(LABELS):
        s, a = scan(tile, packed, i, low, high, period, tile.answers[label])
        arithmetic = [x+y for x, y in zip(arithmetic, s)]
        combined = [x+y for x, y in zip(s, a)]
        totals = [x+y for x, y in zip(totals, combined)]
        result[label] = dict(sample_ps=intervals(s, low), aperture_ps=intervals(combined, low))
        if low <= period * tile.k <= high:
            idx = period * tile.k - low
            result[label]["unshifted_errors"] = [s[idx], a[idx]]
    result["best_sample_errors"] = min(arithmetic)
    result["best_total_errors"] = min(totals)
    result["sample_ps"] = intervals(arithmetic, low)
    result["aperture_ps"] = intervals(totals, low)
    return result


def category(row, bracket_zero):
    status = tuple(bool(row[key]) for key in ("sample_ps", "aperture_ps"))
    if not bracket_zero:
        return status
    for label in LABELS:
        samples, apertures = row[label]["unshifted_errors"]
        status += (samples == 0, samples == apertures == 0)
    return status


def sweep(tile, periods, output, low, high, resume=False, bracket_zero=False):
    if tile.phase:
        raise ValueError("Start from an unmodified route before projecting extra phase")
    if low < 0 or high < low:
        raise ValueError("Expected inclusive, nonnegative capture latencies")
    rows = {}
    meta = dict(tile.metadata(), capacity=CAPACITY, backend="cuda",
                ideal_capture_latency_ps=[low, high], periods_ps=rows)
    if resume and output.exists():
        prior = load_json(output)
        cached = prior.pop("periods_ps")
        if dict(prior, periods_ps={}) != meta:
            raise ValueError("Saved search uses different inputs")
        rows.update((int(k), v) for k, v in cached.items())
    if bracket_zero and any(not low <= t*tile.k <= high for t in [*rows, *periods]):
        raise ValueError("--bracket-zero requires latency limits covering every nominal capture")
    todo = sorted(set(periods) - rows.keys(), reverse=True)
    while True:
        for period in todo:
            try:
                row = rows[period] = run(tile, period, low, high)
            except OverflowError as error:
                meta["overflow_error"] = dict(period_ps=period, message=str(error))
                save(output, meta)
                raise
            print(tile.name, period, row["sample_ps"], row["aperture_ps"],
                  row["best_sample_errors"], row["best_total_errors"], flush=True)
            save(output, meta)
        order = sorted(rows)
        todo = [(x+y)//2 for x, y in zip(order, order[1:])
                if y > x+1 and category(rows[x], bracket_zero) != category(rows[y], bracket_zero)]
        if not todo:
            break
    meta["periods_ps"] = dict(sorted(rows.items()))
    save(output, meta)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("trial", type=Path)
    cli.add_argument("--periods", type=int, nargs="+", required=True)
    cli.add_argument("--corner", default="tt", choices=("tt", "ff", "ss"))
    cli.add_argument("--latency", type=int, nargs=2, required=True, metavar=("MIN_PS", "MAX_PS"))
    cli.add_argument("--bracket-zero", action="store_true")
    cli.add_argument("--resume", action="store_true")
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--drive-launch", action="store_true")
    args = cli.parse_args()
    tile = Tile(args.trial, args.corner)
    if args.drive_launch:
        tile.drive_launch = True
    sweep(tile, args.periods, args.output, *args.latency, args.resume, args.bracket_zero)
