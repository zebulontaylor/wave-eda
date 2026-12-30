"""Compare pulse arrivals with the same input and timing edges as connected SPICE."""

import argparse
from bisect import bisect_right
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import fmean

from .model import arithmetic, enable, PHYSICAL, Pulse, replay
from . import operating


def graph_with_links(count):
    """Recreate the extra four-wide buffer levels of the long add2 test."""
    if count < 0:
        raise ValueError("negative number of links")
    graph = arithmetic().build("add2")
    nodes = graph["nodes"]
    levels = [n for n in nodes if n["level"] == 1]
    pins = [n["id"] for n in levels]
    for level in range(2, count+2):
        for j, pin in enumerate(pins):
            node = len(graph["inputs"]) + len(levels)
            levels.append(dict(id=node, op="sbuf", args=[pin], level=level))
            pins[j] = node
    shift = len(pins) * count
    for gate in nodes:
        if gate["level"] > 1:
            levels.append(dict(id=gate["id"]+shift, op=gate["op"],
                               args=[p+shift for p in gate["args"]], level=gate["level"]+count))
    return dict(graph, nodes=levels, outputs=[p+shift for p in graph["outputs"]],
                depth=graph["depth"] + count)


def unpack(record):
    """Read both true and false rails, rejecting unmatched or extra edges."""
    pins, edges = record["pins"], record["edges"]
    n = len(record["source"]["words"])

    def bank(groups):
        rows = [dict(word=0, rise_ps=[], width_ps=[]) for _ in range(n)]
        for bit, names in enumerate(groups):
            arrivals = []
            for rail, name in enumerate(names):
                values = edges[name]
                pairs = zip(values["rise_ps"], values["fall_ps"], strict=True)
                arrivals.extend((a, b, int(rail == 0)) for a, b in pairs)
            last = -float("inf")
            for row, (a, b, value) in zip(rows, sorted(arrivals), strict=True):
                if not last < a < b or not isfinite(b):
                    raise ValueError("incomplete or overlapping pulses")
                row["rise_ps"].append(a)
                row["width_ps"].append(round(b - a, 4))
                row["word"] |= value << bit
                last = b
        return rows

    inputs, outputs = bank(pins["inputs"]), bank(pins["outputs"])
    if "timing" in record:
        if inputs != record["inputs"] or outputs != record["outputs"]:
            raise ValueError("transcribed input or output differs from its raw edges")
        return record
    args = record["deck_args"]
    taps = bank([[pin] for pin in pins["taps"]])
    for row in taps:
        del row["word"]
    return dict(name=record["name"], inputs=inputs, outputs=outputs,
                timing=dict(corner=args["corner"], period_ps=args["period"], pulses=taps))


def residual(predicted, measured, key, origin=0):
    errors = []
    for i, (x, y) in enumerate(zip(predicted, measured, strict=True)):
        for j, (a, b) in enumerate(zip(x[key], y[key], strict=True)):
            if not isfinite(b) or key == "width_ps" and b <= 0:
                raise ValueError(f"bad measured value at launch {i}, bit {j}")
            errors.append((a-b-origin, i, j))
    delta, launch, bit = max(errors, key=lambda r: abs(r[0]))
    return dict(worst_signed_ps=round(delta, 4), worst_launch=launch, worst_bit=bit,
                mean_absolute_ps=round(fmean(abs(e) for e, _, _ in errors), 4))


def stages(graph, timing, events, first):
    """Bound the enable phase and data arrival at each level over the full burst."""
    rows = [[] for _ in range(graph["depth"])]
    for i, (pulse, frame) in enumerate(zip(timing["pulses"], events, strict=True)):
        root = first + i * timing["period_ps"]
        for gate in graph["nodes"]:
            stage = gate["level"] - 1
            args = [Pulse(**frame[n]) for n in gate["args"]]
            _, trigger, _, _ = enable(gate["op"], args)
            rows[stage].append((trigger - pulse["rise_ps"][stage], frame[gate["id"]]["rise_ps"] - root))
    return [dict(enable_minus_fast_ps=[round(min(x), 3), round(max(x), 3)],
                 data_delay_ps=[round(min(y), 3), round(max(y), 3)])
            for x, y in (zip(*row) for row in rows)]


