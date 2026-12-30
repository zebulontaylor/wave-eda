"""Predict a registered layout from the nominal timing fit and extracted wire loads."""

import argparse
from copy import deepcopy
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np
import torch

from ..compiled import clock_rows, launch_groups
from ..compiled.samples import graph_hash
from ..predict import load
from ..routed.portable import encode
from .acquire import sample
from .fit import identity, restore
from .replay import predict, score

# TT slopes from readout.distribution.interpolate. Input slew 40 ps,
# secant from 10 to 40 fF, rise then fall. Delays below are in ps.
SLOPE = {
    "clkinv_2": (2.4026, 2.8026),
    "clkinv_4": (1.3252, 1.4206),
    "clkbuf_4": (2.1661, 1.6579),
    "bufinv_16": (0.8227, 0.5942),
    "dlxtn_1": (6.3962, 3.4025),
}


def retime(calibration, meta):
    """Use the original pulse width while changing low time and launch phase."""
    s = calibration["settings"]
    target = identity(meta)
    if s["high_ps"] != target["high_ps"] or target["period_ps"] < s["period_ps"]:
        raise ValueError("requires a fixed high width and no shorter period")
    spacing = target["period_ps"] - s["period_ps"]
    delta = target["data_offset_ps"] - s["data_offset_ps"]
    if not (spacing or delta):
        return calibration
    out = deepcopy(calibration)
    out["settings"].update(
        period_ps=target["period_ps"], data_offset_ps=target["data_offset_ps"]
    )
    out["min_tx_ps"] = [
        None if v is None else [v[0] - delta, v[1] + spacing + delta]
        for v in out["min_tx_ps"]
    ]
    return out


def annotate(graph_path, calibration, folder, meta):
    graph = load(graph_path)
    layout = load(folder / "graph.json")
    manifest = load(folder / "results.json")
    target = identity(meta)
    s = calibration["settings"]
    if (
        not manifest["routed"]
        or manifest["router_violations"]
        or graph_hash(graph) != s["graph_sha256"]
        or sha256(graph_path.read_bytes()).hexdigest() != layout["lower_sha256"]
        or layout["topology"] != "compiled_registered"
        or s["corner"] != "tt"
        or s["annotation"]["mode"] != "estimated"
        or target != {**s, "annotation": target["annotation"]}
    ):
        raise ValueError("requires matching TT registered graph and clock setting")
    for key in ("routed.spef", "graph.json", "rc.json", "sink_r.json"):
        if sha256((folder / key).read_bytes()).hexdigest() != manifest["sha256"][key]:
            raise ValueError(f"changed route file {key}")
    if meta["annotation"]["spef_sha256"] != manifest["sha256"]["routed.spef"]:
        raise ValueError("different target SPEF")
    rc = load(folder / "rc.json")
    resist = load(folder / "sink_r.json")
    nets = layout["nets"]
    cells = layout["cells"]
    model = restore(graph, calibration)
    scale = model.fit["scale"]

    def c(net):
        return rc[net]["cap_ff"]

    def loads(net):
        return sum(role == "input" for role in nets[net].values())

    def source(net):
        return next(
            pin.split(":")[0] for pin, role in nets[net].items() if role == "output"
        )

    def delay(pin, net):
        # Uniformly distributed line plus one receiving pin.
        return log(2) * resist[pin] * (0.5 * c(net) + 3.0) * 0.001

    def clock_path(net, sink):
        # Two fF per local HD connection in the estimated deck.
        buf = np.zeros(2)
        flip = False
        while net != "clk":
            inst = source(net)
            kind, pins = cells[inst]
            slope = np.array(SLOPE[kind])
            buf += (c(net) - 2 * loads(net)) * (slope[::-1] if flip else slope)
            buf += delay(sink, net)
            flip ^= kind.startswith("clkinv")
            net, sink = pins["A"], inst + ":A"
        return (
            buf
            + log(2) * resist[sink] * (0.5 * c("clk") + 2.106 * loads("clk")) * 0.001
        )

    cap = np.array([[c(f"{rail}{i}") for rail in "nt"] for i in range(model.count)])
    cap -= 1
    cap[model.outputs] -= 2
    times = np.zeros((model.count, 2))
    launch_tx = {i: tx for tx, ids in enumerate(launch_groups(graph)) for i in ids}
    for i, k, level, branch, leaf, _ in clock_rows(graph):
        stem = f"spine{k}"
        base = clock_path(stem, f"xb{k}_neg0:in")
        chain = sum(c(f"b{k}_neg{j}") + c(f"b{k}_clk{j + 1}") - 2 for j in range(level))
        tap = c(f"b{k}_{level}") - 1
        bank = f"p{k}_{level}_b{branch}"
        leaf_net = f"p{k}_{level}_l{leaf}"
        tx = f"xtx{launch_tx[i]}" if not level else None
        pin = f"xg{i}:fast" if level else f"{tx}:launch"
        if pin not in nets[leaf_net]:
            raise ValueError("incorrect clock branch assignment")
        times[i] = (
            base
            + scale * (chain + tap + 0.4 * c(bank) + 0.55 * c(leaf_net))
            + delay(pin, leaf_net)
        )
    capture = []
    receiver = []
    for q in range(model.width):
        pin = f"xout{q}"
        net = cells[pin][1]["CLK"]
        capture.append(clock_path(net, pin + ":CLK")[0])
        receiver.append(
            (c(f"q{q}") - 2) * model.fit["load_slopes"]["sbuf"][0]
            + delay(pin + ":D", f"q{q}")
        )
    # A conservative lead/trail envelope pools every TX, independent of data.
    early = []
    late = []
    for i, bit in enumerate(graph.get("input_bits", graph["inputs"])):
        gate = f"xl{bit}"
        clk = cells[gate][1]["GATE_N"]
        advance = clock_path(clk, gate + ":GATE_N")[1]
        advance += np.mean(SLOPE["dlxtn_1"]) * (c(f"lat{bit}") - 2)
        advance += np.mean(SLOPE["bufinv_16"]) * (c(f"d{bit}") - 2)
        early.append(times[i, 0] - advance)
        late.append(advance - times[i, 1])
    out = deepcopy(calibration)
    out["settings"] = target
    out["wire"] = {
        "cap_ff": cap,
        "clock_ps": times,
        "rx_ps": receiver,
        "rc_sha256": manifest["sha256"]["rc.json"],
        "sink_r_sha256": manifest["sha256"]["sink_r.json"],
    }
    out["observed"]["capture_clock_ps"] = np.array(
        out["observed"]["capture_clock_ps"]
    ) + np.array([min(capture), np.median(capture), max(capture)])
    out["min_tx_ps"] = [
        None if span is None else np.array(span) + [min(early), min(late)]
        for span in out["min_tx_ps"]
    ]
    return out


