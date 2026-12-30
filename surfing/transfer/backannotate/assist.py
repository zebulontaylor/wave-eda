"""Estimate weak clock leaves and TX aperture on a fresh registered TT route."""

import argparse
from hashlib import sha256
from pathlib import Path

import numpy as np

from ..compiled import clock_rows, launch_groups
from ..compiled.samples import graph_hash
from ..metrics import confusion, stats
from ..predict import load
from ..routed.portable import encode
from ..routed.signals import edges, payload_sha256, read_raw
from .acquire import band


def model_hash(obj):
    return sha256(encode(obj)).hexdigest()


def features(graph, route):
    layout = load(route / "graph.json")
    run = load(route / "results.json")
    rc = load(route / "rc.json")
    if not run["routed"] or run["router_violations"]:
        raise ValueError("requires clean route")
    for key in ("routed.spef", "rc.json", "graph.json"):
        if sha256((route / key).read_bytes()).hexdigest() != run["sha256"][key]:
            raise ValueError(f"changed {key}")

    def c(net):
        return rc[net]["cap_ff"]

    def loads(net):
        return sum(role == "input" for role in layout["nets"][net].values())

    leafs = {}
    groups = launch_groups(graph)
    tx = {i: q for q, ids in enumerate(groups) for i in ids}
    for i, k, level, branch, leaf, row in clock_rows(graph):
        if i in tx and i != groups[tx[i]][0]:
            continue
        b = f"p{k}_{level}_b{branch}"
        name = f"p{k}_{level}_l{leaf}"
        pin = f"xtx{tx[i]}:launch" if not level else f"xg{i}:fast"
        if pin not in layout["nets"][name]:
            raise ValueError("clock topology differs from the graph")
        if name not in leafs:
            t = f"b{k}_{level}"
            spine = sum(c(f"b{k}_neg{j}") + c(f"b{k}_clk{j + 1}") for j in range(level))
            # Separate leaf and parent loading. A slow parent consumes part
            # of the pulse at every child, even when the child has little wire.
            x = [
                c(name),
                loads(name) * (2 if not level else 1),
                c(b),
                loads(b),
                c(t),
                loads(t),
                level,
                int(level == 0),
                rc[name]["coupling_ff"],
                c(f"spine{k}"),
                c(f"sp{k}_0"),
                c(f"sp{k}_1"),
                spine,
            ]
            leafs[name] = {"branch": b, "ids": [], "x": x}
        leafs[name]["ids"].append(i)
    tx_info = {}
    for q, ids in enumerate(groups):
        i = ids[0]
        bit = graph.get("input_bits", graph["inputs"])[i]
        src = layout["cells"][f"xl{bit}"][1]
        x = [
            c(src["D"]),
            c(src["GATE_N"]),
            c(f"lat{bit}"),
            c(f"d{bit}"),
            loads(f"d{bit}"),
        ]
        name = layout["cells"][f"xtx{q}"][1]["launch"]
        tx_info[q] = (i, bit, name, x)
    return leafs, tx_info, run["sha256"]["routed.spef"]


def samples(graph, route, folder, *, startup=False):
    d = load(folder / "results.json")
    leafs, tx_info, spef = features(graph, route)
    if (
        d["graph_sha256"] != graph_hash(graph)
        or d["corner"] != "tt"
        or d["annotation"]["spef_sha256"] != spef
        or sha256((folder / "run.sp").read_bytes()).hexdigest() != d["deck_sha256"]
        or payload_sha256(folder / "trace.raw") != d["samples_sha256"]
    ):
        raise ValueError("different graph, deck, corner, SPEF or trace")
    t, v = read_raw(folder / "trace.raw", d["source"]["stop_ps"])

    def clock(i, threshold):
        return edges(t, v[f"f{i}"], threshold * d["supply_v"])

    roots = np.array(edges(t, v["clk"], d["supply_v"] / 2)["rise_ps"])
    n = len(roots)
    if n != len(d["source"]["words"]) or not np.all(
        np.diff(roots) == d["source"]["period_ps"]
    ):
        raise ValueError("unaligned launches")
    for leaf in leafs.values():
        taps = []
        for i in leaf["ids"]:
            half, low = clock(i, 0.5), clock(i, 0.1)
            if not all(
                len(h[edge]) == n
                for h in (half, low)
                for edge in ("rise_ps", "fall_ps")
            ):
                raise ValueError(f"incomplete clock f{i}")
            taps.append(
                [
                    half["peak_v"][0] if startup else min(half["peak_v"]),
                    min(low["rise_ps"] - roots),
                    max(low["fall_ps"] - roots),
                    half["rise_ps"][0] - roots[0],
                    half["fall_ps"][0] - roots[0],
                    np.median(half["rise_ps"][1:] - roots[1:]),
                    np.median(half["fall_ps"][1:] - roots[1:]),
                ]
            )
        samples = np.array(taps)
        # Worst peak, earliest 10% rise and latest 10% fall over this leaf.
        leaf["target"] = [
            min(samples[:, 0]),
            min(samples[:, 1]),
            max(samples[:, 2]),
            *np.median(samples[:, 3:], axis=0),
        ]
    changes = []
    words = d["source"]["words"]
    for q, (i, bit, _, x) in tx_info.items():
        fast = clock(i, 0.1)
        state = []
        for j, (a, b) in enumerate(zip(fast["rise_ps"], fast["fall_ps"], strict=True)):
            want, lo, hi = band(t, v[f"pin_xtx{q}_d"], (a + b) / 2, d["supply_v"])
            if want != (words[j] >> bit & 1):
                raise ValueError("TX data changed during pulse")
            if j and want != state[-1][0]:
                earliest = state[-1][1] - roots[j]
                changes.append([q, want, x, [earliest, lo - roots[j]]])
            state.append((want, hi))
    return leafs, changes, d


