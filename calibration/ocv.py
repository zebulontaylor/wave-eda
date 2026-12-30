"""Match the routed variation constraints and check sensor capture under delay stress."""

from pathlib import Path

from timing import window
from variation import bounds

RESULTS = Path(__file__).resolve().parents[1] / "variation/results"
SKEW_PS = 20


def load(summary, timing, pulses, directional, ppm, path=None):
    """Match the extraction by its route, timing, library and SDF digests."""
    window.integer(ppm, "ocv_ppm", 1)
    if ppm >= bounds.PPM:
        raise ValueError("ocv_ppm must be below 1000000")
    hashes = dict(summary["sha256"])
    hashes.update({tag + ".sdf": row["sdf_sha256"] for tag, row in directional.items()})
    matches = []
    for candidate in (path,) if path is not None else RESULTS.glob("*_bounds.json"):
        report = bounds.read(candidate)
        if report["sha256"] == hashes:
            matches.append((candidate, report))
    if len(matches) != 1:
        raise ValueError("need one matching routed two-cycle variation report")
    path, report = matches[0]
    if (report["top"] != summary["top"]
            or report["clock"] != dict(jitter_ps=5, drift_ppm=1000, skew_ps=SKEW_PS)):
        raise ValueError("variation report does not match the timing model")
    corners = bounds.validate_report(report, hashes, timing, pulses, directional, flops=summary["flops"])
    return corners, bounds.digest(path)


def checks(rows, period, ppm, jitter_ps, drift_ppm):
    budget = bounds.available(period, 2, jitter_ps, drift_ppm, SKEW_PS)
    return bounds.margins(rows, budget, ppm, ppm)


def sensor_margin_fs(monitor, uncertainty, short, long, ppm):
    """The first new sample and preceding old sample must retain their indices."""
    margins = []
    for pin in monitor["endpoints"]:
        tap = pin["name"].split("/")[0]
        index = monitor["capture_cycles"][{"sample0": 0, "sample1": 1}[tap]]
        late = pin["late_ps"] * (bounds.PPM + ppm)
        early = pin["early_ps"] * (bounds.PPM - ppm)
        u = uncertainty + SKEW_PS
        margins.extend(((index * short - pin["setup_ps"] - u) * bounds.PPM - late,
                        early - ((index - 1) * long + pin["hold_ps"] + u) * bounds.PPM))
    return min(margins) // 1000