def assisted(graph, copper, projection):
    s = copper["settings"]
    if (
        s["annotation"]["spef_sha256"] != projection["spef_sha256"]
        or any(s[key] != projection[key] for key in ("period_ps", "high_ps"))
        or s["data_offset_ps"] != projection["phase_ps"]
    ):
        raise ValueError("different projected route, frequency or phase")
    count = len(graph["inputs"]) + len(graph["nodes"])
    clock = np.full((count, 2, 2), np.nan)
    for i, k, level, _, leaf, _ in clock_rows(graph):
        row = projection["leaves"][f"p{k}_{level}_l{leaf}"]
        clock[i] = np.array(row[4:]).reshape((2, 2))
    if not np.isfinite(clock).all() or np.any(clock[:, :, 1] <= clock[:, :, 0]):
        raise ValueError("incomplete clock projection")
    updated = deepcopy(copper)
    updated["wire"]["leaf_edges_ps"] = clock
    updated["wire"]["leaf_screen"] = projection["screen"]
    updated["min_tx_ps"] = [
        [
            projection["launch"][k]["ps"] + updated["launch"]["budget_ps"][k]
            for k in ("tx_pre", "tx_post")
        ]
    ] * 2
    return updated


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("graph", "fit", "route", "target", "forecast"):
        p.add_argument(key, type=Path)
    p.add_argument("--score", type=Path)
    p.add_argument("--assist", type=Path)
    a = p.parse_args()
    torch.set_num_threads(1)
    g, cal, meta = map(load, (a.graph, a.fit, a.target / "meta.json"))
    cal = retime(cal, meta)
    copper = annotate(a.graph, cal, a.route, meta)
    if a.assist:
        copper = assisted(g, copper, load(a.assist))
    if not a.score:
        stream = [
            (w, y, j < meta["useful"])
            for j, (w, y) in enumerate(
                zip(meta["source"]["words"], meta["expected"], strict=True)
            )
        ]
        proposal, _ = predict(g, copper, stream)
        baseline, _ = predict(g, cal, stream)
        a.forecast.write_bytes(
            encode(
                {
                    "nominal": baseline,
                    "routed": proposal,
                    "spef_sha256": meta["annotation"]["spef_sha256"],
                    "deck_sha256": meta["deck_sha256"],
                }
            )
            + b"\n"
        )
        return
    archive = load(a.forecast)
    if archive["deck_sha256"] != meta["deck_sha256"]:
        raise ValueError("different routed deck")
    row = sample(g, a.target)
    observed = score(row, copper, archive["routed"])
    a.score.write_bytes(encode(observed) + b"\n")


if __name__ == "__main__":
    main()
