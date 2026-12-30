"""Compare a frozen nominal and extracted replay at every named driver and sink."""

import argparse
import csv
import gzip
import io
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np
import torch

from ..compiled.samples import emit
from ..metrics import confusion, errors, stats
from ..predict import digest, load
from ..routed.portable import encode
from ..routed.signals import edges, events, payload_sha256, read_raw
from .fit import restore
from .replay import predict
from .route import annotate, assisted, retime


def sinks(folder, count):
    """Group by pin pair, retaining physical rail order through inversion."""
    nets = load(folder / "graph.json")["nets"]
    resistance = load(folder / "sink_r.json")
    rc = load(folder / "rc.json")
    pairs = []
    for i in range(count):
        groups = {}
        for bit, prefix in enumerate("nt"):
            net = f"{prefix}{i}"
            for pin, role in nets[net].items():
                if role != "input":
                    continue
                inst, port = pin.split(":")
                key = inst, port[0] if port not in ("one", "zero") else "rx"
                pair = groups.setdefault(key, [None, None])
                if pair[bit] is not None:
                    raise ValueError("duplicate pulse sink")
                delta = log(2) * resistance[pin] * (0.5 * rc[net]["cap_ff"] + 3) * 0.001
                pair[bit] = ("pin_" + pin.replace(":", "_").lower(), delta)
        for pair in groups.values():
            if None in pair:
                raise ValueError("incomplete pulse sink")
            pairs.append((i, *pair))
    return pairs


def plan(g, cal, copper, folder, meta, archive):
    if archive["deck_sha256"] != meta["deck_sha256"]:
        raise ValueError("different target deck")
    words = meta["source"]["words"]
    stream = [
        (w, y, j < meta["useful"])
        for j, (w, y) in enumerate(zip(words, meta["expected"], strict=True))
    ]
    bits = np.array([emit.evaluate(g, w)[0] for w in words]).T
    n = len(bits)
    pairs = sinks(folder, n)
    sink_ids = np.array([i for i, _, _ in pairs])
    ids = np.r_[np.arange(n), sink_ids]
    delays = np.array([[a[1], b[1]] for _, a, b in pairs])
    wire = delays[np.arange(len(pairs))[:, None], bits[sink_ids]]
    names = [(f"n{i}", f"t{i}") for i in range(n)] + [(a[0], b[0]) for _, a, b in pairs]
    prediction = {}
    stamp = {
        "archive_sha256": sha256(encode(archive)).hexdigest(),
        "driver_pairs": n,
        "sink_pairs": len(sink_ids),
        "pairs_sha256": sha256(encode(names)).hexdigest(),
    }
    for name, source in (("nominal", cal), ("routed", copper)):
        result, (pulses, rx, low) = predict(g, source, stream)
        if result != archive[name]:
            raise ValueError(f"{name} prediction changed")
        timing = pulses[ids]
        if name == "routed":
            timing[n:] += wire[..., None]
        clock = restore(g, source).clock[:, np.minimum(np.arange(len(words)), 1)]
        prediction[name] = (timing, clock, low[ids], rx)
        stamp[name] = {
            "pins_fs_sha256": digest(timing),
            "clock_fs_sha256": digest(clock),
            "invalid_width": np.argwhere(timing[:n, :, 1] <= timing[:n, :, 0]).tolist(),
            "weak_reset_after": np.argwhere(low >= 0.1).tolist(),
        }
    return stamp, (ids, names, bits[ids], prediction)


