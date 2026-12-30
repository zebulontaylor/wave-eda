"""Try carry-boundary transitions at one or more synthetic capture settings."""

import argparse
from itertools import combinations, islice
from pathlib import Path
from random import Random

from .. import cases, engine, stress
from ..pareto.workload import FIRST, Tile, continuous, encode, save


SEED = 0x237241
PAIR = Path(__file__).with_name("k3d.hex")


def carries():
    """Rotate operands with a dot product within four counts of a 128 boundary."""
    rng = Random(SEED)
    bins = [[] for _ in range(8)]
    for _ in range(160000):
        a, b = rng.getrandbits(16), rng.getrandbits(16)
        residue = cases._dot4(a, b) % 128
        if residue < 4 or residue >= 124:
            bins[residue % 8].append((a, b))
    group = 0
    while True:
        a, b = rng.choice(bins[group % 8])
        u, v = rng.getrandbits(16), rng.getrandbits(16)
        yield a | u << 16 | b << 32 | v << 48
        yield u | a << 16 | v << 32 | b << 48
        yield b | u << 16 | v << 32 | a << 48
        yield u | b << 16 | a << 32 | v << 48
        group += 1


def neighbors(words, lane, flips):
    """Flip up to 'flips' bits on any adjacent launch feeding a single lane."""
    row, col = divmod(lane, 2)
    bits = [(i, start+b) for i in range(len(words))
            for start in (row*16, 32+col*16) for b in range(16)]
    for n in range(1, flips+1):
        for changes in combinations(bits, n):
            trial = list(words)
            for i, b in changes:
                trial[i] ^= 1 << b
            yield trial


def vectors(tile, mode, count):
    prefix = tile.words["bench"][:16]
    if mode == "carries":
        seq = carries()
        return [list(islice(seq, 120)) for _ in range(count)]
    if mode == "k3b":
        burst = tile.words["bench"][6216:6219]
        return [tile.words["bench"][6214:6216] + row + tile.words["bench"][6219:6221]
                for row in neighbors(burst, 0, 2)]
    pair = [int(v, 16) for v in PAIR.read_text().split()]
    if mode == "pair":
        return [pair]
    if mode == "witness":
        return [prefix + pair + [0]*4]
    if mode == "neighbors":
        # The first pair uses row 1 and column 1. Also exercise the same
        # transition on the three other physical copies of the dot product.
        rows = []
        for lane in range(4):
            shifted = [((w >> 16) & 65535) << (16*(lane//2))
                       | (w >> 48) << (32+16*(lane%2)) for w in pair]
            rows.append(shifted)
            rows.extend(neighbors(shifted, lane, 2))
        return rows
    raise ValueError(mode)


def verify(packed, gpu):
    reference = packed.run("cpu")
    if (gpu.traces != reference.traces or any(gpu.stats[key] != reference.stats[key]
            for key in ("transitions", "cancellations", "overflow"))):
        raise ValueError("CPU and CUDA traces or event counts disagree")


def run(tile, rows, points, verify_all=False):
    if tile.phase:
        raise ValueError("Use unshifted SDF and set the ideal capture offset at sampling")
    length = len(rows[0])
    capacity = 4*length + 16
    batch = stress.batch_limit(tile.circuit, capacity, 1060)
    results = []
    answers = [[cases._result(tile.info["top"], 32, w) for w in row] for row in rows]
    for period in sorted({p for p, _, _ in points}):
        if tile.drive_margin(period) <= 0:
            raise ValueError("Drive misses a launch")
        scores = {(k, phase): dict(period_ps=period, k=k, phase_ps=phase, sample_errors=0,
                    aperture_errors=0, setup_min_fs=None, hold_min_fs=None)
                  for p, k, phase in points if p == period}
        for start in range(0, len(rows), batch):
            streams = engine.WordStreams(rows[start:start+batch], tile.ports, FIRST, period*1000)
            packed = engine.Packed(tile.circuit, streams, capacity)
            gpu = packed.run("cuda")
            verify_batch = verify_all
            for j, traces in enumerate(gpu.traces, start):
                tile.words["candidate"], tile.answers["candidate"] = rows[j], answers[j]
                for (k, phase), total in scores.items():
                    result = tile.score(period, traces, "candidate", k=k, phase_ps=phase)
                    for key in ("setup_min_fs", "hold_min_fs"):
                        value = result[key]
                        if value is not None and (total[key] is None or value < total[key]):
                            total[key] = value
                    for kind in ("sample", "aperture"):
                        first = f"first_{kind}_error"
                        total[kind+"_errors"] += result[kind+"_errors"]
                        if first in result and first not in total:
                            event = result[first]
                            i = event["launch"]
                            total[first] = dict(event, stream=j, start=max(i-1, 0),
                                                adjacent=[f"{w:016x}" for w in rows[j][max(i-1, 0):i+2]])
                            verify_batch = True
            if verify_batch:
                verify(packed, gpu)
        for item in scores.values():
            print(tile.name, item, flush=True)
            results.append(item)
    return dict(trial=tile.name, corner=tile.tag, route_sha256=tile.hashes,
                streams=len(rows), launches_per_stream=length, capacity=capacity, overflow=0,
                cpu_checked="all" if verify_all else "first failing batches", window=tile.window,
                words_sha256=encode(w for row in rows for w in row), results=results)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("trial")
    cli.add_argument("mode", choices=("pair", "witness", "neighbors", "k3b", "carries"))
    cli.add_argument("--point", type=int, nargs=3, metavar=("T_PS", "K", "OFFSET_PS"),
                     action="append", required=True)
    cli.add_argument("--streams", type=int, default=100)
    cli.add_argument("--drive-launch", action="store_true")
    cli.add_argument("--verify-all", action="store_true")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if args.streams < 1:
        cli.error("--streams must be positive")
    tile = Tile(continuous.GATE / args.trial)
    if args.drive_launch:
        tile.drive_launch = True
    rows = vectors(tile, args.mode, args.streams)
    data = run(tile, rows, args.point, args.verify_all or args.mode in ("pair", "witness"))
    if tile.drive_launch:
        data["drive_launch"] = True
    save(args.output, dict(mode=args.mode, **data))
