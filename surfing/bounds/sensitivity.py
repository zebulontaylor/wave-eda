"""Move assist rises after tap two, keeping the measured pulse shapes and fitted curves."""

from copy import deepcopy
import json
from statistics import median

from .cases import hashes, inputs, load
from .solver import bound
from .witness import trial


def hop_ps(chain):
    taps = chain["pulses"][0]["rise_ps"]
    return round(median(y-x for x, y in zip(taps[3:], taps[4:])), 3)


def shifted(case, percent, offset_ps=0):
    """Offset every logic tap, then stretch the hops beyond tap two."""
    out = deepcopy(case)
    for tap, leaf in zip(out.chain["pulses"], out.chain["leaves"], strict=True):
        rise = tap["rise_ps"]
        anchor = rise[2]
        for j in range(1, len(rise)):
            dt = offset_ps
            if j > 2:
                dt += (rise[j] - anchor) * (percent - 100) / 100
            rise[j] = round(rise[j] + dt, 6)
            leaf["rise_ps"][j] = round(leaf["rise_ps"][j] + dt, 6)
    return out


def sweep(corner):
    base = load("tile", corner, "fanout/1.15")
    settings = [(pct, 0) for pct in (85, 88, 91, 94, 97, 100, 103)]
    if corner == "ss":
        settings.extend((pct, 0) for pct in (106, 109, 112, 115))
    # One additional quarter-hop displacement tests sensitivity to initial phase.
    quarter = round(hop_ps(base.chain) / 4)
    factors = (100, 105, 110) if corner == "ss" else (90, 95, 100)
    settings.extend((pct, off) for pct in factors for off in (-quarter, quarter))
    rows = []
    for pct, off in settings:
        case = shifted(base, pct, off)
        check = bound(**inputs(case), data_ppm=50000)
        stress = trial(case, 50000)
        row = dict(hop_percent=pct, offset_ps=off, hop_ps=hop_ps(case.chain),
                   inconclusive=check["inconclusive"], margins_ps=check["margins_ps"],
                   witness_1649_ps=stress["margin_ps"], first_failure=stress["first_failure"],
                   outside_table=stress["outside_table"])
        rows.append(row)
    best = max(rows, key=lambda r: r["margins_ps"]["overlap"])
    case = shifted(base, best["hop_percent"], best["offset_ps"])
    both = bound(**inputs(case), data_ppm=50000, timing_ppm=50000)
    best["with_timing_50000_ppm"] = dict(inconclusive=both["inconclusive"],
                                         margins_ps=both["margins_ps"],
                                         witness=trial(case, 50000, 50000))
    return dict(base_sha256=hashes(base), rows=rows)


if __name__ == "__main__":
    print(json.dumps({c: sweep(c) for c in ("tt", "ff", "ss")}, indent=2, allow_nan=False))
