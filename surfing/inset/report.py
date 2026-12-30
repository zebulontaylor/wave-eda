"""Score candidate launches, data validity and launch-index controls separately."""

import json
from hashlib import sha256

import torch

from ..model import PHYSICAL, arithmetic
from ..native import digest
from .model import FLOAT, groups, index_bits, isolated_batch, observed, replay

BOUNDARY = PHYSICAL / "io/results.json"


def stamp(x):
    return round(float(x), 3)


def witness(values, stream, pins=None, first=0):
    """Use zero-based gate or pin IDs. Some constraints start at launch one."""
    bad = values <= 0

    def location(j, k):
        k += first
        return {
            "pin": int(pins[j]) if pins is not None else j,
            "launch": k,
            "packed_hex": [f"{w:016x}" for w in stream[max(0, k - 1) : k + 1]],
            "ps": stamp(values[j, k - first]),
        }

    result = {
        "errors": int(bad.sum()),
        "launches": int(bad.any(0).sum()),
        "worst": location(*divmod(int(values.argmin()), values.size(1))),
    }
    if result["errors"]:
        k = int(bad.any(0).int().argmax())
        result["first"] = location(int(bad[:, k].int().argmax()), k)
    return result


def transmit(low, stream, period, offset):
    changes = index_bits(stream, 64).diff(dim=1).bool()

    def guard(x):
        return witness(x.masked_fill(~changes, torch.inf), stream, first=1)

    return {
        "changes": int(changes.sum()),
        "offset_ps": offset,
        "before": guard(low[:, 1:, 0] - offset - 15),
        "after": guard(period + offset - 15 - low[:, :-1, 1]),
    }


def read(data, output, stream, period, delay, rx):
    """Associate every receiver sample with the latest settled pulse index."""
    rise = data[output, :, 0]
    settled = rise + rx["max_settle_ps"]
    at = torch.arange(len(stream), dtype=FLOAT) * period
    arrivals = settled + at
    if not (arrivals.diff(dim=1) > 0).all():
        raise ValueError("receiver arrivals out of order")
    stamps = (at + delay).expand_as(arrivals).contiguous()
    index = torch.searchsorted(arrivals, stamps, right=True) - 1
    setup = delay - settled
    hold = period + rise[:, 1:] + rx["min_contamination_ps"] - delay
    return {
        "read_ps": delay,
        "wrong_index": int((index != torch.arange(len(stream))).sum()),
        "setup": witness(setup, stream, output),
        "hold": witness(hold, stream, output, 1),
        "within_20ps_guard": int((setup < 20).sum() + (hold < 20).sum()),
    }


def fingerprint(bits, data, checks):
    def hash_tensor(values):
        return sha256((values * 1000).round().to(torch.int32).numpy().tobytes()).hexdigest()

    return {
        "bits": sha256(bits.byte().numpy().tobytes()).hexdigest(),
        "pulses": hash_tensor(data),
        "margins": digest({k: hash_tensor(v) for k, v in checks.items()}),
    }


def levels(graph):
    stage = {n["id"]: n["level"] for n in graph["nodes"]}
    groups = {}
    for i in graph["outputs"]:
        groups.setdefault(str(stage[i]), []).append(i)
    return groups


def measured_q(graph, record):
    """Use both thresholds on each changing Q. Static Q adds no transition."""

    if not record["rx_fs"]:
        return None

    def band(pins):
        starts = [
            (a / 1000 + record["period_ps"], i, j) for i, j, a, b in record["rx_fs"] if i in pins and j
        ]
        ends = [(b / 1000, i, j) for i, j, a, b in record["rx_fs"] if i in pins]
        return {"settled": list(max(ends)), "next_change": list(min(starts))}

    return {level: band(pins) for level, pins in dict(levels(graph), shared=graph["outputs"]).items()}


def windows(graph, data, period, rx, errors):
    """Intersect all launch windows at a level before combining output levels."""
    rows = {}
    for level, pins in levels(graph).items():
        rise = data[pins, :, 0]
        left = float(rise.max()) + rx["max_settle_ps"]
        right = float(rise[:, 1:].min()) + period + rx["min_contamination_ps"]
        early, late = errors[level]
        rows[level] = {
            "unadjusted_ps": [stamp(left), stamp(right)],
            "guarded_ps": [stamp(left + 20 + late), stamp(right - 20 - early)],
        }
    rows["shared"] = {
        key: [max(v[key][0] for v in rows.values()), min(v[key][1] for v in rows.values())]
        for key in ("unadjusted_ps", "guarded_ps")
    }
    return rows


