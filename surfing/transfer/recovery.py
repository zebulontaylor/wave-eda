"""Check isolated pulses and joint drain/rail recovery at untrained loads."""

from collections import defaultdict

import numpy as np

from ..inset.model import LOADS, groups, isolated_batch
from ..inset.model import fit as fit_prior
from ..inset.samples import PHYSICAL
from .metrics import confusion, stats
from .model import fit, isolated
from .predict import load


def calibration(train):
    """Measure the residual time from output fall to the next ready sample."""
    times = defaultdict(list)
    last = {}
    for row in train["observations"]:
        key = row["op"], row["load_ff"], row["trial_id"]
        previous = last.get(key)
        if row["prev"] is not None and previous and row["ready_ps"] is not None:
            times[key[:2]].append(row["ready_ps"] - previous[1])
        last[key] = row["out_ps"]
    return times


def compare(graph, train, new, old, holdout):
    times = calibration(train)
    classes = next(groups(graph))[-1]
    report = {}
    for op, (coeff, floors, _) in old.items():
        x, y, valid, pair, metrics = isolated_batch(op, holdout, classes)
        samples, measured, ok = isolated(op, holdout)
        if not np.array_equal(ok, valid.numpy()):
            raise ValueError("unexpected holdout masks or loads")
        features, base, _ = samples.features(op, classes)
        predicted = base + np.stack(
            [a @ b for a, b in zip(features, new.coeff[op], strict=True)], -1
        )
        prior_error = (x @ coeff - y).numpy()
        new_error = predicted - measured
        floor = np.array([np.percentile(times[op, f], 95) for f in LOADS])
        reserve = np.interp(samples.loads, LOADS, floor)
        ready = np.array(
            [
                r["ready_ps"] if r["ready_ps"] is not None else np.nan
                for r in holdout["observations"]
                if r["op"] == op
            ]
        ).reshape(ok.shape)[:, 1:]
        count = predicted.shape[1]
        # Readiness refers to the interval before the current launch.
        origins = np.array(
            [r["fast_ps"][0] for r in holdout["observations"] if r["op"] == op]
        )
        ready -= origins.reshape(-1, count)[:, 1:]
        prev = predicted[:, :-1, 1] - samples.period
        estimate = prev + reserve[:, None]
        first = np.minimum(0, samples.pulses[:, 1:, :, 0].min(-1))
        prior = (metrics["reset"] <= floors.amax(0)[pair]).numpy()[:, 1:]
        report[op] = {
            "prior": [stats(prior_error[ok][:, k]) for k in range(2)],
            "transfer": [stats(new_error[ok][:, k]) for k in range(2)],
            "reset_prior": confusion(prior, np.isnan(ready)),
            "reset_transfer": confusion(estimate >= first, np.isnan(ready)),
            "reset_5ps": confusion(estimate + 5 >= first, np.isnan(ready)),
            "ready_ps": stats(estimate - ready),
            "reserve_ps": np.round(reserve[[0, -1]], 3).tolist(),
        }
    return report


def study(graph, connected, cells, new, old):
    holdout = load(PHYSICAL / "lean_fitted/holdout.json")
    if (
        not holdout["holdout"]
        or cells["includes_sha256"] != holdout["includes_sha256"]
        or cells["period_ps"] != holdout["period_ps"]
        or any(r["load_ff"] in LOADS for r in holdout["observations"])
    ):
        raise ValueError("wrong holdout data")
    report = {"new_load": compare(graph, cells, new, old, holdout)}
    # All observed recharge misses are in three width/skew sweeps. Hold out
    # the entire sweeps at all loads before refitting either model.
    held = {7, 11, 14}
    split = [
        cells
        | {
            "observations": [
                r for r in cells["observations"] if (r["trial_id"] in held) == test
            ]
        }
        for test in (False, True)
    ]
    count = len(connected["words"])
    new = fit(graph, connected, split[0], count)
    old, _ = fit_prior(graph, connected, split[0], count)
    report["long_input"] = compare(graph, split[0], new, old, split[1])
    return report