def capture_events(t, v, roots, vdd, rx):
    """Keep the complete changing-pin sequence or reject the entire D pin."""
    result = {}
    bad = []
    for q in sorted({r[0] for r in rx}):
        pin = f"pin_xout{q}_d"
        expected = [(value, j) for bit, value, j, *_ in rx if bit == q]
        lo, mid, hi = [edges(t, v[pin], k * vdd) for k in (0.1, 0.5, 0.9)]

        def transitions(level):
            return sorted(
                (x, b)
                for b, key in enumerate(("fall_ps", "rise_ps"))
                for x in level[key]
            )

        seq = transitions(mid)
        if [b for _, b in seq] != [b for b, _ in expected]:
            bad.append(q)
            continue
        aligned = {}
        for (m, b), (_, j) in zip(seq, expected, strict=True):
            before, after = (lo, hi) if b else (hi, lo)
            key = "rise_ps" if b else "fall_ps"
            a = max((x for x in before[key] if x < m), default=None)
            z = min((x for x in after[key] if x > m), default=None)
            if a is None or z is None or z - a >= roots[1] - roots[0]:
                bad.append(q)
                break
            aligned[(q, b, j)] = [a - roots[j], z - roots[j]]
        else:
            result.update(aligned)
    return result, bad


def samples(meta, folder, ids, names, bits, n, rx):
    raw = folder / "trace.raw"
    result = load(folder / "results.json")
    if (
        sha256((folder / "run.sp").read_bytes()).hexdigest() != meta["deck_sha256"]
        or meta["deck_sha256"] != result["deck_sha256"]
        or payload_sha256(raw) != result["samples_sha256"]
    ):
        raise ValueError("wrong SPICE trace")
    src = meta["source"]
    t, v = read_raw(raw, src["stop_ps"])
    time = np.array(t)
    vdd = meta["supply_v"]

    def half(pin):
        return edges(t, v[pin], 0.5 * vdd)

    roots = np.array(half("clk")["rise_ps"])
    if not np.array_equal(
        roots, src["rise_ps"] + src["period_ps"] * np.arange(len(src["words"]))
    ):
        raise ValueError("different root edges")
    measured = np.full((*bits.shape, 2), np.nan)
    clocks = np.full((n, len(roots), 2), np.nan)
    residual = np.full(bits[:, :-1].shape, np.nan)
    bad = []
    weak = []
    peaks = {}
    weak_timing = []
    fast = {i: ids[0] for ids in meta.get("groups", []) for i in ids}
    for j, (lo, hi) in enumerate(names):
        if j < n:
            h = half(f"f{fast.get(j, j)}")
            for index, peak in enumerate(h["peak_v"]):
                if peak < 0.9 * vdd:
                    weak_timing.append([j, index, peak])
            if len(h["rise_ps"]) == len(h["fall_ps"]) == len(roots):
                clocks[j] = (
                    np.stack((h["rise_ps"], h["fall_ps"]), axis=1) - roots[:, None]
                )
        h = {pin: half(pin) for pin in (hi, lo)}
        for pin, p in h.items():
            peaks[pin] = min(p["peak_v"], default=None)
            for index, peak in enumerate(p["peak_v"]):
                if peak < 0.9 * vdd:
                    weak.append([pin, index, peak])
        try:
            seq = events((hi, lo), h)
        except ValueError:
            seq = []
        if [b for _, _, b in seq] != bits[j].tolist():
            bad.append([int(ids[j]), lo, hi, len(seq)])
            continue
        measured[j] = np.array([[a, a + w] for a, w, _ in seq]) - roots[:, None]
        both = np.maximum(v[lo], v[hi])
        for k, (a, w, _) in enumerate(seq[:-1]):
            start = time.searchsorted(a + w, side="right")
            end = time.searchsorted(seq[k + 1][0])
            residual[j, k] = both[start:end].min(initial=0.5 * vdd) / vdd
    d, incomplete = capture_events(t, v, roots, vdd, rx)
    return (
        measured,
        clocks,
        residual,
        peaks,
        d,
        {
            "samples_sha256": result["samples_sha256"],
            "errors": result["errors"],
            "verdict": result["verdict"],
            "bad_pairs": bad,
            "low_peaks": weak,
            "low_assists": weak_timing,
            "missing_assists": int(np.isnan(clocks[:, 0, 0]).sum()),
            "unmatched_d": incomplete,
            "choices": result.get("choices"),
            "launch": result.get("launch"),
        },
    )


