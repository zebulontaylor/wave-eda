"""Compare the delayed launch bank with guarded registered and pulsed tiles."""

import argparse
import json
from pathlib import Path
import sys

from replay import cases, skew

from . import accelerated, cadence, controls, fields, sense2, study, windows


HERE = Path(__file__).resolve().parent
R3 = dict(tt=3000, ff=1900, ss=12400)
TX4 = dict(tt=800, ff=550, ss=2450)
CUT = "compact_cut15"


def confirmation():
    return fields.holdout(fields.FIXED_SEED)


def pulse(tag, gpu):
    """Reuse signed runs only when the graph, transfer tables, launch and timing match."""
    source = "ss2450.json" if tag == "ss" else "accelerated.json"
    archived = json.loads((HERE / source).read_bytes())
    result = {}
    for name in ("original", "sense2"):
        model, tx_hash = accelerated.network(tag, ss2450=tag == "ss")
        if name == "sense2":
            model.io.update(json.loads(sense2.MEASURED.read_bytes())["envelope"][tag])
        if model.period != TX4[tag]:
            raise ValueError("missing matched pulse schedule")
        print(f"TX4 {tag} {model.period} ps {name}", file=sys.stderr, flush=True)
        row = result[name] = dict(sha256=cadence.hashes(model), period_ps=model.period,
                                  tx_sha256=tx_hash)
        if name == "original" or tag == "ss":
            prior = archived["corners"][tag]
            if tag == "ss":
                prior = prior[name]
            if (row["sha256"] != prior["sha256"] or model.period != prior["period_ps"] or
                    archived["short"] != study.stimulus(fields.SHORT) or
                    archived["long"] != study.stimulus(fields.LONG) or
                    archived["seed"] != fields.SEED or archived["sigma_pct"] != study.SIGMA_PCT):
                raise ValueError(f"inconsistent {source} inputs")
            row.update(reused=source, long=prior["long"], independent=prior["independent"])
        else:
            row.update(long=dict(cadence.batch(model, fields.words(fields.LONG),
                                                list(study.tests(5)), gpu)),
                       independent=accelerated.draws(model, fields.words(fields.SHORT), 0, gpu))
        row["confirmation"] = accelerated.draws(model, confirmation(), 2*fields.DIES, gpu)
    return study.clean(result)


