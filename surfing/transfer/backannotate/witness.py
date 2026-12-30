"""Freeze a short held-input experiment around a predicted limiting D transition."""

import argparse
from hashlib import sha256
from pathlib import Path

from ..predict import load
from ..routed.portable import encode
from .replay import predict, read_log


def burst(graph, calibration, report, path, reference, limit, count):
    if (
        sha256(path.read_bytes()).hexdigest() != report["log_sha256"]
        or sha256(encode(calibration)).hexdigest() != report["calibration_sha256"]
        or reference["samples_sha256"] != calibration["samples_sha256"]
        or reference["role"] != "training"
    ):
        raise ValueError("different calibration, reference or launch log")
    q, last = report["d_capture"][limit + "_pin_launch"]
    first = last - count + 1
    rows = read_log(path)[first : last + 1]
    if count < 2 or first < 0 or not all(x[-1] for x in rows):
        raise ValueError(
            "need consecutive issued operations ending at the selected D transition"
        )
    text = "".join(f"{word:017x} {target:08x}\n" for word, target, _ in rows)
    s = calibration["settings"]
    drain = max(s["cycles"], 3, (graph["depth"] + 3) // 4)
    trial = rows + [(rows[-1][0], rows[-1][1], False)] * drain
    forecast, (_, rx, _) = predict(graph, calibration, trial)
    selected = [x for x in rx if x[0] == q and x[2] == count - 1]
    if len(selected) != 1:
        raise ValueError("the short burst lost the selected D transition")
    _, b, j, start, stop = selected[0]
    # The largest absolute error on the training burst is a sensitivity
    # scale, not a coverage guarantee for a new operand sequence.
    obs = calibration["observed"]["capture_clock_ps"]
    budget = calibration["budget_ps"]
    c = s["cycles"] * s["period_ps"]
    hold = start - (c - s["period_ps"] + obs[2] + budget["hold"])
    setup = c + obs[0] - budget["setup"] - stop

    def envelope(x, k):
        movement = reference["d_errors"][k][2] + s["step_ps"]
        return [round(x - movement, 3), round(x + movement, 3)]

    context = {
        "source_log_sha256": report["log_sha256"],
        "forecast_sha256": sha256(encode(forecast)).hexdigest(),
        "hex_sha256": sha256(text.encode()).hexdigest(),
        "clock_rows": path.read_text().splitlines()[first : last + 1],
        "limit": limit,
        "pin": f"pin_xout{q}_d",
        "new_value": b,
        "burst_index": j,
        "stream_index": last,
        "stream_cycle": last + 1,
        "drain_repeats": drain,
        "predicted_D_ps": [round(start, 3), round(stop, 3)],
        "hold_ps": round(hold, 3),
        "setup_ps": round(setup, 3),
        "hold_sensitivity_ps": envelope(hold, 0),
        "setup_sensitivity_ps": envelope(setup, 1),
    }
    return text, forecast, context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("graph", "calibration", "stream", "log", "reference", "prefix"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--limit", choices=["setup", "hold"], default="hold")
    parser.add_argument("--count", type=int, default=4)
    a = parser.parse_args()
    text, report, context = burst(
        load(a.graph),
        load(a.calibration),
        load(a.stream),
        a.log,
        load(a.reference),
        a.limit,
        a.count,
    )
    a.prefix.parent.mkdir(parents=True, exist_ok=True)
    a.prefix.with_suffix(".hex").write_text(text)
    for suffix, row in (("forecast", report), ("context", context)):
        a.prefix.with_name(a.prefix.name + "_" + suffix + ".json").write_bytes(
            encode(row) + b"\n"
        )


if __name__ == "__main__":
    main()
