"""Check every launch in a continuous stream, including rail pulses on bubbles."""

import itertools
from hashlib import sha256

import numpy as np

from ..compiled import banks
from ..compiled.screen import Screen
from ..metrics import confusion, errors, stats
from ..model import previous
from ..predict import digest
from ..routed.portable import encode
from .fit import identity, physical_words, restore
from .profile import spread


def read_log(path):
    """Parse rv32_surf's cycle, sub, a, b, result, launch, pc, fwd_a, fwd_b log."""
    stream = []
    for cycle, line in enumerate(path.read_text().splitlines(), 1):
        n, sub, a, b, result, valid, _, _, _ = line.split()
        a, b, result = (int(x, 16) for x in (a, b, result))
        if (
            int(n) != cycle
            or sub not in ("0", "1")
            or valid not in ("0", "1")
            or not (0 <= a < 1 << 32 and 0 <= b < 1 << 32)
            or (a + (-b if int(sub) else b)) % 2**32 != result
            or (not int(valid) and (a or b or int(sub)))
        ):
            raise ValueError(f"wrong arithmetic, launch tag or bubble at cycle {cycle}")
        stream.append((a | b << 32 | int(sub) << 64, result, bool(int(valid))))
    return stream


def overlap(g, data, period, valid):
    """Compare new TX activity to output pulses of earlier words."""
    tx = data[g["inputs"], :, 0].max(axis=0)
    rx = data[g["outputs"]]
    out = {}
    for k in (1, 2):
        # Include only consecutive issued words for this test.
        take = np.convolve(valid, np.ones(k + 1), mode="valid") == k + 1
        if not take.any():
            continue
        arrival = tx[k:] + period * k
        lead = rx[:, :-k, 0].min(0) - arrival
        end = rx[:, :-k, 1].max(0) - arrival
        out[str(k)] = {
            "windows": int(take.sum()),
            "before_first_output": int((lead[take] > 0).sum()),
            "before_last_reset": int((end[take] > 0).sum()),
            "lead_ps": spread(lead[take]),
            "until_last_reset_ps": spread(end[take]),
        }
        if k == 2:
            # Count all three active at a single instant. A pending pulse
            # by itself does not establish simultaneous activity.
            stamp = tx[2:]
            youngest = data[g["inputs"], 2:, 1].min(0) > stamp
            active = data[len(g["inputs"]) :, 1:-1]
            middle = (
                (active[..., 0] <= stamp + period) & (active[..., 1] > stamp + period)
            ).sum(0)
            oldest = ((rx[:, :-2, 0] <= arrival) & (rx[:, :-2, 1] > arrival)).sum(0)
            together = youngest & (middle > 0) & (oldest > 0)
            out["2"]["simultaneously_active"] = int(together[take].sum())
            out["2"]["min_middle_active"] = int(middle[take].min())
            out["2"]["min_oldest_outputs_active"] = int(oldest[take].min())
    return out


def endpoints(bits, data, model):
    b = bits[model.outputs] ^ model.invert[:, None]
    q, j = np.nonzero(b != previous(b, 0))
    edges = data[model.outputs[q], j, 0, None] + model.rx[q, b[q, j]]
    return [
        (int(pin), int(b[pin, w]), int(w), float(start), float(stop))
        for pin, w, (start, stop) in zip(q, j, edges, strict=True)
    ]


def margins(rx, calibration):
    if not rx:
        return None
    s, b = calibration["settings"], calibration["budget_ps"]
    lo, _, hi = calibration["observed"]["capture_clock_ps"]
    period = s["period_ps"]
    c = period * s["cycles"]
    q, j, x, y = (0, 2, 3, 4)
    late = max(rx, key=lambda z: z[y])
    early = min(rx, key=lambda z: z[x])
    return {
        "transitions": len(rx),
        "latest_settle_ps": round(float(late[y]), 3),
        "first_contamination_ps": round(float(early[x]), 3),
        "setup_ps": round(float(c + lo - late[y] - b["setup"]), 3),
        "hold_ps": round(float(early[x] - c + period - hi - b["hold"]), 3),
        "setup_pin_launch": [late[q], late[j]],
        "hold_pin_launch": [early[q], early[j]],
    }


