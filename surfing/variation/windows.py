"""Apply a single sample phase and uncertainty to every signed field."""

import json
from pathlib import Path

from . import study


HERE = Path(__file__).resolve().parent


def scan(runs, period):
    result = {}
    for guard in (0, 20, 40):
        windows = {key: study.capture_interval(row["margins_ps"], 0, guard) for key, row in runs.items()}
        allowed = {}
        for phase in (-100, 0, 100):
            ok = {k: bool(w and w[0] <= phase <= w[1]) for k, w in windows.items()}
            nominal = ok.pop("nominal")
            allowed[str(phase)] = dict(nominal=nominal, signed_passes=sum(ok.values()),
                                       failed=[k for k, valid in ok.items() if not valid])
        result[str(guard)] = dict(joint=study.interval(list(windows.values()), period), phase_ps=allowed)
    return study.clean(result)


def compare(cadence, measured):
    for key in ("long", "short", "transitions"):
        if cadence[key] != measured[key]:
            raise ValueError("inconsistent stimulus")
    records = {}
    for tag in study.CORNERS:
        earlier = cadence["corners"][tag]
        final = measured["corners"][tag]
        records[tag] = dict(original=scan(earlier["matched"], earlier["tx_period_ps"]),
                            reused_tx=scan(earlier["long"], earlier["period_ps"]),
                            measured_tx=scan(final["long"], final["period_ps"]))
    return records


if __name__ == "__main__":
    inputs = [json.loads((HERE / f"{k}.json").read_bytes()) for k in ("cadence", "accelerated")]
    print(json.dumps(compare(*inputs), indent=2, allow_nan=False))