def screen(region, reference, period, ratios):
    """Check both input polarities, scaling signed constraints before adding uncertainty."""
    pins = {}
    for name, row in reference["pins_fs"].items():
        n, d = ratios[name]
        pins[name] = {kind: [-(-x*n//d) for x in row[kind]] for kind in ("SETUP", "HOLD")}
    return skew.launch_check(region, dict(reference, pins_fs=pins), period)


def checked_inputs(ctrl, record, ref, logs):
    """Tie the SDF and half-period launch convention to the closed-loop CAE replay."""
    from replay.continuous import calibrated_clock

    tag = ctrl.tag
    region, = controls.stages(ctrl.gates, ctrl.flops, ctrl.ports, ctrl.manifest)
    _, pins = cases.interface(region, ctrl.manifest)
    if (ctrl.hashes[tag + ".sdf"] != ref["sdf_sha256"] or record["sdf_sha256"] != ref["sdf_sha256"]
            or ctrl.hashes["timing.json"] != record["timing_sha256"] or not record["passed"]
            or not record["checked_vcs"] or pins[0] != ref["capture"] + "/D"
            or region.receivers[pins[0]] != ref["clocks_fs"][ref["capture"]]
            or record["period_ps"] != R3[tag] or record["seed"] != hex(fields.WORD_SEED)
            or ref["uncertainty_ps"] != ctrl.timing["uncertainty_ps"]):
        raise ValueError("mismatched launch, capture, or SDF reference")
    for pin, src in region.sources.items():
        if (src.clock_fs != ref["clocks_fs"][pin[:-2]] or
                [src.input_rise_fs, src.input_fall_fs] != ref["pins_fs"][pin[:-2]]["wire"]):
            raise ValueError(f"{pin}: launch clock or wire differs from measured circuit")
    cal = logs / f"{tag}_calibration.log"
    if (skew.digest(cal) != record["calibration_sha256"] or
            calibrated_clock(cal.read_text().splitlines(), fields.LONG) !=
            (record["first_source_fs"], R3[tag])):
        raise ValueError("unexpected clock source")
    for i, pin in enumerate(pins):
        if skew.digest(logs / f"{tag}_bit{i}_events.log") != record["trace_sha256"][pin]:
            raise ValueError(f"unexpected CAE events at {pin}")
    if skew.digest(logs / f"{tag}_stimulus.log") != record["stimulus_sha256"]:
        raise ValueError("unexpected CAE stimulus")


def routed(tag, logs):
    trial = controls.PHYSICAL / "build/gate/tile_r3"
    ctrl = controls.Control(trial, tag)
    paths = skew.records("tile_r3")
    ref = json.loads(paths["launch"].read_bytes())[tag]
    record = json.loads(paths["replay"].read_bytes())["cases"][tag]
    checked_inputs(ctrl, record, ref, logs)
    delays = sorted(name for name, site in ctrl.sites.items() if site.timing and name.startswith("wp_"))
    if delays != [f"wp_launch_delay_{i}" for i in range(3)]:
        raise ValueError("expected all three launch delays in clock tree")
    period = R3[tag]
    print(f"tile_r3 {tag} {period} ps", file=sys.stderr, flush=True)

    def exercise(stream, mode, pct, die=0, compare=False):
        stages, limits, ratios = ctrl.prepare(mode, pct, die)
        region, = stages
        check = screen(region, ref, period, ratios)
        result = controls.exercise(stages, ctrl.manifest, stream, period, limits,
                                   logs / tag if compare else None, base=record["first_source_fs"])
        result.update(check)
        result["passed"] &= min(check["input_setup_fs"], check["input_hold_fs"]) > 0
        if compare:
            if (not result["passed"] or result["cae"]["changes"] != record["changes"]
                    or result["cae"]["captures"] != record["captures"]
                    or result["setup_min_fs"] != record["setup_min_fs"]
                    or result["hold_min_fs"] != record["hold_min_fs"]):
                raise ValueError("nominal routed replay differs from CAE reference")
        return result

    stream = fields.words(fields.LONG)
    signed = {name: exercise(stream, mode, pct, compare=not pct)
              for name, mode, pct in study.tests(5)}

    def draws(stream, start):
        return [exercise(stream, "independent", study.SIGMA_PCT, start+i) for i in range(fields.DIES)]

    return dict(sha256=ctrl.hashes, reference_sha256={k: skew.digest(paths[k]) for k in ("launch", "replay")},
                period_ps=period, first_source_fs=record["first_source_fs"], launch_delays=delays,
                long=signed, independent=draws(fields.words(fields.SHORT), 0),
                confirmation=draws(confirmation(), 2*fields.DIES))


def registered(tag):
    ctrl = controls.Control(controls.PHYSICAL / "build/gate" / CUT, tag)
    prior = json.loads((HERE / "controls.json").read_bytes())
    saved = prior["layouts"][CUT][tag]
    period = controls.GUARDED[CUT][tag]
    if (ctrl.hashes != saved["sha256"] or period != saved["guarded_ps"] or
            prior["long"] != fields.stimulus(fields.LONG)):
        raise ValueError("registered inputs differ from previous sweep")
    print(f"{CUT} {tag} {period} ps", file=sys.stderr, flush=True)

    def draws(stream, start):
        results = []
        for i in range(fields.DIES):
            regions, limits, _ = ctrl.prepare("independent", study.SIGMA_PCT, start+i)
            results.append(controls.exercise(regions, ctrl.manifest, stream, period, limits))
        return results

    return dict(sha256=ctrl.hashes, period_ps=period, long=saved["guarded"], reused="controls.json",
                independent=draws(fields.words(fields.SHORT), 0),
                confirmation=draws(confirmation(), 2*fields.DIES))


def sample_guard(row):
    """Require the whole sample interval to fit without retuning any draw."""
    sampling = windows.scan(row["long"], row["period_ps"])
    for guard, result in sampling.items():
        result["zero_phase_passes"] = {
            key: sum(r["first"] is None and min(r["setup_ps"], r["hold_ps"]) >= int(guard)
                     for r in row[key]) for key in ("independent", "confirmation")}
    return sampling


def report(corners):
    sampling = {tag: {name: sample_guard(row) for name, row in group["tx4"].items()}
                for tag, group in corners.items()}
    return dict(seed=fields.SEED, confirmation_seed=fields.SEED+2*fields.DIES,
                sigma_pct=study.SIGMA_PCT, dies=fields.DIES, uncertainty_ps=20,
                short=fields.stimulus(fields.SHORT), long=fields.stimulus(fields.LONG),
                confirmation=accelerated.report({}, fields.FIXED_SEED, 2*fields.DIES)["holdout"],
                corners=corners, tx4_sampling=sampling)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, help="tile_r3 closed-loop CAE logs")
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--corner", choices=study.CORNERS, action="append")
    args = parser.parse_args()
    rows = {c: dict(tile_r3=routed(c, args.logs), compact_cut15=registered(c), tx4=pulse(c, args.gpu))
            for c in args.corner or study.CORNERS}
    print(json.dumps(report(rows), indent=2, allow_nan=False))