def failed_reads(record, graph, expected):
    """Show what reached a failed receiver at half supply. Preserve all missing slots."""
    source, pins, edges = record["source"], record["pins"], record["edges"]
    times = [source["rise_ps"] + (2+i) * source["period_ps"] for i in range(len(expected))]
    if times[-1] > source["stop_ps"]:
        raise ValueError("record ends before the last read")
    issues, stored_words = [], [0] * len(expected)
    for bit, (pair, pin, node) in enumerate(zip(pins["outputs"], pins["q"], graph["outputs"],
                                                strict=True)):
        # The latch is cleared at the start. Half-supply crossings cannot
        # establish the 10/90 percent guard used for a passing SPICE record.
        q = edges[pin]
        rails = sorted((t, value) for value, name in zip((1, 0), pair, strict=True)
                       for t in edges[name]["rise_ps"])
        previous = -float("inf")
        for i, (word, t) in enumerate(zip(expected, times, strict=True)):
            want = word >> bit & 1
            observed = [(a, value) for a, value in rails if previous < a <= t]
            stored = bisect_right(q["rise_ps"], t) - bisect_right(q["fall_ps"], t)
            if stored not in (0, 1):
                raise ValueError(f"invalid stored waveform on {pin}")
            stored_words[i] |= stored << bit
            if [v for _, v in observed] != [want] or stored != want:
                issues.append(dict(launch=i, sample_ps=t, node=node, bit=bit, expected=want,
                                   rises=observed, q_at_half_supply=stored))
            previous = t
    if (record["failure"].get("expected_words", expected) != expected
            or record["failure"].get("stored_words", stored_words) != stored_words):
        raise ValueError("failure diagnostic disagrees with raw stored edges")
    return issues


def missed_outputs(graph, cells, trace, issues):
    """Compare projected operand overlap and pulse width where reads actually failed."""
    table = {(r["op"], r["pattern"]): r for r in cells["cells"] if r["fanout"] == 1}
    result = []
    for node in sorted({row["node"] for row in issues}):
        gate = graph["nodes"][node-len(graph["inputs"])]
        waves = []
        for frame in trace:
            args = [Pulse(**frame[n]) for n in gate["args"]]
            pattern = "".join(str(a.bit) for a in args)
            row = table[gate["op"], pattern]
            _, _, overlap, _ = enable(gate["op"], args)
            waves.append(dict(pattern=pattern, overlap_ps=round(overlap, 3),
                              required_ps=row["min_overlap_ps"],
                              width_ps=round(frame[node]["width_ps"], 3)))
        result.append(dict(node=node, launches=waves))
    return result


def score(graph, cells, timing, inputs, measured, assist, receiver, origin=0, first=None):
    run = replay(graph, cells, timing, inputs, assist=assist, receiver=receiver, trace=first is not None)
    outputs = run["outputs"]
    if [row["word"] for row in outputs] != [row["word"] for row in measured]:
        raise ValueError("graph and observed arithmetic disagree")
    result = dict(passed=run["passed"], first_failure=run["first_failure"], errors=run["errors"],
                  phase_ps=run["phase_ps"], margins_ps=run["margins_ps"],
                  outside_table=run["outside_table"],
                  id_errors=run["errors"].get("launch_index", 0) if receiver else None,
                  rise=residual(outputs, measured, "rise_ps", origin),
                  width=residual(outputs, measured, "width_ps"))
    if first is not None:
        result["stages"] = stages(graph, timing, run["trace"], first)
    return result


