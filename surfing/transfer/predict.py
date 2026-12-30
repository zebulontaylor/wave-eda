"""Forecast active pulses and the common stored-Q interval before running a tile."""

import json
from argparse import ArgumentParser
from hashlib import sha256

import numpy as np
import torch

from ..inset.samples import CASES, PHYSICAL, apply_trim, circuit, connected, path
from .clock import BUILD, HERE, estimate, measure
from .model import fit, previous


def load(file):
    return json.loads(file.read_bytes())


def digest(values):
    return sha256(np.rint(values * 1000).astype("<i8").tobytes()).hexdigest()


def training():
    return (
        circuit("tt480"),
        load(path("tt480")),
        load(PHYSICAL / "lean_fitted/tt.json"),
    )


def taps(design, probe, nominal, train):
    return estimate(design, probe, nominal, load(HERE / "probes.json")["tt480"], train)


def q_band(bits, data, period, outputs, rx, start=0):
    """Intersect 10/90% intervals on changing Q only. A repeat has no Q edge."""
    b = bits[outputs]
    changing = b != previous(b, 0)
    times = data[outputs, :, 0, None] + rx[b]
    changing[:, :start] = False
    settle = times[..., 1][changing]
    changing[:, : start + 1] = False
    contaminate = times[..., 0][changing]
    return [
        round(float(settle.max()), 3) if len(settle) else None,
        round(period + float(contaminate.min()), 3) if len(contaminate) else None,
    ]


def guarded(window, read):
    a, b = window
    return a is not None and b is not None and a + 20 <= read <= b - 20


def forecast(case, words, *, design=None, probe=None, selected=None, reads=None):
    nominal, train, cells = training()
    model = fit(nominal["graph"], train, cells, len(train["words"]))
    if design is None:
        design = circuit(case)
    if probe is None:
        probe = load(HERE / "probes.json")[case]
    graph, period = design["graph"], design["source"]["period_ps"]
    fast = taps(design, probe, nominal, train)
    bits, data, margins = model.replay(graph, fast, words, period)
    window = q_band(bits, data, period, graph["outputs"], model.rx)
    if reads is None:
        reads = [CASES[case][-1]]
    checks = {}
    for label, item in (selected or {}).items():
        i, j = item["gate"], item["trial_index"]
        checks[label] = {
            "gate": i,
            "launch": j,
            "rise_ps": round(float(data[i, j, 0]), 3),
            "width_ps": round(float(data[i, j, 1] - data[i, j, 0]), 3),
            "assist_margin_ps": round(float(margins[i, j]), 3),
        }
    i, j = (int(k) for k in np.unravel_index(margins.argmin(), margins.shape))
    return {
        "case": case,
        "period_ps": period,
        "launches": len(words),
        "probe_sha256": probe["probe_sha256"],
        "edges_fs_sha256": digest(data),
        "assist_fs_sha256": digest(margins[len(graph["inputs"]) :]),
        "q_ps": window,
        "q_guard": {str(read): guarded(window, read) for read in reads},
        "warnings": int((margins < 0).sum()),
        "least_assist": {
            "gate": i,
            "launch": j,
            "margin_ps": round(float(margins[i, j]), 3),
        },
        "selected": checks,
    }


def blind(case):
    plan = path(case + "_witness_plan")
    trial = load(plan)
    words = [int(w, 16) for w in trial["words_hex"]]
    reads = [
        x["read_ps"]
        for x in [trial["predicted_read"], *trial.get("alternate_reads", [])]
    ]
    row = forecast(case, words, selected=trial["selected"], reads=reads)
    row["plan_sha256"] = sha256(plan.read_bytes()).hexdigest()
    return row


def new_period(case, period):
    """Run or verify the loaded clock replica for this period. Keep D at +70 ps."""
    kind, _, width, _, _ = CASES[case]
    d = connected.design.drive(connected.circuit(kind, period), 70)
    if width != 1.15:
        d = apply_trim(d, f"w{width}")
    folder = BUILD / f"{case}_period{period}"
    return d, measure(d, folder, simulate=not folder.exists())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--words", nargs="+", help="64-bit hexadecimal launch words")
    parser.add_argument(
        "--read", type=int, nargs="+", help="read delays from launch in ps"
    )
    parser.add_argument(
        "--period",
        type=int,
        help="change the period in ps and simulate a timing replica",
    )
    parser.add_argument("--witness", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(1)
    if args.witness:
        if args.words or args.read or args.period is not None:
            parser.error("the witness fixes the words and reads")
        report = blind(args.case)
    else:
        words = (
            [int(w, 16) for w in args.words]
            if args.words
            else circuit(args.case)["source"]["words"]
        )
        if any(not 0 <= w < 2**64 for w in words):
            parser.error("word outside unsigned 64-bit range")
        if args.period is None:
            report = forecast(args.case, words, reads=args.read)
        else:
            if args.period <= 0 or not args.read:
                parser.error("a new period needs a positive value and --read")
            design, probe = new_period(args.case, args.period)
            report = forecast(
                args.case, words, design=design, probe=probe, reads=args.read
            )
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
