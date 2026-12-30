"""Replay the bridge bench's ungated clock and three-slot read protocol."""

from bisect import bisect_left
from dataclasses import dataclass
import re


@dataclass
class Schedule:
    rises: list[int]
    stop_fs: int
    reads: list[tuple[int, int, int, int]]
    reload_fs: int
    in_flight: list[dict]

    def compare(self, case, outputs):
        """Sample the result bus immediately before receiver zero's local edge."""
        expected = list(case.captures.values())
        stats = dict(raw_rises=len(self.rises), read_words=0, restart_reads=0,
                     read_errors=0, first_read_error=None, reload_fs=self.reload_fs,
                     relaunch_before_lock=self.in_flight)
        for t, epoch, i, observed in self.reads:
            # The bench holds the final word while draining the bridge.
            index = min(i, len(expected[0]) - 1 if epoch == 1 else 3)
            expected_word = sum(samples[index][2] << bit for bit, samples in enumerate(expected))
            actual = 0
            for bit, events in enumerate(outputs):
                j = bisect_left(events, (t,))
                if not j or events[j-1][1] > 1:
                    actual = None
                    break
                actual |= events[j-1][1] << bit
            stats["read_words"] += 1
            stats["restart_reads"] += epoch == 2
            if not actual == observed == expected_word:
                stats["read_errors"] += 1
                if not stats["first_read_error"]:
                    stats["first_read_error"] = dict(time_fs=t, epoch=epoch, read=i,
                                                     replay=actual, vcs=observed, expected=expected_word)
        return stats


def decode(circuit, case, lines, period_ps, clocks):
    """Check valid against accepted raw edges and move held words to their first physical launches."""
    if not any(line.startswith(("RAW ", "READ ")) for line in lines):
        return None
    banks = [[], [], []]
    active = [[], []]
    observed, expected, unlocks, reloads = [], [], [], []
    offset = circuit.receivers[next(iter(case.captures))]
    epoch, last = 0, 0
    pending = [False] * 3
    counts = [0, 0]
    for line in lines:
        row = line.split()
        if not row:
            continue
        if row[0] == "REQUEST":
            epoch += 1
            if epoch > 2 or any(pending) or not banks[epoch-1] or len(banks[epoch-1]) % 2:
                raise ValueError("Expected reset clocks and a completed drain before each request")
        elif row[0] in ("UNLOCK", "RELOAD"):
            if len(row) != 2 or epoch != 1:
                raise ValueError(f"Unexpected {row[0]} record")
            (unlocks if row[0] == "UNLOCK" else reloads).append(int(row[1]))
        elif row[0] == "READ":
            if len(row) != 5 or not re.fullmatch("[0-9a-fA-F]+", row[4]):
                raise ValueError("Malformed READ record")
            observed.append((*map(int, row[1:4]), int(row[4], 16)))
        elif row[0] == "RAW":
            edges = banks[epoch]
            if (len(row) != 7 or row[2] != str(1-len(edges) % 2)
                    or row[3] != str(int(not epoch))):
                raise ValueError("Malformed RAW edge or reset level")
            t = int(row[1])
            if t <= last or (edges and epoch and t - last != 500 * period_ps):
                raise ValueError("Unexpected RAW edge spacing")
            edges.append(t)
            last = t
            if not epoch or row[2] == "0":
                continue
            if any(v not in ("0", "1") for v in row[4:]):
                raise ValueError("Unknown bridge state on RAW rise")
            launch, drained, valid = map(int, row[4:])
            k = epoch - 1
            if valid != pending.pop(0):
                raise ValueError("RAW read_valid disagrees with three-cycle launch history")
            pending.append(bool(launch))
            if launch or not drained:
                active[k].append(t)
            if valid:
                expected.append((t + offset, epoch, counts[k]))
                counts[k] += 1
    if epoch != 2 or len(banks[2]) % 2 or tuple(active) != clocks:
        raise ValueError("RAW and active clock edges disagree")
    if len(unlocks) != 1 or not banks[1][-1] <= unlocks[0] < banks[2][0]:
        raise ValueError("Expected a single UNLOCK in the clock gap")
    # Earlier bridge traces reload word zero immediately at UNLOCK.
    reload_fs, = reloads or unlocks
    if not unlocks[0] <= reload_fs < banks[2][0]:
        raise ValueError("RELOAD outside the idle interval")
    # The testbench closes its logs 1 ps after the last falling edge. A
    # subsequent local edge can still be in the clock tree at that point.
    stop = last + 1000
    expected = [record for record in expected if record[0] < stop]
    if (expected != [r[:3] for r in observed]
            or sum(r[1] == 1 for r in observed) < len(next(iter(case.captures.values())))
            or sum(r[1] == 2 for r in observed) < 4):
        raise ValueError("READ times, epoch or word indices disagree with the raw clock")
    rises = [t for edges in banks for t in edges[::2]]
    in_flight = []
    for pin, events in case.inputs.items():
        source = circuit.sources[pin]
        if 1000 + (source.input_fall_fs, source.input_rise_fs)[events[0][1]] >= banks[0][0] + source.clock_fs:
            raise ValueError("Initial held word misses the first raw launch")
        events[0] = (rises[0] + source.clock_fs, events[0][1])
        # With an immediate reload the last rising edge of the previous
        # burst can still be in flight to some launch flops.
        restart = clocks[1][0] + source.clock_fs
        index = bisect_left(events, (restart,))
        if index < len(events) and events[index][0] == restart:
            value = events[index][1]
            arrival = reload_fs + (source.input_fall_fs, source.input_rise_fs)[value]
            if arrival >= restart:
                raise ValueError(f"{pin}: late restart word")
            root = rises[bisect_left(rises, arrival - source.clock_fs)]
            launch = root + source.clock_fs
            if launch == arrival or launch > restart:
                raise ValueError(f"{pin}: ambiguous or late restart word")
            events[index] = (launch, value)
            if root < banks[2][0]:
                in_flight.append(dict(pin=pin, arrival_fs=arrival, launch_fs=launch))
    return Schedule(rises, stop, observed, reload_fs, in_flight)