def compare(raw, tables, *, project=False, tapered=False):
    """Compare against recorded transients. Preserve physical rejects without inventing edges."""
    record = json.loads(raw)
    if record.get("sized") or record.get("variation"):
        raise ValueError("comparison requires matching unmodified data cells")
    failed = "failure" in record
    data = record if failed else unpack(record)
    name, timing, words = data["name"], data["timing"], record["source"]["words"]
    graph = (graph_with_links(len(timing["pulses"][0]["rise_ps"])-3) if name == "add2"
             else arithmetic().build(name))
    corner, period = timing["corner"], timing["period_ps"]
    case = dict(name=name, depth=graph["depth"], corner=corner, period_ps=period,
                assist=record.get("assist", True), launches=len(words), measured_pass=not failed,
                bit_checks=0, trace_sha256=sha256(raw).hexdigest(),
                balance_ff=record.get("balance_ff", 0), models={})
    expected = [arithmetic().reference(name, w) for w in words]
    receiver = None
    if failed:
        case["physical_reject"] = record["failure"]
        case["read_issues"] = failed_reads(record, graph, expected)
    else:
        if len(words) != len(timing["pulses"]) or words != [row["word"] for row in data["inputs"]]:
            raise ValueError("source, timing and data launch inventories differ")
        if expected != [row["word"] for row in data["outputs"]]:
            raise ValueError("measured output or launch count differs from arithmetic")
        case["bit_checks"] = len(words) * len(graph["outputs"])
    if record.get("q") is not None:
        first = record["source"]["rise_ps"]
        if any(q["time_ps"] != first + (i + 2) * period or q["word"] != word
               or not q["stable_ps"][0] < q["time_ps"] < q["stable_ps"][1]
               for i, (q, word) in enumerate(zip(record["q"], expected, strict=True))):
            raise ValueError("stored word or physical capture edge mismatch")
        samples = record["q"]
        case["measured_reads"] = dict(
            words=[q["word"] for q in samples],
            setup_ps=min(q["time_ps"] - q["stable_ps"][0] for q in samples),
            hold_ps=min((q["stable_ps"][1] - q["time_ps"] for q in samples[:-1]), default=None),
            min_rail_width_ps=min(min(row["width_ps"]) for row in data["outputs"]))
        boundary = operating.BOUNDARY.read_bytes()
        receiver = dict(json.loads(boundary)["envelope"][corner], capture_ps=first+2*period)
        case["boundary_sha256"] = sha256(boundary).hexdigest()
        case["stages"] = [{k: row[k] for k in ("enable_minus_fast_ps", "data_delay_ps")}
                          for row in record["levels"][1:]]
        if len(case["stages"]) != graph["depth"]:
            raise ValueError("unexpected circuit depth")
    train = None
    if project and name in ("tile", "dot4"):
        first = record["source"]["rise_ps"]
        tapered = record.get("tapered", tapered)
        profiles = {0.95: "tapered", 1.15: "repair"} if tapered else {0.8: "short", 0.95: "faster"}
        profile = profiles[record["spine_wn_um"]]
        source, chain = operating.measured(profile, corner)
        case.update(profile=profile, measured_period_ps=chain["period_ps"],
                    spacing_changed=period != chain["period_ps"],
                    chain_sha256=sha256(source).hexdigest())
        if "rejected" in chain:
            case["projection_rejected"] = chain["rejected"]
        else:
            boundary = operating.BOUNDARY.read_bytes()
            case["boundary_sha256"] = sha256(boundary).hexdigest()
            io = json.loads(boundary)["envelope"][corner]
            train, tx, rx = operating.schedule(graph, chain, io, words, period_ps=period)
    for label, payload in tables.items():
        cells = json.loads(payload)
        if failed:
            report = dict(passed=None)
            if train:
                run = replay(graph, cells, train, tx, assist=case["assist"], receiver=rx, trace=True)
                report["projected"] = {key: run[key] for key in
                                       ("passed", "first_failure", "margins_ps", "outside_table",
                                        "errors", "limiting")}
                report["projected"]["affected_outputs"] = missed_outputs(
                    graph, cells, run["trace"], case["read_issues"])
        else:
            report = score(graph, cells, timing, data["inputs"], data["outputs"],
                           case["assist"], receiver, first=first if receiver else None)
            if train:
                report["projected"] = score(graph, cells, train, tx, data["outputs"], case["assist"],
                                             rx, train["root_ps"][0] - first)
        report["table_sha256"] = sha256(payload).hexdigest()
        case["models"][label] = report
    return case


def compare_paths(paths, tables, *, project=False):
    reports = []
    for path in map(Path.resolve, paths):
        raw = path.read_bytes()
        record = json.loads(raw)
        corner = record.get("timing", record.get("deck_args"))["corner"]
        files = {label: (PHYSICAL / label / f"{corner}.json").read_bytes() for label in tables}
        name = str(path.relative_to(PHYSICAL)) if path.is_relative_to(PHYSICAL) else path.name
        tapered = path.parent.name in ("tapered", "repair", "grouped")
        reports.append(dict(file=name, **compare(raw, files, project=project, tapered=tapered)))
    return reports


def archived():
    return [PHYSICAL / "arithmetic/traces" / f"{c}_{k}.json"
            for c in ("tt", "ff", "ss") for k in ("add2", "links")]


def connected():
    """Include available transistor traces that use the same arithmetic gates."""
    folder = PHYSICAL / "tile"
    paths = []
    for revision in ("", "v1b", "tapered", "repair", "witness", "grouped"):
        for name in ("dot4", "tile"):
            paths.extend(sorted((folder / revision).glob(f"{name}*.json")))
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path, nargs="*")
    parser.add_argument("--connected", action="store_true", help="append the dot and tile circuits")
    parser.add_argument("--tables", choices=("cells", "fitted"), action="append")
    parser.add_argument("--project", action="store_true", help="also predict from the root clock")
    args = parser.parse_args()
    try:
        paths = args.traces or archived()
        if args.connected:
            paths.extend(connected())
        report = compare_paths(paths, args.tables or ["cells"], project=args.project)
        print(json.dumps(report, indent=2, allow_nan=False))
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
