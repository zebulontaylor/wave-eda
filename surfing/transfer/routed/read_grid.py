"""Compare sampled receiver decisions using only archived forecasts and measurements."""

import json
from argparse import ArgumentParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAYOUTS = ("guide640_coupled", "matched600_coupled", "matched560_coupled")
OPERANDS = tuple(
    f"{fit}_{mode}"
    for fit in ("tile680", "guide640")
    for mode in ("heldout", "complement")
)


def read(name):
    return json.loads((HERE / name).read_text())


def grid(rows):
    false_safe = false_reject = bad = good = 0
    for forecast, intervals in rows:
        for read_ps in range(1800, 2101, 5):
            predicted = forecast[0] <= read_ps - 20 and read_ps + 20 <= forecast[1]
            measured = any(
                a <= read_ps - 20 and read_ps + 20 <= b for a, b in intervals
            )
            bad += not measured
            good += measured
            false_safe += predicted and not measured
            false_reject += measured and not predicted
    return {
        "unsafe": bad,
        "safe": good,
        "false_safe": false_safe,
        "false_reject": false_reject,
    }


def comparison(cases):
    """Keep all Q windows, including receiver-clean cases with a separate pulse fault."""
    groups = {}
    for case in cases:
        plan = read(case + "_plan.json")
        actual = read(case + "_observed.json")
        if case in LAYOUTS:
            windows = {
                "copy_reference": plan["copy_reference_q_ps"],
                "dot_fit": plan["unanchored"]["q_ps"],
                "layout_transfer": plan["q_ps"],
            }
        else:
            windows = {
                "without_adjustment": actual["without_adjustment"]["q_ps"],
                "with_adjustment": plan["q_ps"],
            }
        for k, window in windows.items():
            groups.setdefault(k, []).append((window, actual["sampled_q_ps"]))
    return {k: grid(rows) for k, rows in groups.items()}


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument(
        "group", choices=("layouts", "operands"), nargs="?", default="layouts"
    )
    args = p.parse_args()
    cases = LAYOUTS if args.group == "layouts" else OPERANDS
    print(", ".join(cases))
    print(json.dumps(comparison(cases), indent=2))
