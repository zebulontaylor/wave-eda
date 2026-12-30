"""Solve launch, capture and wave separation for every pipeline depth."""

import argparse
import hashlib
import json

from variation import bounds as b
from variation.pareto.extract import HERE, STRESS, winner

TAGS = tuple(n[:2] for n in b.CORNERS)
LAUNCH = ("launch_setup", "launch_hold")
INPUT = ("input_setup", "input_hold")


def ceil_div(n, d):
    return -(-n // d)


def ps(fs):
    return fs / 1000 if fs % 1000 else fs // 1000


def requirements(point, ppm, bank=True):
    """Lower bounds in fs before the period, jitter, phase and pulse terms."""
    if ppm not in (0, STRESS):
        raise ValueError("the saved extrema apply only to 0 and 50000 ppm")
    skew = 20000 if ppm else 0
    shift = ceil_div(ppm * point["bank_offset_fs"], b.PPM) if bank else 0
    result = {}
    for kind, group in point["rows"].items():
        cost = 0 if kind == "pulse" else skew
        if kind in ("setup", "hold", *LAUNCH) or kind.startswith("first_"):
            cost += shift
        if kind in INPUT and bank:
            cost += ceil_div(ppm * point["input_offset_fs"], b.PPM)
        row = winner(group, ppm)
        loss = ppm * (row["early_fs"] + row["late_fs"])
        # A pending branch must survive strictly. Launch slacks round
        # down to integer fs before the strict comparison.
        penalty = ceil_div(loss + int(kind == "directional"), b.PPM) + int(kind in LAUNCH + INPUT)
        result[kind] = cost + penalty - row["offset_fs"]
    return result


def constraints(need, k, free, slab):
    """Return lower and upper phase lines plus inequalities a*T+c >= 0."""
    # For (slab-1)*1000 < T <= slab*1000 both drift roundings are constant.
    d, h = 1000 * (5 + slab), 1000 * (5 + ceil_div(slab, 2))
    lower = [(-500, 0, "phase")] if free else [(0, 0, "")]
    upper = [(500, -1, "phase")] if free else [(0, 0, "")]
    limits = []
    for key, value in need.items():
        if key == "setup":
            lower.append((-1000 * k, value + k * d, key))
        elif key == "hold":
            upper.append((-1000 * (k - 1), -value - (k - 1) * d, key))
        elif key == "launch_setup":
            upper.append((500, -h - d - value, key))
        elif key == "launch_hold":
            lower.append((-500, value + h, key))
        elif key in INPUT:
            limits.append((500, -value - h - (d if key == "input_setup" else 0), key))
        elif key == "pulse":
            limits.append((1000, -value - 2 * h, key))
        elif key.endswith("_hold"):
            limits.append((0, -value, key))
        else:
            limits.append((1000, -value - d, key))
    return lower, upper, limits


def bounds(need, k, free, slab):
    """Intersect all launch, capture, phase and separation half-spaces."""
    lower, upper, limits = constraints(need, k, free, slab)
    for a, c, name in lower:
        for p, q, tag in upper:
            if not free and name and tag:
                continue
            limits.append((p - a, q - c, "+".join(filter(None, (name, tag)))))
    low, high = (1, "period"), (10**9, "")
    for a, c, kind in limits:
        if a > 0:
            low = max(low, (ceil_div(-c, a), kind))
        elif a < 0:
            high = min(high, (c // -a, kind))
        elif c < 0:
            return low, (0, kind)
    return low, high


def floors(point, ppm):
    """Minimum whole-ps period imposed by each zero-phase, K-independent check."""
    need = requirements(point, ppm)
    result = {}
    for key, value in need.items():
        if key in ("setup", "hold", "first_hold", "rest_hold"):
            continue
        # The drift ceiling changes at most once per 1000 ps.
        slab = 1
        while True:
            (lo, _), _ = bounds({key: value}, 1, False, slab)
            if lo <= 1000 * slab:
                result[key] = max(1000 * (slab - 1) + 1, lo)
                break
            slab = ceil_div(lo, 1000)
    return result


def bands(need, k, free):
    """List closed integer-ps intervals. None for the last high means unbounded."""
    # For k>=2, hold and phi >= -T/2 force (k-1.5)*T <= -need_hold.
    # At k=1 and T>=4*max(abs(need))+4 ns, phi=0 works whenever
    # hold allows it. Free phase may use -T/4 even for positive need_hold.
    if k > 1:
        stop = max(1, -2 * need["hold"] // (1000 * (2*k - 3)))
    else:
        stop = 4 * (1000 + ceil_div(max(map(abs, need.values())), 1000))
    intervals, conflict = [], None
    for slab in range(1, ceil_div(stop, 1000) + 1):
        (lo, cause), (hi, cap) = bounds(need, k, free, slab)
        start, end = 1000 * (slab - 1) + 1, 1000 * slab
        left, right = max(lo, start), min(hi, end)
        if left > right:
            candidate = (left - right, cause, cap, lo, hi, slab)
            if conflict is None or candidate < conflict:
                conflict = candidate
        elif intervals and intervals[-1][1] + 1 == left:
            intervals[-1][1] = right
        else:
            intervals.append([left, right])
    if k == 1 and intervals:
        if intervals[-1][1] < stop:
            raise ValueError("one-cycle period unexpectedly bounded")
        intervals[-1][1] = None
    return intervals, conflict


def grid(intervals, step):
    if step not in (1, 100):
        raise ValueError("expected 1 or 100 ps")
    out = []
    for low, high in intervals:
        if step == 100:
            low = max(100, step * ceil_div(low, step))
            high = min(25600, step * ((high or 25600) // step))
        if high is None or low <= high:
            if out and out[-1][1] + step >= low:
                out[-1][1] = high
            else:
                out.append([low, high])
    return out


def phase(need, k, free, t):
    lower, upper, limits = constraints(need, k, free, ceil_div(t, 1000))
    lo = max(a*t+c for a, c, _ in lower)
    hi = min(a*t+c for a, c, _ in upper)
    mid = (lo + hi) // 2
    margins = {name: a*t+c for a, c, name in limits}
    margins.update({name: mid-a*t-c for a, c, name in lower if name not in ("", "phase")})
    margins.update({name: a*t+c-mid for a, c, name in upper if name not in ("", "phase")})
    if lo > hi or min(margins.values()) < 0:
        raise ValueError("selected period violates a timing check")
    return mid, margins


def row(need, k, free, step, trial, results, point):
    intervals, conflict = results
    record = dict(trial, grid_ps=step, phase_mode="free" if free else "fixed")
    feasible = grid(intervals, step)
    if not feasible:
        if intervals:
            reason = "grid"
        else:
            _, low, high, *_ = conflict
            reason = low + ">" + high
        return dict(record, period_ps=None, max_period_ps=None, capture_phase_ps=None,
                    latency_ps=None, waves=None, reason=reason, slack_fs=None)
    t = feasible[0][0]
    phi, margins = phase(need, k, free, t)
    key = min(margins, key=lambda name: (margins[name], name))
    node = winner(point["rows"][key], trial["guard_ppm"])["node"]
    latency = trial["k"] * t * 1000 + phi
    (_, reason), _ = bounds(need, k, free, ceil_div(t, 1000))
    if len(feasible) > 1:
        record["intervals_ps"] = feasible
    return dict(record, period_ps=t, max_period_ps=feasible[-1][1], capture_phase_ps=ps(phi),
                latency_ps=ps(latency), waves=ceil_div(latency, t*1000), reason=reason,
                slack_fs=margins[key], limiter=key, node=node)


def k_bound(need):
    """An upper bound even with arbitrary centered phase and zero jitter."""
    floor = max(1, need["setup"] + need["hold"], need["internal"],
                need["directional"], need["pulse"])
    return max(1, (3*floor - 2*need["hold"]) // (2*floor))


def rows_for(design, layout, tag, ppm):
    point = layout["corners"][tag]
    need = requirements(point, ppm)
    wave = layout["family"] == "wave"
    depth = layout["register_depth"]
    for k in (range(1, max(8, k_bound(need))+1) if wave else [1]):
        trial = dict(design=design, family=layout["family"], register_depth=depth, k=k if wave else depth,
                     corner=tag, guard_ppm=ppm, evidence="routed_sta")
        for free in ([False, True] if wave else [False]):
            results = bands(need, k, free)
            for step in (1, 100):
                yield row(need, k, free, step, trial, results, point)


def common(rows):
    """Require one layout and K at all anchors. Allow independent clock settings."""
    grouped = {}
    for row in rows:
        if row["period_ps"] is None:
            continue
        key = (row["design"], row["k"], row["guard_ppm"], row["grid_ps"], row["phase_mode"])
        grouped.setdefault(key, {})[row["corner"]] = row["period_ps"]
    return [dict(design=name, k=k, guard_ppm=ppm, grid_ps=step, phase_mode=mode, periods_ps=periods)
            for (name, k, ppm, step, mode), periods in grouped.items() if set(periods) == set(TAGS)]


def compute(data):
    layouts, rows = {}, []
    for design, layout in data.items():
        layouts[design] = {k: v for k, v in layout.items() if k not in ("sha256", "corners")}
        layouts[design]["netlist_sha256"] = layout["sha256"]["routed.v"]
        for tag in TAGS:
            for ppm in (0, STRESS):
                rows.extend(rows_for(design, layout, tag, ppm))
    return dict(layouts=layouts, rows=rows, common=common(rows))


def compact(result):
    """Bind every failed case to the archive without thousands of repeated null rows."""
    rows = result["rows"]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    return dict(layouts=result["layouts"], common=result["common"], inputs_sha256=b.digest(HERE / "inputs.json"),
                total=len(rows), all_rows_sha256=digest,
                rows=[r for r in rows if r["period_ps"] is not None])


def check():
    result = compute(b.read(HERE / "inputs.json"))
    if b.read(HERE / "results.json") != compact(result):
        raise ValueError("fixed-layout depth sweep changed")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        result = check()
    else:
        result = compute(b.read(HERE / "inputs.json"))
        text = json.dumps(compact(result), separators=(",", ":")).replace('{"design":', '\n{"design":')
        (HERE / "results.json").write_text(text + "\n")
    print(len(result["layouts"]), "layouts,", len(result["rows"]), "depth and phase results")


if __name__ == "__main__":
    main()
