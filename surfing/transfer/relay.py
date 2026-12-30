"""Check a late relay with double fanout using its fan-in cone and first load cells."""

import itertools
import json
from argparse import ArgumentParser
from collections import Counter

import numpy as np

from ..inset.samples import connected, edges, expected, path, payload_sha256
from ..inset.witness import drive
from .clock import BUILD, HERE
from .predict import load

# Loading inset.samples exposes the sibling physical package.
# isort: split
from surfing.tile.trace import events

CASES = ("tail480", "tail460", "tail440")
ARCHIVE = HERE / "relay.json"


def cut(d):
    graph = d["graph"]
    by_id = {n["id"]: n for n in graph["nodes"]}
    fanout = Counter(i for n in graph["nodes"] for i in n["args"])
    # The first operand of the last XOR3 and majority stacks drives both.
    gate = min(
        n["id"]
        for n in graph["nodes"]
        if n["op"] == "sbuf"
        and n["level"] == graph["depth"] - 1
        and fanout[n["id"]] == 2
    )
    active = {gate}
    for n in reversed(graph["nodes"]):
        if n["id"] in active:
            active.update(n["args"])
    launches = {i for group in d["groups"] if active.intersection(group) for i in group}
    active.update(launches)
    loads = {i for i, n in by_id.items() if active.intersection(n["args"])} - active
    lines = []
    for line in d["deck"].splitlines():
        if line.startswith((".save", "Cq", "Xrx")):
            continue
        if line.startswith("Xtx"):
            if int(line.split()[3][1:]) not in launches:
                lines.append(f"Cproxy{line.split()[2]} {line.split()[2]} 0 10f")
                continue
        elif line.startswith("Xg"):
            i = int(line.split()[0][2:])
            if i in loads:
                pins = line.split()
                for k, pin in enumerate(pins[1:-5], 1):
                    if int(pin[1:]) not in active:
                        pins[k] = "0"
                line = " ".join(pins)
            elif i not in active:
                lines.append(f"Cproxyf{i} f{i} 0 7f")
                continue
        elif line.startswith(("Cwiret", "Cwiren")):
            if int(line.split()[1][1:]) not in active | loads:
                continue
        elif line == ".control":
            lines.append(f".save v(t{gate}) v(n{gate})")
        lines.append(line)
    return (
        d | {"deck": "\n".join(lines) + "\n"},
        gate,
        len(active - launches),
        len(loads),
    )


def measure(case, simulate):
    words = [int(w, 16) for w in load(path(case + "_witness_plan"))["words_hex"]]
    d, i, count, loads = cut(drive(case, words))
    folder = BUILD / (case + "_relay")
    if simulate:
        folder.mkdir(parents=True, exist_ok=False)
    connected.simulate(d, "inset_gds", folder, not simulate)
    raw = folder / "trace.raw"
    t, v = connected.read_raw(raw, d["source"]["stop_ps"])
    pins = [f"t{i}", f"n{i}"]
    pulses = events(pins, {p: edges(t, v[p], 0.5 * d["supply_v"]) for p in pins})
    if [bit for _, _, bit in pulses] != [
        expected(d["graph"], word)[i] for word in words
    ]:
        raise ValueError("incomplete relay sequence")
    t = np.array(t)
    both = np.maximum(*(v[p] for p in pins))
    troughs = [
        float(both[(t > a + w) & (t < b)].min())
        for (a, w, _), (b, *_) in itertools.pairwise(pulses)
    ]
    return {
        "gate": i,
        "active_gates": count,
        "load_gates": loads,
        "samples_sha256": payload_sha256(raw),
        "troughs_v": [round(x, 5) for x in troughs],
        "reset": max(troughs) < 0.1 * d["supply_v"],
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    result = {}
    for case in CASES:
        result[case] = measure(case, args.simulate)
        print(case, result[case], flush=True)
    if args.save:
        ARCHIVE.write_text(json.dumps(result, indent=2) + "\n")
    elif load(ARCHIVE) != result:
        raise SystemExit("relay cut changed")