def launch_margin(bits, calibration):
    """Bound launch aperture by the worst training sample of each transition."""
    budget = calibration["launch"]["budget_ps"]
    delta = np.diff(bits, axis=1)
    out = {}
    for k, code in enumerate((-1, 1)):
        changes = int((delta == code).sum())
        window = calibration["min_tx_ps"][k]
        if changes:
            out[str(k)] = {
                "count": changes,
                "slack_ps": None
                if window is None
                else [
                    round(float(window[i] - budget[name]), 3)
                    for i, name in enumerate(("tx_pre", "tx_post"))
                ],
            }
    return out


def spacing(calibration, period):
    """Change only the low interval of a periodic, single-wave burst."""
    s = calibration["settings"]
    if s["cycles"] != 1 or period <= s["high_ps"] * 2 or period == s["period_ps"]:
        raise ValueError(
            "requires a distinct single-wave period with sufficient low time"
        )
    change = period - s["period_ps"]
    spans = [
        None if x is None else [x[0], x[1] + change] for x in calibration["min_tx_ps"]
    ]
    return {**calibration, "settings": {**s, "period_ps": period}, "min_tx_ps": spans}


def predict(g, calibration, stream, device="cpu", *, phase=None, spacing_ps=None):
    if spacing_ps is not None:
        calibration = spacing(calibration, spacing_ps)
    model = restore(g, calibration)
    period = model.period
    words, targets, valid = zip(*stream, strict=True)
    if len(stream) < 3:
        raise ValueError("need three launches or more")
    bits, data, join, clear = model.replay(physical_words(g, words), device)
    if not np.isfinite(data).all():
        raise ValueError("pulse timing overflow")
    actual = bits[model.outputs] ^ model.invert[:, None]
    if not all(
        sum(int(bit) << i for i, bit in enumerate(actual[:, j])) == y
        for j, y in enumerate(targets)
    ):
        raise ValueError("wrong output words")
    rx = endpoints(bits, data, model)
    margin = margins(rx, calibration)
    gaps = period + data[:, 1:, 0] - data[:, :-1, 1]
    widths = data[..., 1] - data[..., 0]
    residual = 0.5 * np.exp(-np.maximum(gaps, 0) / model.tau[:, None])
    i, j = map(int, np.unravel_index(residual.argmax(), residual.shape))
    launch = launch_margin(bits[: model.size], calibration)
    external = {}
    if phase is not None:
        # At fixed period, moving the input ramp exchanges pre and post
        # margin. This assumes no phase-dependent change to latch delay.
        delta = phase - calibration["settings"]["data_offset_ps"]
        if not -period / 2 < phase < 0 or not delta:
            raise ValueError("phase transfer needs a new valid data phase")
        for edge in ("pre", "post"):
            shift = -delta if edge == "pre" else delta
            external[edge] = round(
                calibration["launch"]["slack_ps"]["ext_" + edge] + shift, 3
            )
            for event in launch.values():
                if event["slack_ps"]:
                    side = int(edge == "post")
                    event["slack_ps"][side] = round(event["slack_ps"][side] + shift, 3)
    flags = {
        "launch": int(
            any(x <= 0 for x in external.values())
            or any(
                not row["slack_ps"] or min(row["slack_ps"]) <= 0
                for row in launch.values()
            )
        ),
        "joint_reset": int((residual >= 0.1).sum()),
        "width": int((widths <= 0).sum()),
        "input_gap": int(clear["ps"] <= 0),
        "input_overlap": int(join["ps"] <= 0),
        "capture": int(
            margin is not None and min(margin["setup_ps"], margin["hold_ps"]) <= 0
        ),
    }
    if "leaf_screen" in calibration.get("wire", {}):
        flags["weak_assist_or_launch"] = int(
            calibration["wire"]["leaf_screen"] == "flag"
        )
    report = {
        "calibration_sha256": sha256(encode(calibration)).hexdigest(),
        "words_sha256": sha256(encode(words)).hexdigest(),
        "edges_fs_sha256": digest(data),
        "period_ps": period,
        "training_verdict": calibration["verdict"],
        "tx_by_new_bit": launch,
        "cycles": len(words),
        "issued": sum(valid),
        "bubbles": len(words) - sum(valid),
        "identical_neighbors": sum(a == b for a, b in itertools.pairwise(words)),
        "driver_pulses": int(bits.size),
        "output_checks": int(actual.size),
        "overlap": overlap(g, data, period, valid),
        "input_overlap": join,
        "input_gap": clear,
        "min_gap_ps": round(float(gaps.min()), 3),
        "min_width_ps": round(float(widths.min()), 3),
        "worst_reset": {
            "pair": i,
            "launch": j + 1,
            "prior_pin": f"{'nt'[bits[i, j]]}{i}",
            "fraction_of_supply": round(float(residual[i, j]), 6),
        },
        "d_capture": margin,
        "warnings": flags,
        "prediction": "fail"
        if any(flags.values())
        else "pass"
        if margin
        else "unknown",
    }
    if phase is not None:
        report["projected_phase_ps"] = phase
        report["projected_external_slack_ps"] = external
    if spacing_ps is not None:
        report["projected_spacing_ps"] = spacing_ps
    if calibration["verdict"] == "different graph":
        # Latch margin depends on input fanout, which changed with the graph.
        report.pop("tx_by_new_bit")
        report["warnings"].pop("launch")
        report["prediction"] = "unqualified"
    return report, (data, rx, residual)


