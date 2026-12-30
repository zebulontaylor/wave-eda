"""Estimate event windows for a new pulse graph using a shared registered boundary."""

import argparse
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from random import Random

import numpy as np
import torch

from ..compiled import banks, launch_groups
from ..compiled.samples import emit, graph_hash
from ..compiled.screen import Screen
from ..predict import load
from ..routed.portable import encode
from .__main__ import compare_devices
from .acquire import sample
from .fit import identity, physical_words, restore
from .profile import profile
from .replay import endpoints, predict, score


def transfer(graph, reference, period=None):
    """Retain measured boundary terms, dropping all gate and stage residuals."""
    s = reference["settings"]
    if s["annotation"]["mode"] != "estimated" or reference["verdict"] != "pass":
        raise ValueError("use passing registered training at estimated loads")
    period = s["period_ps"] if period is None else period
    if period <= s["high_ps"] + 80:
        raise ValueError("clock low interval would be too short")
    base = Screen(graph, s["corner"], period)
    result = {
        k: deepcopy(reference[k])
        for k in (
            "settings",
            "launch",
            "min_tx_ps",
            "tx_ps",
            "rx_ps",
            "budget_ps",
            "samples_sha256",
        )
    }
    result["observed"] = {
        k: reference["observed"][k] for k in ("input_ps", "capture_clock_ps")
    }
    result["settings"].update(graph_sha256=graph_hash(graph), period_ps=period)
    result["verdict"] = "different graph"
    # The pruned stage and leaf occupancy equations come from the bare library.
    # Use only a common HD insertion correction for the new fanout tree.
    shift = np.median(reference["clock_shift_ps"], axis=0)
    result["clock_shift_ps"] = [shift] * len(banks(graph))
    result["gate_shift_ps"] = [[0.0, 0.0]] * len(banks(graph))
    result["reset_tau_ps"] = {**base.fit["tau_ps"], **reference["reset_tau_ps"]}
    result["reference_sha256"] = sha256(encode(reference)).hexdigest()
    return result


def basis(graph):
    """Exercise both polarities, repeats and transitions independently of CPU logs."""
    rng = Random(0)
    width = emit.launch_ids(graph)[-1] + 1
    mask = (1 << width) - 1
    return [0, mask, mask, 0] + [rng.getrandbits(width) for _ in range(60)]


def estimate(graph, reference, period=None):
    cfg = transfer(graph, reference, period)
    model = restore(graph, cfg)
    words = basis(graph)
    bits, pulses, join, clear = model.replay(physical_words(graph, words), "cpu")
    rx = endpoints(bits, pulses, model)
    if not rx or not np.isfinite(pulses).all():
        raise ValueError("insufficient receiver activity or divergent pulse timing")
    times = model.clock[:, np.minimum(np.arange(len(words)), 1)]
    settings = cfg["settings"]
    desc = (
        f"Cross-graph {model.corner.upper()} estimate, {model.period} ps. "
        f"HD insertion from {reference['samples_sha256'][:16]}, compiled cell library. "
        "No physical qualification of this graph."
    )
    timing, spread = profile(
        {
            "graph": graph,
            "meta": {**settings, "source": {"period_ps": model.period}},
            "clock": times,
            "data": pulses,
            "rx": rx,
            "inputs": cfg["observed"]["input_ps"],
            "capture": cfg["observed"]["capture_clock_ps"],
        },
        source=desc,
    )
    return timing, {
        "graph_sha256": graph_hash(graph),
        "reference_graph_sha256": reference["settings"]["graph_sha256"],
        "reference_sha256": cfg["reference_sha256"],
        "basis_sha256": sha256(encode(words)).hexdigest(),
        "basis_size": len(words),
        "gates": len(graph["nodes"]),
        "depth": graph["depth"],
        "reference_depth": len(reference["gate_shift_ps"]) - 1,
        "dual_transmitters": sum(len(ids) == 2 for ids in launch_groups(graph)),
        "capture_lead": graph.get("capture_lead", 0),
        "period_ps": model.period,
        "latency": settings["cycles"],
        "source_period_ps": reference["settings"]["period_ps"],
        "isolated_only": sorted(
            {n["op"] for n in graph["nodes"]} & set(model.fit["isolated"])
        ),
        "min_width_ps": round(float((pulses[..., 1] - pulses[..., 0]).min()), 3),
        "min_gap_ps": round(
            float((model.period + pulses[:, 1:, 0] - pulses[:, :-1, 1]).min()), 3
        ),
        "input_overlap": join,
        "input_gap": clear,
        "estimated_spread": spread,
        "qualification": "unmeasured graph",
    }


