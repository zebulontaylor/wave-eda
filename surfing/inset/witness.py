"""Freeze an adversarial launch sequence, then test that exact sequence in SPICE."""

import argparse
import json
from hashlib import sha256

from ..native import words
from ..native.transitions import transition
from .samples import (
    CASES,
    HERE,
    PHYSICAL,
    circuit,
    connected,
    crossings,
    expected,
    path,
)

# The sibling physical package becomes visible after importing samples.
# isort: split
from surfing.lean_pvt.signals import clocks
from surfing.optimized.rates import read_trial
from surfing.tile.trace import edges, events
from surfing.trim.run import aperture

BUILD = HERE.parents[1] / "build/surfing/inset"


def selection(graph, report):
    """Keep both predecessors, including the transitions that drive gate recovery."""
    burst = []
    chosen = {}
    for side in ("setup", "hold"):
        candidates = []
        for label in ("long", "pairs"):
            (trial,) = (r for r in report[label]["reads"] if r["read_ps"] == report["read_ps"])
            item = trial[side]["worst"]
            candidates.append((item["ps"], label, item))
        _, label, item = min(candidates)
        stream = words(graph) if label == "long" else transition().burst("tile")
        j = item["launch"]
        launch = len(burst) + 2
        # A launch-zero or launch-one event has no second predecessor.
        section = ([0, 0] + stream)[j : j + 3]
        if [f"{word:016x}" for word in section[-len(item["packed_hex"]) :]] != item["packed_hex"]:
            raise ValueError("witness differs from archived stream")
        chosen[side] = {
            "stream": label,
            "index": j,
            "trial_index": launch,
            "gate": item["pin"],
            "q_bit": graph["outputs"].index(item["pin"]),
            "margin_ps": item["ps"],
        }
        burst.extend(section)
    # Distinct rows and columns. Only one data input toggles in the final change.
    burst.extend([0x1009200B30034007, 0x1009200B30034006])
    return burst, chosen


