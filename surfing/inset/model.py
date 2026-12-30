"""Learn the inset gate response in ps, then replay on a common CPU or CUDA grid."""

from collections import defaultdict
from itertools import groupby

import torch

from ..model import ARITY
from .samples import connected

FLOAT = torch.float64
LOADS = (3, 6, 11)


def index_bits(words, width):
    return torch.tensor([[w >> i & 1 for w in words] for i in range(width)])


def groups(graph):
    """Keep different loads on each pin of the same type of gate distinct."""
    loads = defaultdict(list)
    for gate in graph["nodes"]:
        for pin, src in enumerate(gate["args"]):
            loads[src].append((gate["op"], pin))
    classes = sorted({tuple(sorted(loads[n["id"]])) for n in graph["nodes"]})
    nets = sorted(graph["nodes"], key=lambda n: (n["level"], n["op"]))
    for (_, op), nodes in groupby(nets, key=lambda n: (n["level"], n["op"])):
        nodes = list(nodes)
        ids = [g["id"] for g in nodes]
        args = [g["args"] for g in nodes]
        load = [classes.index(tuple(sorted(loads[i]))) for i in ids]
        # Partition gates, never the launch history used by reset checks.
        for start in range(0, len(nodes), 64):
            group = slice(start, start + 64)
            yield op, ids[group], args[group], load[group], len(classes)


def branch(op, bits, rise, fall):
    """Inputs are [gate, launch, pin]. Return the enabling branch and bit."""
    count = bits.sum(-1)
    if op == "smaj":
        bit = (count >= 2).long()
        same = bits == bit[..., None]
        # Stable sorting resolves equal-time pins in graph order.
        order = rise.masked_fill(~same, torch.inf).argsort(dim=-1, stable=True)
        mask = order.argsort(dim=-1) < 2
    elif op == "sand":
        bit = (count == 2).long()
        first = rise.masked_fill(bits.bool(), torch.inf).argmin(-1)
        mask = (first[..., None] == torch.arange(2, device=rise.device)) | bit[..., None].bool()
    else:
        bit = count % 2
        mask = torch.ones_like(bits, dtype=torch.bool)
    return bit, rise.masked_fill(~mask, -torch.inf).amax(-1), fall.masked_fill(~mask, torch.inf).amin(-1)


def previous(x, start):
    return torch.cat((torch.full_like(x[:, :1], start), x[:, :-1]), 1)


def features(op, bits, rise, fall, fast, load, classes, period, *, isolated=False):
    """Fit delays from enable and assist fall. Every time is relative to its root."""
    bit, enable, end = branch(op, bits, rise, fall)
    start, stop = fast.unbind(-1)
    phase = enable - start
    latest = torch.maximum(stop, fall.amax(-1))
    begin = torch.minimum(start, rise.amin(-1))
    free = begin - previous(latest, -1000) + period
    pattern = sum(bits[..., i] << i for i in range(ARITY[op]))
    old = previous(pattern, -1)
    pair = (old + 1) * 8 + pattern
    features = [
        torch.ones_like(enable),
        phase / 50,
        phase.clamp_min(0) / 50,
        (stop - start - 200) / 10,
        (end - stop) / 50,
        (end - stop).clamp_min(0) / 50,
        (latest - stop) / 50,
        (free.clamp(60, 280) - 180) / 100,
        (old < 0).to(FLOAT),
        (previous(bit, -1) == bit).to(FLOAT),
    ]
    for i in range(ARITY[op]):
        skew = rise[..., i] - enable
        features += [
            skew / 50,
            skew.abs() / 50,
            (fall[..., i] - stop) / 50,
            previous(bits[..., i], 0).to(FLOAT),
            (skew / 50).clamp(-1, 1),
        ]
    # Stack charge depends on which inputs conduct on successive launches.
    for i in range(ARITY[op]):
        repeated = (bits[..., i] == previous(bits[..., i], -1)).to(FLOAT)
        features.extend([repeated, repeated * (bits[..., i] - 0.5), repeated * phase / 100])
    features.extend(
        [
            (old == pattern).to(FLOAT),
            (old == pattern) * phase / 100,
            phase.clamp_max(-55) / 50,
            phase.clamp_min(65) / 50,
        ]
    )
    for k in range(1 << ARITY[op]):
        features.append((pattern == k).to(FLOAT))
    for k in range(classes):
        features.append(
            torch.zeros_like(enable) if isolated else (load[:, None] == k).to(FLOAT).expand_as(enable)
        )
    features += [
        torch.ones_like(enable) * (load[:, None] - 6) / 5 if isolated else torch.zeros_like(enable)
    ]
    values = torch.stack(features, -1)
    metrics = {
        "phase": phase,
        "common": end - enable,
        "assist": torch.minimum(end, stop) - torch.maximum(enable, start),
        "reset": free,
        "skew": rise.amax(-1) - rise.amin(-1),
    }
    return values, bit, torch.stack((enable, stop), -1), pair, metrics


