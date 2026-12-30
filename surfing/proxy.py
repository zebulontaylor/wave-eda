"""Audit delivered timing pulses before combining extracted assists with ideal data wires."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from . import operating
from .directed import patterns_module, summarize
from .model import PHYSICAL, arithmetic, replay


def audit(graph, data):
    """Keep launch order. One absent or malformed assist invalidates the timing source."""
    period, roots = data["period_ps"], data["roots_ps"]
    pins = len(graph["inputs"]) + len(graph["nodes"])
    if (len(roots) < 2 or not 0 < period < float("inf") or
            any(not isfinite(x) or abs(x - roots[0] - i * period) > .001 for i, x in enumerate(roots))):
        raise ValueError("expected consecutive root pulses")
    observed = data["edges"]
    if set(observed) != {f"f{j}" for j in range(pins)}:
        raise ValueError("timing pin inventory and graph IDs disagree")

    def reasons(pin, row):
        rise, fall, peaks = row["rise_ps"], row["fall_ps"], row["peak_v"]
        if not all(map(isfinite, (*rise, *fall, *peaks))):
            raise ValueError(f"nonfinite edge at {pin}")
        bad = []
        if len(rise) < len(roots):
            bad.append("missing")
        if len(rise) > len(roots):
            bad.append("extra")
        if len(rise) != len(fall) or len(rise) != len(peaks):
            bad.append("incomplete")
        if any(v < .9 * data["supply_v"] for v in peaks):
            bad.append("runt")
        if any(b <= a for a, b in zip(rise, fall)) or any(b >= a for b, a in zip(fall, rise[1:])):
            bad.append("unreset")
        if any(a <= root for a, root in zip(rise, roots)):
            bad.append("noncausal")
        return bad

    taps = data.get("taps", {})
    status = dict(expected_pins=pins, taps=len(taps), launches=len(roots))
    for label, group in (("pins", observed), ("taps", taps)):
        failures = {k: why for k, v in group.items() if (why := reasons(k, v))}
        if not set(data.get(f"bad_{label}", ())).issubset(failures):
            raise ValueError("source flags a timing failure missed by the edge audit")
        status[f"bad_{label}"] = failures
        status[f"{label}_reason_counts"] = dict(Counter(s for row in failures.values() for s in row))
        status[f"{label}_rises"] = sum(len(v["rise_ps"]) for v in group.values())
    if status["bad_pins"] or status["bad_taps"]:
        return status, None
    events = [dict(rise_ps=[], width_ps=[]) for _ in roots]
    for j in range(pins):
        row = observed[f"f{j}"]
        for event, a, b in zip(events, row["rise_ps"], row["fall_ps"], strict=True):
            event["rise_ps"].append(a)
            event["width_ps"].append(b - a)
    # The full physical depth can exceed a period. Use source order at each
    # pin without rounding arrival times to the nearest root clock.
    n = len(graph["inputs"])
    for label, selected in (("tx", slice(n)), ("fast", slice(n, None))):
        widths = [w for e in events for w in e["width_ps"][selected]]
        status[f"{label}_width_ps"] = [min(widths), max(widths)]
    return status, dict(corner=data["corner"], period_ps=period, per_node=True, pulses=events)


def launch(graph, timing, io, words):
    """Repeat only the final row's insertion delay for a longer test stream."""
    taps = timing["pulses"]
    n = len(graph["inputs"])
    inputs = []
    for i, word in enumerate(words):
        j = min(i, len(taps)-1)
        offset = io["tx_delay_ps"] + (i-j) * timing["period_ps"]
        inputs.append(dict(word=word, width_ps=io["tx_width_ps"],
                           rise_ps=[x + offset for x in taps[j]["rise_ps"][:n]]))
    return inputs


def project(path, *, directed=False):
    raw = path.read_bytes()
    data = json.loads(raw)
    graph = arithmetic().build("tile")
    if set(data["taps"]) != {f"b{bank}_{k}" for bank in range(4) for k in range(graph["depth"] + 1)}:
        raise ValueError("expected four complete timing spines")
    if data["graph"] != graph["name"] or data["corner"] != "tt" or data["supply_v"] != 1.8:
        raise ValueError("not a TT tile proxy")
    status, timing = audit(graph, data)
    result = dict(file=path.name, source_sha256=sha256(raw).hexdigest(), timing=status,
                  replay=None, fitted=None)
    if timing is None:
        return result
    corner = data["corner"]
    tx, count = len(graph["inputs"]), len(timing["pulses"])
    boundary = operating.BOUNDARY.read_bytes()
    io = json.loads(boundary)["envelope"][corner]
    inputs = launch(graph, timing, io, [((1 << tx) - 1) * (i % 2) for i in range(count)])
    if directed:
        stream = patterns_module().directed("tile")
        result["extended"] = dict(words=stream)
        burst = launch(graph, timing, io, stream)
    for label, key in (("cells", "replay"), ("fitted", "fitted")):
        tables = (PHYSICAL / label / f"{corner}.json").read_bytes()
        cases = {}
        for cycles in (2, 3):
            first = data["roots_ps"][0] + cycles * timing["period_ps"]
            receiver = dict(io, capture_ps=first)
            run = replay(graph, json.loads(tables), timing, inputs, receiver=receiver)
            del run["outputs"]
            cases[str(cycles)] = run
            if directed and cycles == 2:
                trial = replay(graph, json.loads(tables), timing, burst, receiver=receiver, trace=True)
                result["extended"][label] = summarize(trial, graph)
        result[key] = cases
        result[f"{label}_sha256"] = sha256(tables).hexdigest()
    result.update(boundary_sha256=sha256(boundary).hexdigest(),
                  words=[x["word"] for x in inputs], bit_checks=count * len(graph["outputs"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", nargs="+", type=Path)
    parser.add_argument("--directed", action="store_true", help="also extrapolate the all-pattern stream")
    args = parser.parse_args()
    print(json.dumps([project(path, directed=args.directed) for path in args.traces],
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