def logic_log(path):
    """Pack the CAE logic log as {b,a,op}. Check expected outputs in replay."""
    stream = []
    for cycle, line in enumerate(path.read_text().splitlines(), 1):
        index, valid, op, a, b, result, pc = line.split()
        op, a, b, result, pc = [int(x, 16) for x in (op, a, b, result, pc)]
        if (
            int(index) != cycle
            or valid not in ("0", "1")
            or not 0 <= op < 32
            or not all(0 <= value < 2**32 for value in (a, b, result, pc))
            or valid == "0"
            and any((op, a, b, result, pc))
        ):
            raise ValueError(f"invalid logic launch or idle word at cycle {cycle}")
        stream.append((b << 37 | a << 5 | op, result, bool(int(valid))))
    return stream


def deck_projection(graph, reference, profile, meta):
    """Accept a staged estimated-load deck with the same interface settings."""
    cfg = transfer(graph, reference, profile["period_ps"])
    supplied = identity(meta)
    expected = {**cfg["settings"], "annotation": supplied["annotation"]}
    if (
        supplied != expected
        or supplied["annotation"]["mode"] != "estimated"
        or reference["settings"]["graph_sha256"] == supplied["graph_sha256"]
    ):
        raise ValueError(
            "requires a different graph with matching estimated-load settings"
        )
    cfg["settings"] = supplied
    cfg["timing"] = profile
    return cfg


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("graph", "reference", "profile", "summary"):
        p.add_argument(arg, type=Path)
    p.add_argument("--period", type=int)
    p.add_argument("--logic-log", type=Path)
    p.add_argument("--crosscheck-cuda", action="store_true")
    p.add_argument("--stage", type=Path)
    p.add_argument("--observed", type=Path)
    a = p.parse_args()
    torch.set_num_threads(1)
    graph, source = load(a.graph), load(a.reference)
    timing, summary = estimate(graph, source, a.period)
    if a.logic_log:
        stream = logic_log(a.logic_log)
        cal = transfer(graph, source, a.period)
        result, (cpu, _, _) = predict(graph, cal, stream)
        if a.crosscheck_cuda:
            other, (gpu, _, _) = predict(graph, cal, stream, "cuda")
            compare_devices(result, other, cpu, gpu)
        result["log_sha256"] = sha256(a.logic_log.read_bytes()).hexdigest()
        summary["stream"] = result
    elif a.crosscheck_cuda:
        p.error("--crosscheck-cuda requires --logic-log")
    if a.stage:
        meta = load(a.stage / "meta.json")
        cal = deck_projection(graph, source, timing, meta)
        stream = [
            (word, out, j < meta["useful"])
            for j, (word, out) in enumerate(
                zip(meta["source"]["words"], meta["expected"], strict=True)
            )
        ]
        summary["deck_sha256"] = meta["deck_sha256"]
        summary["forecast"], _ = predict(graph, cal, stream)
        if a.observed:
            if summary != load(a.summary) or timing != load(a.profile):
                raise ValueError("different frozen estimate, deck or timing profile")
            result = score(sample(graph, a.stage), cal, summary["forecast"])
            a.observed.write_bytes(encode(result) + b"\n")
            return
    elif a.observed:
        p.error("--observed requires --stage")
    a.profile.write_text(json.dumps(timing, indent=2) + "\n")
    a.summary.write_bytes(encode(summary) + b"\n")


if __name__ == "__main__":
    main()