def diagnostic(row):
    """Compare measured internal pairs even if the registered interface failed."""
    g, m = row["graph"], row["meta"]
    words = m["source"]["words"]
    period = m["source"]["period_ps"]
    model = Screen(g, m["corner"], period)
    _, nominal, _, _ = model.replay(physical_words(g, words), "cpu")
    observed = row["data"]
    budget = m["launch"]["budget_ps"]
    return {
        "role": "pulse_only",
        "verdict": m["verdict"],
        "errors": m["errors"],
        "samples_sha256": m["samples_sha256"],
        "deck_sha256": m["deck_sha256"],
        "settings": identity(m),
        "launch": m["launch"],
        "tx_by_new_bit": {
            str(b): [
                round(float(v - budget[key]), 3)
                for v, key in zip(
                    np.min(rows, axis=0), ("tx_pre", "tx_post"), strict=True
                )
            ]
            for b, rows in enumerate(row["tx_windows"])
            if rows
        },
        "overlap": overlap(
            g, observed, period, [j < m["useful"] for j in range(len(words))]
        ),
        "levels": [
            {
                "rise_ps": spread(observed[ids, :, 0]),
                "fall_ps": spread(observed[ids, :, 1]),
                "clock_rise_ps": spread(row["clock"][ids, :, 0]),
            }
            for ids in banks(g)
        ],
        "max_reset_v": round(float(row["lows"].max()), 6),
        "d_contamination_ps": spread([r[3] for r in row["rx"]]),
        "d_settle_ps": spread([r[4] for r in row["rx"]]),
        "d_events": len(row["rx"]),
        "nominal_errors": errors(nominal - observed),
    }


