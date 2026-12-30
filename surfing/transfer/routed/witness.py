"""Test the three shortest-margin contexts of the continuous TX2 replay."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import torch

from ...native import digest, words
from ..metrics import errors
from ..predict import guarded, load
from .forecast import HERE, observed_q
from .holdout import waveform_stats
from .probe import WORK, simulate, stage
from .signals import stamps
from .stream import REFERENCES, train

# isort: split
from surfing.compact_rc import holdout

ALTERNATE = {"guide640": 1940}


def context(model, reference="tile680"):
    report = load(HERE / f"{reference}_stream.json")
    d = model.circuit
    stream = words(d["graph"], report["launches"])
    if (
        report["word_sha256"] != digest(stream)
        or report["reference_sha256"] != model.source
    ):
        raise ValueError("wrong continuous replay")
    reset = report["reset"]
    targets = {
        "setup": report["settle"],
        "hold": report["next_change"],
        "reset": [reset["gate"], reset["pulse_index"]],
    }
    burst = []
    checks = {}
    for name, (i, j) in targets.items():
        # Each gate can propagate one preceding launch of dependence per level.
        start = max(0, j - d["graph"]["depth"] - 2)
        _, full = model.replay(stream[start : j + 1])
        burst.extend(stream[j - 2 : j + 1])
        checks[name] = {
            "gate": i,
            "long_index": j,
            "burst_index": len(burst) - 1,
            "long_edges_ps": full[i, -1].round(3).tolist(),
        }
    target = holdout.submit(d, burst, "probe")
    bits, pulses = model.replay(burst)
    for row in checks.values():
        row["burst_edges_ps"] = (
            pulses[row["gate"], row["burst_index"]].round(3).tolist()
        )
    plan = model.assess(burst, bits, pulses)
    if reference in ALTERNATE:
        other = ALTERNATE[reference]
        plan["alternate"] = {"read_ps": other, "q_guard": guarded(plan["q_ps"], other)}
    return (
        target,
        pulses,
        plan
        | {
            "words_hex": [f"{w:016x}" for w in burst],
            "contexts": checks,
            "deck_sha256": sha256(target["deck"].encode()).hexdigest(),
        },
    )


def compare(d, folder, prediction, plan, reference="tile680"):
    ref, center = REFERENCES[reference]
    report = holdout.check(d, folder, ref, center)
    (folder / "results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    _, measured, rx, source = stamps(d, folder, False)
    ids = [item["gate"] for item in plan["contexts"].values()]
    troughs = waveform_stats(d, folder, ids)
    rows = {}
    for name, item in plan["contexts"].items():
        i, j = item["gate"], item["burst_index"]
        rows[name] = {
            "edges_ps": measured[i, j].round(3).tolist(),
            "trough_v": round(float(troughs[i, j - 1]), 5),
            "q_ps": [
                [round(a, 3), round(b, 3)]
                for gate, k, a, b in rx
                if (gate, k) == (i, j)
            ],
        }
    g = d["graph"]
    delta = prediction - measured
    result = {
        "verdict": report["verdict"],
        "errors": report["errors"],
        "contexts": rows,
        "samples_sha256": source["samples_sha256"],
        "deck_sha256": source["deck_sha256"],
        "q_ps": observed_q(d, rx),
        "sampled_q_ps": report["common_q_bands_ps"],
        "capture": report["fixed_capture"],
        "worst_reset": report["quality"]["gates"]["max_reset"],
        "min_peak": report["quality"]["gates"]["min_peak"],
        "outputs": errors(delta[g["outputs"]]),
        "gates": errors(delta[len(g["inputs"]) :]),
    }
    if "alternate" in plan:
        t, values = holdout.read_raw(folder / "trace.raw", d["source"]["stop_ps"])
        fixed = holdout.capture(report, t, values, ref, plan["alternate"]["read_ps"])
        errors_at_read = {
            k: v for k, v in report["errors"].items() if k != "fixed_read"
        }
        if not fixed["inside"] or any(
            row["bad_bits"] or "failure" in row for row in fixed["trials"]
        ):
            errors_at_read["fixed_read"] = 1
        result["alternate"] = {
            "verdict": "fail" if errors_at_read else "pass",
            "capture": fixed,
            "errors": errors_at_read,
        }
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference", choices=("tile680", "guide640"), default="tile680"
    )
    parser.add_argument("--work", type=Path)
    parser.add_argument(
        "--midpoint", action="store_true", help="also check the guide at 1930 ps"
    )
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    key = args.reference + "_extremes"
    PLAN = HERE / (key + "_plan.json")
    MEASURED = HERE / (key + "_observed.json")
    folder = args.work or WORK / key
    if args.midpoint:
        if args.reference != "guide640" or args.freeze or args.simulate:
            parser.error("--midpoint reuses an existing guide640 run")
        from .signals import payload_sha256

        source = load(folder / "results.json")
        plan = load(PLAN)
        if (
            source["deck_sha256"] != plan["deck_sha256"]
            or payload_sha256(folder / "trace.raw") != load(MEASURED)["samples_sha256"]
        ):
            raise ValueError("wrong guide run")
        t, v = holdout.read_raw(folder / "trace.raw", source["source"]["stop_ps"])
        result = {
            "samples_sha256": source["samples_sha256"],
            "predicted_guard": guarded(plan["q_ps"], 1930),
            "capture": holdout.capture(
                source, t, v, REFERENCES[args.reference][0], 1930
            ),
        }
        print(result, flush=True)
        file = HERE / "guide640_midpoint.json"
        if args.save:
            file.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        elif result != load(file):
            raise ValueError("changed midpoint measurement")
        raise SystemExit(0)
    d, prediction, plan = context(train(args.reference), args.reference)
    if not PLAN.exists() and (args.simulate or args.freeze):
        with PLAN.open("x") as file:
            json.dump(plan, file, indent=2, allow_nan=False)
            file.write("\n")
    if load(PLAN) != plan:
        raise SystemExit("changed extreme predictions")
    print(plan, flush=True)
    if args.freeze:
        raise SystemExit(0)
    if args.simulate:
        stage(d, folder)
        simulate(folder)
    score = compare(d, folder, prediction, plan, args.reference)
    print(score, flush=True)
    if args.save:
        MEASURED.write_text(json.dumps(score, indent=2, allow_nan=False) + "\n")
    elif load(MEASURED) != score:
        raise SystemExit("extreme measurements changed")