def observed(graph, record, device="cpu"):
    if connected.fused.graph_hash(graph) != record["graph_sha256"]:
        raise ValueError("graph changed")
    t = lambda name: torch.tensor(record[name + "_fs"], device=device, dtype=FLOAT) / 1000
    return t("fast"), t("data"), t("tx_low")


def truth(graph, words):
    bits = [*index_bits(words, 64)[graph["input_bits"]]]
    for n in graph["nodes"]:
        count = sum(bits[a] for a in n["args"])
        bits.append(
            (count == 2).long()
            if n["op"] == "sand"
            else (count >= 2).long()
            if n["op"] == "smaj"
            else count % 2
        )
    return torch.stack(bits)


def isolated_batch(op, raw, classes):
    trials = defaultdict(list)
    for row in raw["observations"]:
        if row["op"] == op:
            trials[row["load_ff"], row["trial_id"]].append(row)
    batches = list(trials.values())
    for trial in batches:
        if len(trial) != 4 ** ARITY[op] + 1 or any(
            r["prev"] != (trial[j - 1]["word"] if j else None) for j, r in enumerate(trial)
        ):
            raise ValueError(f"invalid history for {op}")

    def column(key, default=None):
        return torch.tensor(
            [[r[key] if r[key] is not None else default for r in seq] for seq in batches], dtype=FLOAT
        )

    bits = (column("word").long()[..., None] >> torch.arange(ARITY[op])) & 1
    fast = column("fast_ps")
    root = fast[..., 0:1]
    args = column("args_ps") - root[..., None]
    load = column("load_ff")[:, 0]
    x, _bit, base, pair, metrics = features(
        op, bits, *args.unbind(-1), fast - root, load, classes, raw["period_ps"], isolated=True
    )
    target = column("out_ps", [0, 0]) - root - base
    return x, target, column("valid").bool(), pair, metrics


def fit(graph, record, cells, count):
    if (
        cells["profile"] != record["profile"]
        or cells["corner"] != "tt"
        or cells["period_ps"] != record["period_ps"]
        or cells["holdout"]
        or any(record["includes_sha256"][name] != h for name, h in cells["includes_sha256"].items())
    ):
        raise ValueError("incompatible characterization")
    fast, data, _ = observed(graph, record)
    if (data < 0).any() or any(record["pulse_failures"].values()):
        raise ValueError("cannot fit a damaged trace")
    bits = truth(graph, record["words"])
    rows = defaultdict(list)
    for op, ids, args, load, classes in groups(graph):
        x, bit, base, _, _ = features(
            op,
            bits[args, :count].transpose(1, 2),
            *data[args, :count].transpose(1, 2).unbind(-1),
            fast[ids, :count],
            torch.tensor(load),
            classes,
            record["period_ps"],
        )
        if not bit.equal(bits[ids, :count]):
            raise ValueError(f"wrong conducting branch {op}")
        rows[op].append((x.flatten(0, 1), (data[ids, :count] - base).flatten(0, 1)))
    model, coverage = {}, {}
    for op, chunks in rows.items():
        x, target, valid, _pair, _metrics = isolated_batch(op, cells, classes)
        # Lower weight for ideal PWL input ramps and lumped loads.
        features_in, labels = (torch.cat(parts) for parts in zip(*chunks))
        weight = (len(features_in) / valid.sum().item()) ** 0.5 * 0.5
        design = torch.cat((features_in, x[valid] * weight))
        values = torch.cat((labels, target[valid] * weight))
        ridge = torch.eye(design.size(1), dtype=FLOAT)
        ridge[0, 0] = 0
        coeff = torch.linalg.solve(design.T @ design + ridge, design.T @ values)
        # A missed reset gives only a lower bound on the required interval.
        floors = torch.zeros((len(LOADS), 72), dtype=FLOAT)
        failed_overlap = torch.zeros(72, dtype=FLOAT)
        last = {}
        for row in cells["observations"]:
            if row["op"] != op:
                continue
            key = row["load_ff"], row["trial_id"]
            window = [row["fast_ps"], *row["args_ps"]]
            if row["prev"] is not None:
                deadline = row["ready_ps"] or min(a for a, b in window)
                idx = (row["prev"] + 1) * 8 + row["word"]
                slot = LOADS.index(row["load_ff"]), idx
                floors[slot] = max(floors[slot], deadline - last[key])
            if row["out_ps"] is None or row["peak_v"] < 1.62:
                idx = ((row["prev"] if row["prev"] is not None else -1) + 1) * 8 + row["word"]
                failed_overlap[idx] = max(failed_overlap[idx], row["overlap_ps"])
            last[key] = max(b for a, b in window)
        states = 1 << ARITY[op]
        if not (floors.view(-1, 9, 8)[:, 1 : states + 1, :states] > 0).all():
            raise ValueError(f"missing recovery evidence for {op}")
        coverage[op] = {
            "connected": len(features_in),
            "isolated": int(valid.sum()),
            "rejected": int((~valid).sum()),
        }
        model[op] = coeff, floors, failed_overlap
    return model, coverage


