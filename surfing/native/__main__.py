"""Check a burst through a dual-rail arithmetic graph using measured pulse timing."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

from ..operating import BOUNDARY, CHAIN, schedule
from . import SEED, digest, replay, words


def save(path, value, *, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=None if compact else 2, allow_nan=False,
                      separators=(",", ":") if compact else None)
    path.write_text(text + "\n")


class Experiment:
    """Pair a graph and transfer curves with the loaded fast tree and TX/RX sweep."""

    def __init__(self, graph, cells, timing=CHAIN, io=BOUNDARY, *, cycles=None, phase=0,
                 profile="short", tx=None):
        self.graph, self.cells = graph, cells
        corner = cells["corner"]
        chain_blob, io_blob = timing.read_bytes(), io.read_bytes()
        table = json.loads(chain_blob)
        for key in profile.split("/"):
            table = table[key]
        self.chain = table[corner]
        self.io = json.loads(io_blob)["envelope"][corner]
        if cycles is None:
            cycles = 2 if graph["name"] in ("dot4", "tile") else 1
        self.cycles = cycles
        self.phase = phase
        self.source = dict(graph_sha256=digest(graph), cells_sha256=digest(cells),
                           timing_file_sha256=sha256(chain_blob).hexdigest(),
                           io_file_sha256=sha256(io_blob).hexdigest())
        if "input_bits" in graph:
            if not tx:
                raise ValueError("pass a measured --tx table for multi-output transmitters")
            copies = set(Counter(graph["input_bits"]).values())
            if len(copies) != 1 or not copies <= {2, 4}:
                raise ValueError("expected uniform dual or quad transmitters")
            tx_blob = tx.read_bytes()
            pairs = copies.pop()
            matches = [r for r in json.loads(tx_blob)["cases"]
                       if r["corner"] == corner and r["pairs"] == pairs and r["shared"]
                       and not r.get("extracted") and r["wire_um"] == 0]
            if len(matches) != 1:
                raise ValueError("expected exactly one matching transmitter profile")
            match = matches[0]
            self.io.update(tx_delay_ps=fmean(match["launch_to_data_ps"]),
                           tx_width_ps=fmean(match["data"]["width_ps"]))
            self.source.update(tx_file_sha256=sha256(tx_blob).hexdigest(),
                               tx_period_ps=match["period_ps"], tx_pairs=pairs,
                               tx_delay_ps=self.io["tx_delay_ps"], tx_width_ps=self.io["tx_width_ps"])
        elif tx is not None:
            raise ValueError("--tx requires a graph with input_bits")
        if profile != "short":
            self.source.update(profile=profile)

    def stimuli(self, count, *, start=0, seed=SEED):
        packed = words(self.graph, count+start, seed)[start:]
        return schedule(self.graph, self.chain, self.io, packed,
                        capture_cycles=self.cycles, phase_ps=self.phase)

    def run(self, count, *, start=0, seed=SEED, trace=False, assist=True):
        timing, inputs, rx = self.stimuli(count, start=start, seed=seed)
        result = replay(self.graph, self.cells, timing, inputs, receiver=rx, trace=trace,
                        assist=assist)
        result.update(self.source, first_tap=1, seed=seed, start=start,
                      timing_sha256=digest(timing), capture_cycles=self.cycles,
                      capture_shift_ps=self.phase, receiver=rx)
        return result

    def short(self, *, seed=SEED, assist=True):
        """Retain a nonperiodic segment so whole-cycle slips are observable."""
        result = self.run(16, seed=seed, start=256, trace=True, assist=assist)
        result["outputs"] = result.pop("rails")
        result["phase_range_ps"] = result.pop("phase_ps")
        result["phase_ps"] = self.phase
        for key in ("pack_ms", "solve_ms"):
            del result[key]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", required=True, type=Path)
    parser.add_argument("--cells", required=True, type=Path)
    parser.add_argument("--timing", type=Path, default=CHAIN)
    parser.add_argument("--profile", default="short", help="timing table key, e.g. tapered or fanout/1.15")
    parser.add_argument("--tx", type=Path, help="multi-output TX measurements")
    parser.add_argument("--io", type=Path, default=BOUNDARY)
    parser.add_argument("--cycles", type=int)
    parser.add_argument("--phase-ps", type=float, default=0)
    parser.add_argument("--count", type=int, default=10240)
    parser.add_argument("--seed", type=lambda x: int(x, 0), default=SEED)
    parser.add_argument("--off", action="store_true", help="disable fast assistance")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--trace", type=Path, help="separate 16-word replay starting at index 256")
    args = parser.parse_args()
    try:
        if args.count < 1 or args.trace and args.output.resolve() == args.trace.resolve():
            parser.error("pass a positive launch count and distinct output and trace paths")
        case = Experiment(json.loads(args.graph.read_bytes()), json.loads(args.cells.read_bytes()),
                          args.timing, args.io, cycles=args.cycles, phase=args.phase_ps,
                          profile=args.profile, tx=args.tx)
        summary = case.run(args.count, seed=args.seed, assist=not args.off)
        save(args.output, summary)
        passed = summary["passed"]
        if args.trace:
            trace = case.short(seed=args.seed, assist=not args.off)
            save(args.trace, trace, compact=True)
            passed &= trace["passed"]
        print(f"{summary['name']} {summary['corner']} {summary['period_ps']} ps"
              f" {summary['good']}/{args.count} words, {summary['bit_checks']} bit checks"
              f" {'PASS' if passed else 'FAIL'}")
        return 0 if passed else 1
    except (OSError, KeyError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
