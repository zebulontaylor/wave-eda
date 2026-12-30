"""Sweep a coarse tile preset using only two-cycle word comparisons on the CPU."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

if __package__:
    from . import cases, engine, stress, variation
else:
    import cases
    import engine
    import stress
    import variation


STEP_PS = 100
RADIUS = 20
TRAIN_WORDS = 256
SEED = 623017
FIELDS = [("upper", 0), ("upper", -5), ("split", -5), ("split", 5), ("upper", 5)]


def coarse_preset(table):
    """Hold the rising/falling readings at 00/11 across every spatial field."""
    if not table["feasible"] or table["step_ps"] != STEP_PS:
        raise ValueError("Expected a calibrated table on the 100 ps grid")
    entry, = (row for row in table["entries"] if row["lo"] == row["hi"] == 0)
    if entry["clk_code"] != 3:
        raise ValueError("The longest preset must use code 3")
    return entry["period_ps"]


def choose(preset, errors, guard):
    """Keep the nearest code inside one bracketed run of matching words."""
    if guard < 0 or len(errors) != 2 * RADIUS + 1 or any(n < 0 for n in errors):
        raise ValueError("Expected a complete sweep and a nonnegative guard")
    good = [i for i, count in enumerate(errors) if not count]
    if len(good) <= 2 * guard or not errors[0] or not errors[-1]:
        return None
    if good[-1] - good[0] + 1 != len(good):
        return None
    index = min(max(RADIUS, good[0] + guard), good[-1] - guard)
    return preset + (index - RADIUS) * STEP_PS


def train(circuit, ports, pins, words, answers, periods):
    errors = []
    for period in periods:
        case = cases._build(circuit, ports, pins, words, answers, period, 2, 900 * period)
        trace, = engine.Packed(circuit, [case.inputs], 8 * len(words) + 16).run().traces
        errors.append(cases.compare(case, trace)["sample_errors"])
    return errors


def holdout():
    """Exercise all four cones in isolation, then run independent stress streams."""
    isolated = []
    for row in (0, 16):
        for column in (32, 48):
            mask = (0xffff << row) | (0xffff << column)
            for offset in (row, column):
                isolated.extend(mask ^ (1 << (offset + bit)) for bit in range(16))
    return [isolated] + [stress.stream(SEED, i, len(isolated), 64) for i in range(16)]


def evaluate(circuit, ports, pins, streams, limits, ps):
    period = ps * 1000
    length = len(streams[0][0])
    report = dict(period_ps=ps, sample_errors=0, aperture_errors=0,
                  setup_min_fs=None, hold_min_fs=None)
    for start in range(0, len(streams), 4):
        batch = streams[start:start + 4]
        stimulus = engine.WordStreams([w for w, _ in batch], ports, cases.FIRST_CLOCK_FS, period)
        traces = engine.Packed(circuit, stimulus, length * 8 + 16).run().traces
        for i, ((words, answers), trace) in enumerate(zip(batch, traces, strict=True), start):
            for bit, pin in enumerate(pins):
                first = cases.FIRST_CLOCK_FS + 2 * period + circuit.receivers[pin]
                stress.check(report, i, words, trace[pin], pin, bit, first, period, limits[pin], answers)
    if "first_sample_error" in report:
        # The seed, stream and launch reconstruct the full counterexample.
        del report["first_sample_error"]["events"], report["first_sample_error"]["words"]
    return report


def run(trial, table_path):
    table = json.loads(table_path.read_text())
    preset = coarse_preset(table)
    manifest = json.loads((trial / "manifest.json").read_text())
    if table["sha256"]["ss.sdf"] != manifest["annotation"]["ss"]["sdf_sha256"]:
        raise ValueError("Calibration and gate trial use different SDFs")
    route = Path(__file__).resolve().parents[2] / "wave-physical" / manifest["route"]
    paths = trial / "ss/paths.tsv"
    top = manifest["top"]
    periods = [preset + STEP_PS * i for i in range(-RADIUS, RADIUS + 1)]
    if top not in cases.TILES or preset % STEP_PS or min(periods) <= 0 or max(periods) > 25600:
        raise ValueError("Expected a tile with an SS sweep on the 100 ps grid within 100–25600 ps")
    seed = int(manifest["seed"], 16)
    words = cases._words(top, 64, TRAIN_WORDS, seed)
    answers = [cases._result(top, 32, w) for w in words]
    streams = [(row, [cases._result(top, 32, w) for w in row]) for row in holdout()]
    if set(words).intersection(w for row, _ in streams for w in row):
        raise ValueError("Holdout input also occurs in training")
    result = dict(trial=trial.name, preset_ps=preset, step_ps=STEP_PS, first_ps=periods[0],
                  table_sha256=sha256(table_path.read_bytes()).hexdigest(),
                  paths_sha256=sha256(paths.read_bytes()).hexdigest(),
                  training_words=len(words), training_seed=manifest["seed"],
                  sweep_cycles=len(periods) * (len(words) + 2), sweep_ps=sum(periods) * (len(words) + 2),
                  holdout_seed=SEED, holdout_launches=sum(len(row) for row, _ in streams),
                  jitter_ps=table["jitter_ps"], drift_ppm=table["drift_ppm"], scenarios=[])
    for mode, percent in FIELDS:
        circuit, metadata = variation.load(trial, "ss", mode, percent, route)
        ports, pins = cases.interface(circuit, manifest)
        errors = train(circuit, ports, pins, words, answers, periods)
        choices = {str(g): choose(preset, errors, g) for g in (0, 1, 4)}

        # Freeze all choices before exposing the independent transitions or pin margins.
        ratios = variation.factors((route / "routed.def").read_text(), mode, percent)
        timing = json.loads((trial / "timing.json").read_text())
        limits = variation.scaled_margins(timing, "ss", pins, paths, ratios)
        checks = {}
        for ps in sorted({preset, *choices.values()} - {None}):
            points = stress.operating_points({"ss": ps}, result["jitter_ps"], result["drift_ppm"])
            checks[str(ps)] = [evaluate(circuit, ports, pins, streams, limits, p)
                               for _, p in points.values()]
        result["scenarios"].append(dict(**metadata, training_bit_errors=errors,
                                        selected_ps_by_guard=choices, holdout=checks))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("table", type=Path, help="matching external clock table")
    args = parser.parse_args()
    print(json.dumps(run(args.trial, args.table), indent=2))