def transmitters(graph, record, count):
    """Average measured TX4 delays by input transition and copy number."""
    fast, data, _ = observed(graph, record)
    bits = truth(graph, record["words"])[: len(graph["inputs"]), :count]
    kind = previous(bits, 2) * 2 + bits
    delta = data[: len(bits), :count] - fast[: len(bits), :count]
    means = []
    for copy in range(4):
        values = delta[copy::4]
        transitions = kind[copy::4]
        grouped = []
        for k in range(6):
            selected = values[transitions == k]
            if not len(selected):
                selected = values[transitions % 2 == k % 2]
            grouped.append(selected.mean(0))
        means.append(torch.stack(grouped))
    return torch.stack(means)


def replay(graph, record, model, tx, words, device="cpu"):
    """Propagate one candidate event per rail pair per launch, even after a warning."""
    period, n = record["period_ps"], len(words)
    fast, _, low = observed(graph, record, device)
    index = torch.arange(n, device=device).clamp_max(fast.size(1) - 1)
    size = len(graph["inputs"])
    bits = torch.empty((len(fast), n), dtype=torch.long, device=device)
    bits[:size] = index_bits(words, 64)[graph["input_bits"]].to(device)
    kind = previous(bits[:size], 2) * 2 + bits[:size]
    copy = torch.arange(size, device=device)[:, None] % 4
    data = torch.empty((*bits.shape, 2), dtype=FLOAT, device=device)
    data[:size] = (fast[:size, index] + tx.to(device)[copy, kind]).round(decimals=3)
    checks = {
        k: torch.full_like(data[..., 0], torch.inf)
        for k in (
            "common",
            "assist",
            "reset",
            "rise_delay",
            "separation",
            "weak_pulse",
            *(f"reset_{load}ff" for load in LOADS),
        )
    }
    for op, ids, args, load, classes in groups(graph):
        coeff, floors, failed_overlap = (v.to(device) for v in model[op])
        taps = fast[ids][:, index]
        pins = data[args, :].transpose(1, 2)
        x, bit, base, pair, metrics = features(
            op,
            bits[args, :].transpose(1, 2),
            *pins.unbind(-1),
            taps,
            torch.tensor(load, device=device),
            classes,
            period,
        )
        bits[ids] = bit
        data[ids] = (x @ coeff + base).round(decimals=3)
        checks["rise_delay"][ids] = data[ids, :, 0] - base[..., 0]
        for k in ("common", "assist"):
            checks[k][ids] = metrics[k]
        checks["weak_pulse"][ids] = metrics["common"] - failed_overlap[pair]
        for load_ff, thresholds in zip(LOADS, floors, strict=True):
            checks[f"reset_{load_ff}ff"][ids, 1:] = (metrics["reset"] - thresholds[pair])[:, 1:]
        checks["reset"][ids, 1:] = (metrics["reset"] - floors.amax(0)[pair])[:, 1:]
        checks["separation"][ids, 1:] = pins[:, 1:, :, 0].amin(-1) + period - pins[:, :-1, :, 1].amax(-1)
        del x, pins
    checks["gap"] = period + data[:, 1:, 0] - data[:, :-1, 1]
    checks["width"] = data[..., 1] - data[..., 0]
    return (
        bits.cpu(),
        data.cpu(),
        {name: value.cpu() for name, value in checks.items()},
        low[:, index].cpu(),
    )
