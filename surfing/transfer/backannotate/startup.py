"""Score the first launch of a shortened routed transient against frozen plans."""

import argparse
from pathlib import Path

import numpy as np
import torch

from ..metrics import confusion, errors, stats
from ..predict import load
from ..routed.portable import encode
from .assist import features, forecast, model_hash
from .pins import plan
from .route import annotate, assisted, retime


def aligned(probe, names, root, period):
    """Reject a later pulse that could otherwise replace a missing first one."""
    result = np.full((len(names), 2), np.nan)
    weak = {}
    incomplete = []
    for i, (active, other) in enumerate(names):
        event = probe["first"].get(active)
        if event is None or None in event:
            incomplete.append(active)
            continue
        rise, fall, peak = event
        if (
            not 0 < rise < fall < probe["stop_ps"]
            or fall - rise >= period
            or other in probe["first"]
            and probe["first"][other][0] <= rise
        ):
            incomplete.append(active)
            continue
        result[i] = [rise - root, fall - root]
        if peak < 1.62:
            weak[active] = peak
    return result, weak, incomplete


def score(graph_path, calibration, route, meta, base, probe):
    g = load(graph_path)

    def saved(name):
        return load(base.with_name(base.name + f"_{name}.json"))

    hist = saved("assist")
    first = saved("first")
    leafs, _, spef = features(g, route)
    source = meta["source"]
    root, period = source["rise_ps"], source["period_ps"]
    if (
        probe["full_deck_sha256"] != meta["deck_sha256"]
        or probe["spef_sha256"] != spef
        or probe["controls"]
        != {
            "period": period,
            "phase_ps": meta["data_offset_ps"],
            "high_ps": source["high_ps"],
            "capture": meta["cycles"],
        }
        or first.get("peak_scope") != "first_launch"
        or first
        != forecast(
            g,
            route,
            load(base.with_name("assist_startup_fit.json")),
            period,
            meta["data_offset_ps"],
        )
    ):
        raise ValueError("different probe, deck or initial peak estimate")
    cal = retime(calibration, meta)
    copper = annotate(graph_path, cal, route, meta)
    estimators = {}
    forecasts = {}
    for variant, config in (
        ("baseline", copper),
        ("learned", assisted(g, copper, hist)),
    ):
        stamp, prepared = plan(g, cal, config, route, meta, saved(variant))
        if stamp != saved(variant + "_pins"):
            raise ValueError(f"different {variant} forecast")
        forecasts[variant] = model_hash(stamp)
        _, names, bits, records = prepared
        n = stamp["driver_pairs"]
        estimators["nominal"] = records["nominal"]
        estimators[variant] = records["routed"]
    clock_names = [(f"f{i}", None) for i in range(n)]
    data_names = [(names[i][b], names[i][1 - b]) for i, b in enumerate(bits[:n, 0])]
    clocks, weak_f, bad_f = aligned(probe, clock_names, root, period)
    drivers, weak_d, bad_d = aligned(probe, data_names, root, period)
    metrics = {}
    for model, (pulse, clock, _, _) in estimators.items():
        metrics[model] = {
            "assist_errors": errors((clock[:, 0] - clocks)[:, None])[:3],
            "data_errors": errors((pulse[:n, 0] - drivers)[:, None])[:3],
        }
    measurements = {}
    missing = []
    for name, leaf in leafs.items():
        pins = [f"f{i}" for i in leaf["ids"]]
        if any(pin in bad_f for pin in pins):
            missing.append(name)
            continue
        measurements[name] = min(probe["first"][pin][2] for pin in pins)
    actual = np.array(list(measurements.values()))
    planned = np.array([first["leaves"][k] for k in measurements])
    return {
        "role": "first_launch",
        "samples_sha256": probe["samples_sha256"],
        "stop_ps": probe["stop_ps"],
        "pulses": n,
        "plans_sha256": forecasts,
        "first_plan_sha256": model_hash(first),
        "errors": metrics,
        "weak_assists": weak_f,
        "weak_drivers": weak_d,
        "missing_clocks": bad_f,
        "missing_drivers": bad_d,
        "missing_leaves": missing,
        "worst_leaf_peak_error_v": stats(planned[:, 0] - actual),
        "point": confusion(planned[:, 0] < 1.62, actual < 1.62),
        "guarded": confusion(planned[:, 1] < 1.62, actual < 1.62),
        "leaves": {
            k: [*first["leaves"][k][:2], v]
            for k, v in measurements.items()
            if v < 1.62 or k in first["guarded"]
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("graph", "calibration", "route", "target", "base", "probe", "out"):
        p.add_argument(name, type=Path)
    a = p.parse_args()
    torch.set_num_threads(1)
    result = score(
        a.graph,
        load(a.calibration),
        a.route,
        load(a.target / "meta.json"),
        a.base,
        load(a.probe),
    )
    a.out.write_bytes(encode(result) + b"\n")


if __name__ == "__main__":
    main()