def score(row, calibration, forecast, *, reference=False):
    g, meta = row["graph"], row["meta"]
    phase = forecast.get("projected_phase_ps") if forecast else None
    spacing_ps = forecast.get("projected_spacing_ps") if forecast else None
    if spacing_ps is not None:
        calibration = spacing(calibration, spacing_ps)
    expected_settings = calibration["settings"].copy()
    if phase is not None:
        expected_settings["data_offset_ps"] = phase
    if identity(meta) != expected_settings:
        raise ValueError("different physical settings")
    same_trace = meta["samples_sha256"] == calibration["samples_sha256"]
    same_words = sha256(encode(meta["source"]["words"])).hexdigest() == calibration.get(
        "calibration_words_sha256"
    )
    if reference and (not same_trace or not same_words or forecast is not None):
        raise ValueError("reference attribution requires the training burst")
    if not reference and (
        same_trace
        or (
            same_words
            and phase is None
            and spacing_ps is None
            and "wire" not in calibration
        )
    ):
        raise ValueError("a separate stimulus is required")
    stream = [
        (w, y, j < meta["useful"])
        for j, (w, y) in enumerate(
            zip(meta["source"]["words"], meta["expected"], strict=True)
        )
    ]
    result, (data, rx, residual) = predict(g, calibration, stream, phase=phase)
    if spacing_ps is not None:
        result["projected_spacing_ps"] = spacing_ps
    if not reference and result != forecast:
        raise ValueError("frozen forecast differs from replay on these words")
    timing = calibration["timing"]
    pulse = np.empty_like(data)
    for ids, pair in zip(
        banks(g),
        [timing["tx_ps"]] + [s["pulse_ps"] for s in timing["levels"]],
        strict=True,
    ):
        pulse[ids] = pair
    cold = Screen(g, meta["corner"], result["period_ps"])
    _, nominal, _, _ = cold.replay(physical_words(g, meta["source"]["words"]), "cpu")
    estimates = {"nominal": nominal, "event_model": pulse, "propagated": data}
    if "pool_shift_ps" in calibration:
        base = restore(
            g, {k: v for k, v in calibration.items() if k != "pool_shift_ps"}
        )
        _, estimates["stage_only"], _, _ = base.replay(
            physical_words(g, meta["source"]["words"]), "cpu"
        )
    metrics = {}
    for key, edges in estimates.items():
        delta = edges - row["data"]
        metrics[key] = {
            "drivers": errors(delta),
            "outputs": errors(delta[g["outputs"]]),
            "levels": [errors(delta[ids]) for ids in banks(g)],
        }
    observed = sorted(row["rx"])
    predicted = sorted(rx)
    if [x[:3] for x in observed] != [x[:3] for x in predicted]:
        raise ValueError("unmatched D transitions")
    q_delta = np.array(predicted)[:, 3:] - np.array(observed)[:, 3:]
    valid = [x[-1] for x in stream]
    report = {
        "samples_sha256": meta["samples_sha256"],
        "deck_sha256": meta["deck_sha256"],
        "role": "training"
        if reference
        else "new_graph"
        if calibration["verdict"] == "different graph"
        else "spacing_only"
        if same_words and spacing_ps is not None and phase is None
        else "wires_only"
        if same_words and "wire" in calibration
        else "phase_only"
        if same_words
        else "holdout",
        "verdict": meta["verdict"],
        "errors": meta["errors"],
        "overlap": overlap(g, row["data"], result["period_ps"], valid),
        "actual_capture": meta.get("choices"),
        "actual_launch": meta["launch"],
        "d_errors": [stats(x) for x in q_delta.T],
        "d_with_training_budget": margins(observed, calibration),
        "reset": confusion(residual >= 0.1, row["lows"] >= meta["supply_v"] * 0.1),
        "max_reset_v": round(float(row["lows"].max()), 6),
        "edge_errors": metrics,
    }
    if reference:
        report["self_replay"] = result
    else:
        report["forecast_sha256"] = sha256(encode(forecast)).hexdigest()
        witnesses = {}
        for name, field in (("hold", 3), ("setup", 4)):
            pin, j = result["d_capture"][name + "_pin_launch"]
            index = next(k for k, e in enumerate(observed) if (e[0], e[2]) == (pin, j))
            point = {
                "pin": pin,
                "launch": j,
                "predicted_ps": round(predicted[index][field], 3),
                "observed_ps": round(float(observed[index][field]), 3),
                "new_value": observed[index][1],
            }
            if "output" in meta:
                point["observed_pin_min_ps"] = meta["output"]["bits"][pin][name + "_ps"]
            witnesses[name] = point
        report["limiting_transitions"] = witnesses
    return report