def ridge(x, y, weight=1.0):
    """Standardize continuous inputs and fit one intercept without a penalty."""
    x, y = np.array(x, dtype=float), np.array(y, dtype=float)
    scale = np.maximum(x.std(0), 1e-6)
    centered = (x - x.mean(0)) / scale
    slopes = (
        np.linalg.solve(
            centered.T @ centered + weight * np.eye(x.shape[1]),
            centered.T @ (y - y.mean(0)),
        )
        / scale[:, None]
    )
    return np.vstack([y.mean(0) - x.mean(0) @ slopes, slopes])


def apply(x, weights):
    return np.c_[np.ones(len(x)), np.array(x)] @ weights


def split_models(x, y, group):
    """Hold out a whole fanout branch, or a whole launch bit, at a time."""
    group = np.array(group)
    x, y = np.array(x), np.array(y)
    guess = np.zeros_like(y, dtype=float)
    for label in np.unique(group):
        test = group == label
        guess[test] = apply(x[test], ridge(x[~test], y[~test]))
    err = guess - y
    return {
        "weights": ridge(x, y),
        "group_out_errors": [stats(a) for a in err.T],
        "group_out_p95": np.percentile(abs(err), 95, axis=0),
    }, guess


def charge(volts):
    # A saturated trace cannot determine a time constant. Cap its response
    # near the rail so ringing after the edge cannot dominate the regression.
    return -1 / np.log(1 - np.clip(volts / 1.8, 0.01, 0.995))


def volts(charge):
    return 1.8 * (1 - np.exp(-1 / np.maximum(0.01, charge)))


def train(graph, route, folder, *, startup=False):
    leafs, tx, d = samples(graph, route, folder, startup=startup)
    x = [leaf["x"] for leaf in leafs.values()]
    y = np.array([leaf["target"] for leaf in leafs.values()])
    actual = y[:, 0].copy()
    y[:, 0] = charge(actual)
    fitted, guess = split_models(x, y, [leaf["branch"] for leaf in leafs.values()])
    peaks = volts(guess[:, 0])
    fitted.update(
        peak_error_v=stats(peaks - actual),
        weak=confusion(peaks < 1.62, actual < 1.62),
        guarded=confusion(
            volts(guess[:, 0] + fitted["group_out_p95"][0]) < 1.62, actual < 1.62
        ),
        leaves=len(leafs),
    )
    data = []
    for b in [0, 1]:
        examples = [(q, x, y) for q, bit, x, y in tx if bit == b]
        group, x, y = zip(*examples, strict=True)
        fit, _ = split_models(x, y, group)
        fit["samples"] = len(examples)
        data.append(fit)
    return {
        **({"peak_scope": "first_launch"} if startup else {}),
        "graph_sha256": graph_hash(graph),
        "samples_sha256": d["samples_sha256"],
        "spef_sha256": d["annotation"]["spef_sha256"],
        "supply_v": d["supply_v"],
        "period_ps": d["source"]["period_ps"],
        "high_ps": d["source"]["high_ps"],
        "phase_ps": d["data_offset_ps"],
        "leaves": fitted,
        "data": data,
        "budget": d["launch"]["budget_ps"],
    }


