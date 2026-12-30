"""Keep sampled rail trajectories for the critical low intervals of short TX2 bursts."""

import json
from argparse import ArgumentParser
from bisect import bisect_left, bisect_right
from pathlib import Path

from ..predict import load
from .forecast import HERE
from .probe import WORK
from .signals import edges, events, payload_sha256, read_raw

CASES = (
    "tile650_extremes",
    "tile680_extremes",
    "tile650_neighbor",
    "guide640_extremes",
    "guide660_extremes",
)


def extract(case, folder):
    plan = load(HERE / f"{case}_plan.json")
    observed = load(HERE / f"{case}_observed.json")
    raw = folder / "trace.raw"
    report = load(folder / "results.json")
    if (
        payload_sha256(raw) != observed["samples_sha256"]
        or report["deck_sha256"] != plan["deck_sha256"]
    ):
        raise ValueError("different trace")
    src = report["source"]
    t, v = read_raw(raw, src["stop_ps"])
    power = report["supply_v"]
    actual = observed["worst_reset"]
    selected = {(int(actual["pin"][1:]), actual["pulse_index"])}
    if "contexts" in plan:
        primary = plan["reset"]
        critical = plan["contexts"]["reset"]
        selected.add((primary["gate"], primary["pulse_index"]))
        selected.add((critical["gate"], critical["burst_index"]))
    if case in ("guide640_extremes", "guide660_extremes"):
        selected.update(((331, 7), (331, 8)))
    rows = {}
    for i, j in sorted(selected):
        rails = [f"t{i}", f"n{i}"]
        seq = events(rails, {p: edges(t, v[p], power / 2) for p in rails})
        left = sum(seq[j - 1][:2])
        right = seq[j][0]
        before, after = (f"{'nt'[seq[m][2]]}{i}" for m in (j - 1, j))
        samples = [
            [round(t[k] - left, 5), round(v[rails[1]][k], 7), round(v[rails[0]][k], 7)]
            for k in range(bisect_right(t, left), bisect_left(t, right))
        ]
        k = min(range(len(samples)), key=lambda n: max(samples[n][1:]))
        key = f"{i}_{j}"
        rows[key] = {
            "before": before,
            "after": after,
            "index": j,
            "start_ps": round(left, 5),
            "gap_ps": round(right - left, 5),
            "trough_sample": k,
            "trough_v": round(max(samples[k][1:]), 5),
            "time_ps_n_v_t_v": samples,
        }
    if (
        rows[f"{actual['pin'][1:]}_{actual['pulse_index']}"]["trough_v"]
        != actual["volts"]
    ):
        raise ValueError("reset minimum mismatch")
    return {
        "samples_sha256": observed["samples_sha256"],
        "period_ps": src["period_ps"],
        "rows": rows,
    }


def chart():
    panels = [
        ("tile650_extremes", "574_5", "650 ps · Predicted worst reset"),
        ("tile650_extremes", "332_4", "650 ps · Actual worst reset"),
        ("tile680_extremes", "574_8", "680 ps · End of nine-word stress"),
        ("tile650_neighbor", "574_5", "650 ps · Same four final words"),
    ]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 704" role="img" aria-labelledby="title">',
        '<title id="title">Joint return to zero on the routed TX2 tile</title>',
        '<rect width="1120" height="704" fill="white"/>',
        '<g font-family="DejaVu Sans, sans-serif" fill="#14283f">',
    ]

    def label(x, y, body, size=14, extra=""):
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" {extra}>{body}</text>')

    label(
        28, 36, "Do both rails reset before the next pulse?", 24, 'font-weight="bold"'
    )
    label(
        28,
        62,
        "The highlighted sample minimizes the larger voltage. Both rails must drop below 180 mV.",
        15,
    )
    for x, color, name in ((850, "#1168af", "n rail"), (970, "#c35200", "t rail")):
        svg.append(f'<path d="M{x} 33h30" stroke="{color}" stroke-width="3"/>')
        label(x + 38, 38, name)
    for n, (case, key, title) in enumerate(panels):
        data = load(HERE / f"{case}_pulses.json")["rows"][key]
        x = 72 + (n % 2) * 548
        y = 150 + (n // 2) * 278
        label(x - 40, y - 45, title, 17, 'font-weight="bold"')
        label(
            x - 40,
            y - 21,
            f"{data['before']} → {data['after']} at launch {data['index']}",
        )
        residual = data["trough_v"]
        color = "#a1321c" if residual >= 0.18 else "#136556"
        label(
            x + 448,
            y - 21,
            f"{residual * 1000:.2f} mV",
            15,
            f'text-anchor="end" fill="{color}" font-weight="bold"',
        )
        for voltage in (0, 0.18, 0.45, 0.9):
            h = y + 171 - 180 * voltage
            line = "#136556" if voltage == 0.18 else "#d7e0e9"
            svg.append(
                f'<path d="M{x} {h:.1f}h450" stroke="{line}" stroke-dasharray="5,3"/>'
            )
            label(x - 8, h + 4, str(int(voltage * 1000)), 12, 'text-anchor="end"')
        for ps in (0, 50, 100, 150, 200, 250):
            label(x + ps * 1.8, y + 195, str(ps), 12, 'text-anchor="middle"')
        for column, stroke in ((1, "#1168af"), (2, "#c35200")):
            path = " ".join(
                f"{x + row[0] * 1.8:.2f},{y + 171 - 180 * row[column]:.2f}"
                for row in data["time_ps_n_v_t_v"]
            )
            svg.append(
                f'<polyline points="{path}" fill="none" stroke="{stroke}" stroke-width="2.5"/>'
            )
        t = data["time_ps_n_v_t_v"][data["trough_sample"]][0]
        svg.append(
            f'<circle cx="{x + t * 1.8:.2f}" cy="{y + 171 - 180 * residual:.2f}" r="5" stroke="#14283f" stroke-width="2.5" fill="white"/>'
        )
    label(
        560,
        668,
        "Time after the previous 50% falling edge (ps) · Vertical scales in mV",
        15,
        'text-anchor="middle"',
    )
    label(
        560,
        691,
        "Coupled SPICE · TT · 1.8 V · 25 °C · Sampled between adjacent half-supply crossings",
        13,
        'text-anchor="middle"',
    )
    return "\n".join([*svg, "</g></svg>", ""])


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--extract", nargs="+", choices=CASES)
    action.add_argument("--chart", action="store_true")
    p.add_argument("--root", type=Path, default=WORK)
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    if args.extract:
        for name in args.extract:
            path = HERE / f"{name}_pulses.json"
            samples = extract(name, args.root / name)
            if args.save:
                path.write_text(
                    json.dumps(samples, allow_nan=False, separators=(",", ":")) + "\n"
                )
            elif samples != load(path):
                raise ValueError("changed pulse samples")
    else:
        path = HERE / "reset.svg"
        if args.save:
            path.write_text(chart())
        elif chart() != path.read_text():
            raise ValueError("changed pulse chart")