def drive(case, burst):
    """Keep every device, wire and source parameter except burst length and data."""
    d = circuit(case)
    src = d["source"]
    period = src["period_ps"]

    # Regenerate only the sources using the same +70 ps held data ramp.
    def sources(stream):
        roots = [src["rise_ps"] + j * period for j in range(len(stream))]
        base = connected.run.stimuli(range(64), stream, roots, period, d["supply_v"])
        shifted = [r + period // 5 + d["data_offset_ps"] for r in roots]
        data = connected.run.stimuli(range(64), stream, shifted, period, d["supply_v"])
        return "\n".join(base[:2] + data[2:])

    stop = src["stop_ps"] + period * (len(burst) - len(src["words"]))
    step = d["step_ps"]
    deck = d["deck"]
    for old, new in [
        (sources(src["words"]), sources(burst)),
        (f"tran {step}p {src['stop_ps']}p 0 {step}p", f"tran {step}p {stop}p 0 {step}p"),
    ]:
        if deck.count(old) != 1:
            raise ValueError("unexpected source or transient definition")
        deck = deck.replace(old, new)
    return d | {"deck": deck, "source": src | {"words": burst, "stop_ps": stop}}


def calibration():
    from .model import fit, transmitters

    training = json.loads(path("tt480").read_bytes())
    nominal = circuit("tt480")["graph"]
    cells = json.loads((PHYSICAL / "lean_fitted/tt.json").read_bytes())
    model, _ = fit(nominal, training, cells, len(training["words"]))
    return model, transmitters(nominal, training, len(training["words"]))


def forecast(case):
    import torch

    from .model import replay
    from .report import BOUNDARY, read

    torch.set_num_threads(1)
    record = json.loads(path(case).read_bytes())
    selection_case = "tail480" if case in ("tail440", "tail460") else case
    results = HERE / f"{selection_case}_results.json"
    report = json.loads(results.read_bytes())
    graph = circuit(case)["graph"]
    burst, selected = selection(graph, report)
    design = drive(case, burst)
    model, tx = calibration()
    bits, data, checks, _ = replay(graph, record, model, tx, burst)
    for item in selected.values():
        i, j = item["gate"], item["trial_index"]
        item.update(
            changed=bool(bits[i, j] != bits[i, j - 1]),
            predicted_rise_ps=round(float(data[i, j, 0]), 3),
            predicted_width_ps=round(float(checks["width"][i, j]), 3),
            predicted_reset_margin_ps=round(float(checks["reset"][i, j]), 3),
        )
    primary = read(
        data,
        graph["outputs"],
        burst,
        record["period_ps"],
        record["read_ps"],
        json.loads(BOUNDARY.read_bytes())["envelope"]["tt"],
    )
    proposal = {
        "case": case,
        "words_hex": [f"{w:016x}" for w in burst],
        "selected": selected,
        "original_sha256": sha256(results.read_bytes()).hexdigest(),
        "deck_sha256": sha256(design["deck"].encode()).hexdigest(),
        "predicted_read": primary,
    }
    if case != selection_case:
        proposal["selection_case"] = selection_case
        prior = json.loads((HERE / "tail480_witness_plan.json").read_bytes())
        if proposal["words_hex"] != prior["words_hex"]:
            raise ValueError("comparison needs the original 480 ps words")
    alternates = {
        "tail440": (1480, 1490, 1510, 1520, 1538, 1540),
        "tail460": (1490, 1510, 1520, 1523, 1530, 1538, 1540),
        "tail480": (1538, 1540),
    }
    if case in alternates:
        proposal["alternate_reads"] = [
            read(
                data,
                graph["outputs"],
                burst,
                record["period_ps"],
                point,
                json.loads(BOUNDARY.read_bytes())["envelope"]["tt"],
            )
            for point in alternates[case]
        ]
    return proposal, design


def reads(d, t, v, marks, points):
    period = d["source"]["period_ps"]
    trials = []
    for point in sorted(points):
        trial = read_trial(d, t, v, marks, *divmod(point, period))
        if trial["passed"]:
            trial["guard_ps"] = [
                round(min(q["time_ps"] - q["stable_ps"][0] for q in trial["q"]), 3),
                round(min(q["stable_ps"][1] - q["time_ps"] for q in trial["q"]), 3),
            ]
        trials.append(trial)
    return trials


def supplemental_reads(d, folder):
    """Test the centers of the two independently predicted guarded intervals."""
    t, v = connected.read_raw(folder / "trace.raw", d["source"]["stop_ps"])
    pins = ["clk", *d["pins"]["q"], *(p for pair in d["pins"]["outputs"] for p in pair)]
    marks = {p: edges(t, v[p], d["supply_v"] / 2) for p in pins}
    return reads(d, t, v, marks, (1499, 1523))


def receiver_inputs(graph, samples):
    """Check the 50% crossings against the isolated receiver's width and gap limits."""
    limits = json.loads((PHYSICAL / "io/results.json").read_bytes())["envelope"]["tt"]
    period = samples["period_ps"] * 1000
    widths, gaps = [], []
    for pin in graph["outputs"]:
        pulses = samples["data_fs"][pin]
        for j, (start, stop) in enumerate(pulses):
            if start < 0:
                continue
            widths.append((stop - start, pin, j))
            if j and pulses[j - 1][1] >= 0:
                gaps.append((period + start - pulses[j - 1][1], pin, j))

    def summary(points, floor):
        if not points:
            return None
        value, pin, launch = min(points)
        return {
            "count": len(points),
            "below_limit": sum(t < floor * 1000 for t, _, _ in points),
            "limit_ps": floor,
            "min_ps": value / 1000,
            "gate": pin,
            "launch": launch,
        }

    return {"width": summary(widths, limits["min_width_ps"]), "gap": summary(gaps, limits["min_gap_ps"])}


def measured_path(graph, samples, event):
    """Trace the last enabling input at each observed 50% crossing, back to the TX."""
    import torch

    from .model import FLOAT, branch

    nodes = {n["id"]: n for n in graph["nodes"]}
    launch = event["trial_index"]
    bits = expected(graph, samples["words"][launch])
    pulses = [row[launch] for row in samples["data_fs"]]
    pin = event["gate"]
    stages = []
    while True:
        rise, fall = pulses[pin]
        if rise < 0:
            return None
        start, stop = samples["fast_fs"][pin][launch]
        stage = {
            "pin": pin,
            "bit": bits[pin],
            "rise_ps": rise / 1000,
            "width_ps": (fall - rise) / 1000,
            "assist_ps": [start / 1000, stop / 1000],
        }
        stages.append(stage)
        if pin not in nodes:
            stage.update(op="tx", input_bit=graph["input_bits"][pin])
            break
        op, args = nodes[pin]["op"], nodes[pin]["args"]
        if any(pulses[i][0] < 0 for i in args):
            return None
        times = torch.tensor([pulses[i] for i in args], dtype=FLOAT)
        _, enable, end = branch(op, torch.tensor([bits[i] for i in args]), *times.unbind(-1))
        enable, end = int(enable), int(end)
        stage.update(
            op=op,
            enable_ps=enable / 1000,
            common_ps=(end - enable) / 1000,
            overlap_ps=(min(stop, end) - max(start, enable)) / 1000,
        )
        pin = next(
            i
            for i in args
            if pulses[i][0] == enable and (op not in ("sand", "smaj") or bits[i] == bits[pin])
        )
    return stages[::-1]


def observe(case, proposal, d, directory):
    kind, period, _, _, delay = CASES[case]
    record = json.loads(path(case).read_bytes())
    connected.simulate(d, "inset_gds", directory, True)
    row = connected.measure_design(d, kind, "inset_gds", directory, 3, delay - 3 * period)
    if (
        row["includes_sha256"] != record["includes_sha256"]
        or row["deck_sha256"] != proposal["deck_sha256"]
    ):
        raise ValueError("stale witness deck")
    t, v = connected.read_raw(directory / "trace.raw", d["source"]["stop_ps"])
    at = row["edges"]["clk"]["rise_ps"]
    for key in ("q", "outputs"):
        if d["pins"][key] != row["pins"][key]:
            raise ValueError("receiver order changed")
    points = {2 * period, 3 * period, delay}
    points.update(r["read_ps"] for r in proposal.get("alternate_reads", []))
    trials = reads(d, t, v, row["edges"], points)
    selected = {}
    for side, item in proposal["selected"].items():
        pin = item["q_bit"]
        i, j = item["gate"], item["trial_index"]
        pulses = events(d["pins"]["outputs"][pin], row["edges"])
        fast = edges(t, v[f"f{i}"], d["supply_v"] / 2)["rise_ps"][j]
        matches = [e for e in pulses if -period / 4 < e[0] - fast < 3 * period / 4]
        selected[side] = {
            "gate": i,
            "trial_index": j,
            "observed": [[round(a - at[j], 3), b, val] for a, b, val in matches],
        }
    keys = (
        "accepted",
        "source",
        "samples_sha256",
        "deck_sha256",
        "includes_sha256",
        "ngspice",
        "graph_sha256",
        "guard_ps",
        "data_gaps",
        "failure",
        "input_margins",
        "levels",
        "overlap",
    )
    if case in ("tail440", "tail460"):
        peaks = [
            (peak, pin, j)
            for level in d["pins"]["leaves"]
            for pin in level
            for j, peak in enumerate(edges(t, v[pin], d["supply_v"] / 2)["peak_v"])
        ]
        peak, pin, j = min(peaks)
        row["leaf_peaks"] = {
            "pin": pin,
            "launch": j,
            "min_v": peak,
            "margin_mv": round((peak - 0.9 * d["supply_v"]) * 1000, 3),
            "f989_v": [x for x, name, _ in peaks if name == "f989"],
        }
        keys += ("leaf_peaks",)
    return {k: row[k] for k in keys if k in row} | {
        "tx_low": row["tx_low"],
        "q_thresholds": row["q_thresholds"],
        "outputs": {p: row["edges"][p] for group in row["pins"]["outputs"] for p in group},
        "root_ps": at,
        "selected": selected,
        "reads": trials,
        "aperture": aperture(d, t, v),
        "clocks": clocks(d, t, v, allow_runts=not row["accepted"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--save", action="store_true")
    mode.add_argument(
        "--score", action="store_true", help="compare the forecast with archived pulse times"
    )
    args = parser.parse_args()
    case = args.case
    stem = f"{case}_witness"
    folder = BUILD / stem
    frozen = HERE / f"{stem}_plan.json"
    output = HERE / f"{stem}.json"
    proposal, d = forecast(case)
    if args.freeze:
        with frozen.open("x") as f:
            json.dump(proposal, f, indent=2, allow_nan=False)
            f.write("\n")
        print(frozen)
        return 0
    if json.loads(frozen.read_bytes()) != proposal:
        raise ValueError("frozen proposal changed")
    if args.score:
        from .report import validate

        samples = json.loads((HERE / f"{stem}_samples.json").read_bytes())
        if samples["deck_sha256"] != proposal["deck_sha256"] or samples["words"] != d["source"]["words"]:
            raise ValueError("different witness inputs")
        # Keep the original nominal timing leaves, including the repeated last pulse.
        stimulus = json.loads(path(case).read_bytes())
        score = validate(d["graph"], samples, *calibration(), stimulus=stimulus)
        score["measured_receiver_inputs"] = {
            "nominal": receiver_inputs(d["graph"], stimulus),
            "witness": receiver_inputs(d["graph"], samples),
        }
        score["measured_paths"] = {
            label: measured_path(d["graph"], samples, chosen)
            for label, chosen in proposal["selected"].items()
        }
        print(json.dumps(score, indent=2, allow_nan=False))
        return 0
    if args.simulate:
        folder.mkdir(parents=True, exist_ok=False)
        connected.simulate(d, "inset_gds", folder, False)
    result = observe(case, proposal, d, folder)
    measured = folder / "results.json"
    if args.simulate:
        measured.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    elif json.loads(measured.read_bytes()) != result:
        raise ValueError("raw measurements changed")
    if not args.simulate:
        if case == "tail440":
            result["reads"].extend(supplemental_reads(d, folder))
            result["reads"].sort(key=lambda r: (r["cycles"], r["shift_ps"]))
        samples = crossings(case, d, folder, rejected=not result["accepted"])
        sample_archive = HERE / f"{stem}_samples.json"
        if args.save:
            output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
            sample_archive.write_text(json.dumps(samples, separators=(",", ":")) + "\n")
        elif (
            json.loads(output.read_bytes()) != result
            or json.loads(sample_archive.read_bytes()) != samples
        ):
            raise ValueError("archived result changed")
    print(case, result["accepted"], result["aperture"])
    return int(args.simulate and not result["accepted"])


if __name__ == "__main__":
    raise SystemExit(main())