def forecast(graph, route, fit, period, phase):
    if (
        graph_hash(graph) != fit["graph_sha256"]
        or period < fit["period_ps"]
        or phase >= 0
    ):
        raise ValueError(
            "requires the same graph, no shorter low interval and negative phase"
        )
    leafs, tx_info, spef = features(graph, route)
    model = fit["leaves"]
    y = apply([leaf["x"] for leaf in leafs.values()], model["weights"])
    guard = np.array(model["group_out_p95"])
    peak = volts(y[:, 0])
    lower = volts(y[:, 0] + guard[0])
    clock = {
        name: [round(float(v), 5) for v in row]
        for name, row in zip(leafs, np.c_[peak, lower, y[:, 1:]], strict=True)
    }
    aperture = []
    for q, (i, _, name, x) in tx_info.items():
        for bit, m in enumerate(fit["data"]):
            first, last = apply([x], m["weights"])[0] + (phase - fit["phase_ps"])
            rise, fall = clock[name][2:4]
            pre = rise - last - fit["budget"]["tx_pre"]
            post = first + period - fall - fit["budget"]["tx_post"]
            e = m["group_out_p95"]
            aperture.append(
                [q, bit, name, pre, post, pre - guard[1] - e[1], post - guard[2] - e[0]]
            )
    limits = {}
    for index, label in enumerate(
        ("tx_pre", "tx_post", "guarded_pre", "guarded_post"), 3
    ):
        row = min(aperture, key=lambda x: x[index])
        limits[label] = {
            "ps": round(float(row[index]), 3),
            "tx": row[0],
            "new_bit": row[1],
            "leaf": row[2],
        }
    return {
        **({"peak_scope": fit["peak_scope"]} if "peak_scope" in fit else {}),
        "fit_sha256": model_hash(fit),
        "spef_sha256": spef,
        "period_ps": period,
        "phase_ps": phase,
        "high_ps": fit["high_ps"],
        "leaves": clock,
        "launch": limits,
        "weak": [k for k, v in clock.items() if v[0] < 1.62],
        "guarded": [k for k, v in clock.items() if v[1] < 1.62],
        "screen": "check SPICE"
        if lower.min() >= 1.62 and all(v["ps"] > 0 for v in limits.values())
        else "flag",
    }


def score(graph, route, fit, plan, folder):
    if "peak_scope" in plan:
        raise ValueError("use startup scoring for a first-launch peak projection")
    if plan != forecast(graph, route, fit, plan["period_ps"], plan["phase_ps"]):
        raise ValueError("changed predictor or frozen forecast")
    leafs, _, d = samples(graph, route, folder)
    if (
        plan["period_ps"] != d["source"]["period_ps"]
        or plan["phase_ps"] != d["data_offset_ps"]
        or plan["high_ps"] != d["source"]["high_ps"]
        or d["samples_sha256"] == fit["samples_sha256"]
    ):
        raise ValueError("different clock or reused samples")
    measured = np.array([v["target"] for v in leafs.values()])
    predicted = np.array([plan["leaves"][l] for l in leafs])
    weak = measured[:, 0] < 1.62
    return {
        "forecast_sha256": model_hash(plan),
        "samples_sha256": d["samples_sha256"],
        "verdict": d["verdict"],
        "launch": d["launch"],
        "worst_tx": {
            name: d["input_witness"][name][0] for name in ("tx_pre", "tx_post")
        },
        "errors": [stats(x) for x in (np.delete(predicted, 1, axis=1) - measured).T],
        "weak": confusion(predicted[:, 0] < 1.62, weak),
        "guarded": confusion(predicted[:, 1] < 1.62, weak),
        "at_risk": {
            k: [*plan["leaves"][k][:2], round(float(leafs[k]["target"][0]), 5)]
            for k, w in zip(leafs, weak, strict=True)
            if w or k in plan["guarded"]
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("graph", "route", "fit"):
        p.add_argument(name, type=Path)
    p.add_argument("--train", type=Path)
    p.add_argument("--startup", action="store_true")
    p.add_argument("--forecast", type=Path)
    p.add_argument("--period", type=int)
    p.add_argument("--phase", type=int)
    p.add_argument("--score", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    g = load(a.graph)
    if a.train:
        result = train(g, a.route, a.train, startup=a.startup)
        out = a.fit
    elif a.score:
        result = score(g, a.route, load(a.fit), load(a.forecast), a.score)
        out = a.out
    else:
        result = forecast(g, a.route, load(a.fit), a.period, a.phase)
        out = a.forecast
    out.write_bytes(encode(result) + b"\n")


if __name__ == "__main__":
    main()