def score(meta, folder, stamp, prepared, table):
    ids, names, bits, prediction = prepared
    n = stamp["driver_pairs"]
    data, clocks, low, peaks, d, quality = samples(
        meta, folder, ids, names, bits, n, prediction["routed"][3]
    )
    output = {"pin_plan_sha256": sha256(encode(stamp)).hexdigest(), "observed": quality}
    for key, (timing, clock, reset, rx) in prediction.items():
        row = {"assists": errors(clock - clocks)}
        row["d_errors"] = [
            stats(
                np.array(
                    [r[k + 3] - d[tuple(r[:3])][k] for r in rx if tuple(r[:3]) in d]
                )
            )
            for k in range(2)
        ]
        if rx:
            q, b, j, _, when = max(rx, key=lambda x: x[-1])
            row["last_settle"] = {
                "pin": q,
                "launch": j,
                "new_bit": b,
                "predicted_ps": round(when, 3),
                "observed_ps": round(d[(q, b, j)][1], 3) if (q, b, j) in d else None,
            }
        for family, sl in (("drivers", slice(n)), ("sinks", slice(n, None))):
            actual = data[sl]
            delta = timing[sl] - actual
            matched = np.isfinite(low[sl])
            mask = np.any(timing[sl, :, 1] <= timing[sl, :, 0], 1)
            missing = ~np.isfinite(actual[:, 0, 0])
            row[family] = {
                "edges": errors(delta),
                "pair_count_or_order": confusion(mask, missing),
                "joint_reset": confusion(
                    reset[sl][matched] >= 0.1, low[sl][matched] >= 0.1
                ),
                "n_rise": stats(delta[..., 0][bits[sl] == 0]),
                "t_rise": stats(delta[..., 0][bits[sl] != 0]),
            }
        output[key] = row
    # The compact CSV includes silent and unaligned rails, even with no residuals.
    dest = io.StringIO()
    writer = csv.writer(dest, lineterminator="\n")
    writer.writerow(
        [
            "pair",
            "pin",
            "bit",
            "expected",
            "aligned",
            "rise_mae_ps",
            "rise_max_ps",
            "fall_mae_ps",
            "fall_max_ps",
            "width_mae_ps",
            "width_max_ps",
            "peak_reset_fraction",
            "min_peak_v",
        ]
    )
    delta = prediction["routed"][0] - data
    for j, pair in enumerate(names):
        for bit, pin in enumerate(pair):
            mask = bits[j] == bit
            r = delta[j, mask, 0]
            f = delta[j, mask, 1]
            worst = (
                None if not np.isfinite(low[j]).all() else round(float(low[j].max()), 6)
            )
            writer.writerow(
                [
                    int(ids[j]),
                    pin,
                    bit,
                    int(mask.sum()),
                    int(np.isfinite(r).sum()),
                    *stats(r)[1:],
                    *stats(f)[1:],
                    *stats(f - r)[1:],
                    worst,
                    peaks[pin],
                ]
            )
    payload = dest.getvalue().encode()
    table.write_bytes(gzip.compress(payload, mtime=0))
    output["csv_sha256"] = sha256(payload).hexdigest()
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("graph", "calibration", "route", "target", "forecast", "plan"):
        p.add_argument(key, type=Path)
    p.add_argument("--score", type=Path)
    p.add_argument("--assist", type=Path)
    a = p.parse_args()
    torch.set_num_threads(1)
    g, cal, meta = map(load, (a.graph, a.calibration, a.target / "meta.json"))
    cal = retime(cal, meta)
    copper = annotate(a.graph, cal, a.route, meta)
    if a.assist:
        copper = assisted(g, copper, load(a.assist))
    stamp, prepared = plan(g, cal, copper, a.route, meta, load(a.forecast))
    if a.score is None:
        a.plan.write_bytes(encode(stamp) + b"\n")
    else:
        if stamp != load(a.plan):
            raise ValueError("different driver or sink forecast")
        actual = score(meta, a.target, stamp, prepared, a.score.with_suffix(".csv.gz"))
        a.score.write_bytes(encode(actual) + b"\n")


if __name__ == "__main__":
    main()
