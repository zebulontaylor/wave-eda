"""Export the measured timing and data crossings from a connected inset tile."""

import json
import sys
from argparse import ArgumentParser
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

from ..model import PHYSICAL

HERE = Path(__file__).resolve().parent
sys.path.append(str(PHYSICAL.parent))
from surfing.lean import connected
from surfing.tile.measure import Reject, check_pair, expected
from surfing.tile.trace import edges, events, payload_sha256
from surfing.trim.chain import apply_trim

CASES = {
    "tt480": ("cut2", 480, 1.15, "lean/cut2_inset_gds_tt_480_d70", 1440),
    "tt520": ("cut2", 520, 1.15, "lean/cut2_inset_gds_tt_520_d70", 1500),
    "trim520": ("cut2", 520, 0.95, "lean_pvt/tt_w095", 1510),
    "tt440": ("cut2", 440, 1.15, "lean/cut2_inset_gds_tt_440_d70", 1320),
    "tail480": ("tail3", 480, 0.95, "lean/tail3_w095_inset_gds_tt_480_d70", 1500),
    "tail460": ("tail3", 460, 0.95, "lean/tail3_w095_inset_gds_tt_460_d70", 1500),
    "tail440": ("tail3", 440, 0.95, "lean/tail3_w095_inset_gds_tt_440_d70", 1500),
    "tail430": ("tail3", 430, 1.15, "lean/tail3_inset_gds_tt_430_d70", 1505),
}


def circuit(case):
    kind, period, wn, _folder, _read_ps = CASES[case]
    d = connected.design.drive(connected.circuit(kind, period), 70)
    return d if wn == 1.15 else apply_trim(d, f"w{wn}")


def export(case):
    return crossings(case, circuit(case), PHYSICAL.parent / "build/surfing" / CASES[case][3])


def crossings(case, design, folder, *, profile="inset_gds", rejected=False):
    """Apply the same pulse association to nominal and independently selected words."""
    kind, period, wn, _folder, read_ps = CASES[case]
    graph, src = design["graph"], design["source"]
    for key, content in connected.files(design, profile).items():
        if (folder / key).read_text() != content:
            raise ValueError(f"wrong deck or include {key}")
    raw = folder / "trace.raw"
    t, v = connected.read_raw(raw, src["stop_ps"])
    supply = design["supply_v"]
    half = {pin: edges(t, samples, supply / 2) for pin, samples in v.items()}
    roots = [src["rise_ps"] + i * period for i in range(len(src["words"]))]
    if roots != half["clk"]["rise_ps"]:
        raise ValueError("unexpected root clock")
    truth = [expected(graph, w) for w in src["words"]]

    def offsets(pairs):
        return [
            [round(1000 * (a - root)), round(1000 * (b - root))]
            for root, (a, b) in zip(roots, pairs, strict=True)
        ]

    def clock(trace):
        return offsets(zip(trace["rise_ps"], trace["fall_ps"], strict=True))

    data, fast, tx_low, rx = [], [], [], []
    missing, runt, failures = [], [], {}
    timing = [
        (peak, pin, j)
        for pin, trace in half.items()
        if pin.startswith("f")
        for j, peak in enumerate(trace["peak_v"])
        if peak < 0.9 * supply
    ]
    for i in range(len(truth[0])):
        pins = (f"t{i}", f"n{i}")
        pulses = events(pins, half)
        leaf = f"f{i if i >= len(graph['inputs']) else 4 * graph['input_bits'][i]}"
        try:
            check_pair(pins, pulses, v, t, supply)
        except Reject as error:
            if not rejected or error.failure["kind"] != "reset":
                raise
            failures.setdefault("reset", []).append(error.failure)
        # A missing pulse must not shift the identities of every later launch.
        # Center each bin one quarter-period after the local timing edge.
        slots = [None] * len(roots)
        counts = [0, 0]
        for a, width, bit in pulses:
            candidates = [
                j
                for j, tap in enumerate(half[leaf]["rise_ps"])
                if -period / 4 < a - tap < 3 * period / 4
            ]
            if len(candidates) != 1:
                raise ValueError(f"ambiguous pulse {i} at {a} ps")
            (j,) = candidates
            if slots[j] is not None or bit != truth[j][i]:
                raise ValueError(f"wrong pulses on {pins} launch {j}")
            slots[j] = [round((a - roots[j]) * 1000), round((a + width - roots[j]) * 1000)]
            peak = half[pins[1 - bit]]["peak_v"][counts[bit]]
            counts[bit] += 1
            if peak < 0.9 * supply:
                runt.append([i, j, peak])
        for j, slot in enumerate(slots):
            if slot is None:
                missing.append([i, j])
                slots[j] = [-1, -1]
        data.append(slots)
        fast.append(clock(half[leaf]))
    for pin in design["pins"]["leaves"][0]:
        tx_low.append(clock(edges(t, v[pin], 0.1 * supply)))

    for pin, i in zip(design["pins"]["q"], graph["outputs"], strict=True):
        if missing:
            break
        marks = [edges(t, v[pin], p * supply) for p in (0.1, 0.9)]
        if rejected:
            # A missing stored transition makes launch association ambiguous.
            target = [0, *(row[i] for row in truth)]
            for bit, key in enumerate(("fall_ps", "rise_ps")):
                count = sum(a != b and b == bit for a, b in pairwise(target))
                actual = [len(m[key]) for m in [marks[0], half[pin], marks[1]]]
                if actual != [count] * 3:
                    failures.setdefault("q_transitions", []).append([pin, key, count, actual])
            if "q_transitions" in failures:
                rx.clear()
                continue
        previous = 0
        seen = {"rise_ps": 0, "fall_ps": 0}
        for j, row in enumerate(truth):
            if row[i] == previous:
                continue
            previous = row[i]
            key = "rise_ps" if previous else "fall_ps"
            a, b = sorted(x[key][seen[key]] for x in marks)
            if not a < half[pin][key][seen[key]] < b:
                raise ValueError(f"unpaired threshold crossings {pin} launch {j}")
            seen[key] += 1
            rx.append([i, j, round((a - roots[j]) * 1000), round((b - roots[j]) * 1000)])
        if any(len(m[key]) != n for key, n in seen.items() for m in [*marks, half[pin]]):
            raise ValueError(f"extra output transitions {pin}")

    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.spice"))}
    return {
        "profile": profile,
        "period_ps": period,
        "variant": kind,
        "wn": wn,
        "read_ps": read_ps,
        "words": src["words"],
        "graph_sha256": connected.fused.graph_hash(graph),
        "samples_sha256": payload_sha256(raw),
        "deck_sha256": sha256(design["deck"].encode()).hexdigest(),
        "includes_sha256": hashes,
        "fast_fs": fast,
        "tx_low_fs": tx_low,
        "pulse_failures": {
            "missing": missing,
            "runt": runt,
            "runt_leaves": len(timing),
            "lowest_leaf": list(min(timing)) if timing else None,
            **failures,
        },
        "data_fs": data,
        "rx_fs": rx,
    }


def path(case):
    return HERE / f"{case}.json"


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    snapshot = export(args.case)
    target = path(args.case)
    if args.save:
        target.write_text(json.dumps(snapshot, separators=(",", ":")) + "\n")
    elif json.loads(target.read_bytes()) != snapshot:
        raise SystemExit("connected trace changed")
    print(target, snapshot["samples_sha256"])
