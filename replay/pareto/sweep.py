"""Sample and refine the empirical integer-ps edges for two 10,000-word bursts."""

import argparse
from pathlib import Path

from .workload import CAPACITY, Tile, load_json, save


LABELS = ("bench", "holdout")
KEYS = ("sample_errors", "aperture_errors", "setup_min_fs", "hold_min_fs")


def outcomes(row):
    return tuple((r["sample_errors"] == 0, r["aperture_errors"] == r["sample_errors"] == 0)
                 for r in (row[name] for name in LABELS))


def refine(rows):
    """Bisect only sampled status changes, without inferring the skipped points."""
    ordered = sorted(rows)
    return [(a+b)//2 for a, b in zip(ordered, ordered[1:])
            if b > a+1 and outcomes(rows[a]) != outcomes(rows[b])]


def sweep(tile, center, periods, path, resume=False):
    step = max(1, round(center / 100))
    initial = {center-1, center+1, *periods, tile.directional["min_period_ps"],
               tile.window["min_period_ps"], tile.window["max_period_ps"]}
    initial.update(center+i*step for i in range(-5, 7))
    rows = {}
    report = dict(tile.metadata(), capacity=CAPACITY, center_ps=center, backend="cuda",
                  periods_ps=rows)
    if resume and path.exists():
        prior = load_json(path)
        cached = prior.pop("periods_ps")
        if dict(prior, periods_ps={}) != report:
            raise ValueError("Cannot resume from a different route, stream or timing configuration")
        rows.update((int(k), v) for k, v in cached.items())
    todo = sorted(initial - rows.keys(), key=lambda t: (abs(t-center), t))
    while True:
        for t in todo:
            try:
                traces, stats = tile.simulate(t, LABELS)
            except OverflowError as error:
                report["overflow_error"] = dict(period_ps=t, message=str(error))
                save(path, report)
                raise
            row = rows[t] = {"overflow": stats["overflow"]}
            for label in LABELS:
                score = tile.score(t, traces[label], label)
                row[label] = {key: score[key] for key in KEYS}
                for check in ("sample", "aperture"):
                    event = score.get(f"first_{check}_error")
                    if event:
                        row[label][f"first_{check}"] = [event["launch"], event["pin"]]
            print(tile.name, t, *(f"{label}: {row[label]['sample_errors']}/{row[label]['aperture_errors']}"
                                   for label in LABELS), flush=True)
            save(path, report)
        todo = refine(rows)
        if not todo:
            break
    report["periods_ps"] = dict(sorted(rows.items()))
    save(path, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("center", type=int, help="zero-phase candidate period in ps")
    parser.add_argument("--corner", default="tt", choices=("tt", "ff", "ss"))
    parser.add_argument("--include", type=int, nargs="+", default=[])
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--drive-launch", action="store_true")
    args = parser.parse_args()
    tile = Tile(args.trial, args.corner)
    if args.drive_launch:
        tile.drive_launch = True
    sweep(tile, args.center, args.include, args.output, args.resume)