def assess(graph, record, model, tx, stream, device, errors):
    bits, data, checks, low = replay(graph, record, model, tx, stream, device)
    output = graph["outputs"]
    period = record["period_ps"]
    expected = [arithmetic().reference("tile", w) for w in stream]
    if not bits[output].equal(index_bits(expected, 40)):
        raise ValueError("arithmetic mismatch")
    envelope = json.loads(BOUNDARY.read_bytes())["envelope"]["tt"]
    margins = {k: witness(v, stream, first=int(k == "gap")) for k, v in checks.items()}
    margins["rx_width"] = witness(checks["width"][output] - envelope["min_width_ps"], stream, output)
    margins["rx_gap"] = witness(checks["gap"][output] - envelope["min_gap_ps"], stream, output, 1)
    delays = {2 * period, 3 * period, 3 * period + 20, 4 * period, 1480, record["read_ps"]}
    if record["variant"] == "tail3" and period == 480:
        delays.update([1538, 1540])
    if record["variant"] == "tail3" and period == 440:
        delays.update([1499, 1523])
    if record["variant"] == "tail3" and period == 460:
        delays.update([1510, 1520, 1523, 1530, 1538, 1540])
    return {
        "launches": len(stream),
        "stream_sha256": digest(stream),
        "arithmetic_bits": len(expected) * 40,
        "expected_sha256": digest(expected),
        "fingerprint": fingerprint(bits, data, checks),
        "guards": margins,
        "launch": [transmit(low, stream, period, d) for d in (70, -period // 5)],
        "windows": windows(graph, data, period, envelope, errors),
        "reads": [read(data, output, stream, period, d, envelope) for d in sorted(delays)],
    }


def residuals(delta):
    delta = delta[delta.isfinite().all(-1)]
    return {
        "count": delta.size(0),
        "mean_absolute_ps": [stamp(x) for x in delta.abs().mean(0)],
        "max_absolute_ps": [stamp(x) for x in delta.abs().amax(0)],
    }


def validate(graph, record, model, tx, start=0, *, stimulus=None):
    stream = record["words"]
    _, data, checks, _low = replay(graph, stimulus or record, model, tx, stream)
    _, measured, _ = observed(graph, record)
    err = data[:, start:] - measured[:, start:]
    err[measured[:, start:, 0] < 0] = torch.nan
    failures = record["pulse_failures"]
    warnings = []
    for i, j in failures["missing"] + [row[:2] for row in failures["runt"]]:
        warnings.append(
            {
                "pin": i,
                "launch": j,
                "width_ps": stamp(checks["width"][i, j]),
                "reset_margin_ps": stamp(checks["reset"][i, j]) if j else None,
                "weak_pulse_margin_ps": stamp(checks["weak_pulse"][i, j]),
            }
        )
    rx = torch.tensor([row for row in record["rx_fs"] if row[1] >= start], dtype=torch.long).reshape(
        -1, 4
    )
    onset = rx[:, 2:].to(FLOAT) / 1000.0
    delays = onset - data[rx[:, 0], rx[:, 1], 0:1]
    observed_delays = onset - measured[rx[:, 0], rx[:, 1], 0:1]
    errors = {}
    for level, pins in levels(graph).items():
        rise = err[pins, :, 0]
        rise = rise[rise.isfinite()]
        errors[level] = [stamp(rise.max().clamp_min(0)), stamp((-rise).max().clamp_min(0))]
    # Compare modeled settling and contamination with actual 10/90% crossings.
    envelope = json.loads(BOUNDARY.read_bytes())["envelope"]["tt"]
    return {
        "samples_sha256": record["samples_sha256"],
        "pulse_failures": failures,
        "at_bad_pulses": warnings,
        "first_launch": start,
        "rx_transitions": len(rx),
        "rise_early_late_allowance_ps": errors,
        "measured_rx_ps": [stamp(observed_delays[:, 0].min()), stamp(observed_delays[:, 1].max())]
        if len(rx)
        else None,
        "contamination_margin_ps": stamp(delays[:, 0].min() - envelope["min_contamination_ps"])
        if len(rx)
        else None,
        "settle_margin_ps": stamp(envelope["max_settle_ps"] - delays[:, 1].max()) if len(rx) else None,
        "gate_edges": residuals(err[len(graph["inputs"]) :].flatten(0, 1)),
        "output_edges": residuals(err[graph["outputs"]].flatten(0, 1)),
        "tx_edges": residuals(err[: len(graph["inputs"])].flatten(0, 1)),
        "flags": {
            k: int((x[:, max(0, start - int(k == "gap")) :] <= 0).sum()) for k, x in checks.items()
        },
    }


def isolated(graph, holdout, model):
    classes = next(groups(graph))[-1]
    results = {}
    for op, (coeff, floors, failed) in model.items():
        x, target, valid, pair, metrics = isolated_batch(op, holdout, classes)
        warning = (metrics["reset"] <= floors.amax(0)[pair]) | (metrics["common"] <= failed[pair])
        results[op] = {
            "valid": int(valid.sum()),
            "invalid": int((~valid).sum()),
            "false_warnings": int((warning & valid).sum()),
            "missed": int((~warning & ~valid).sum()),
            "edges": residuals((x @ coeff - target)[valid]),
        }
    return results
