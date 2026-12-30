"""Regenerate the all-word bounds, counterexamples and hypothetical pulse extensions."""

import json
import sys

from .cases import hashes, inputs, load
from .solver import bound
from .witness import WORDS, trial


CORNERS = ("tt", "ff", "ss")
TARGET = {"tt": 300000, "ff": 200000, "ss": 450000}
FAST = {"tt": "cadence", "ff": "cadence", "ss": "fanout/1.15/2450"}
PERIOD = {"tt": 800, "ff": 550, "ss": 2450}


def settings():
    for corner in CORNERS:
        for name in ("add2", "dot4", "tile"):
            for profile in ("short", "tapered"):
                yield name, corner, profile
            if name != "add2":
                for profile in ("fanout", "fanout/1.15", FAST[corner]):
                    yield name, corner, profile
        yield "tile", corner, "regular/1.15"
        yield "tile", corner, f"fanout/1.35/{PERIOD[corner]}"
    yield "tile", "ss", "cadence"


def budgets(name, corner, profile):
    yield 0, 0, False
    if name == "add2" or profile in ("short", "tapered"):
        if name == "add2":
            yield 50000, 50000, False
        return
    if profile in ("fanout/1.15", FAST[corner]):
        yield 5000, 5000, False
        yield 10000, 10000, False
        if name == "tile":
            yield 10000, 10000, True
            yield 20000, 20000, False
            yield 50000, 5000, False
            yield 0, 50000, False
            yield 50000, 50000, False
            yield 50000, 50000, True
    if name == "tile":
        yield 50000, 0, False


def summarize(row):
    return {k: v for k, v in row.items()
            if k not in ("name", "depth", "corner", "period_ps", "cycles", "gates", "wires", "needed_ppm")}


def record(name, corner, profile):
    case = load(name, corner, profile)
    detailed = name == "tile" and profile in ("fanout/1.15", FAST[corner])
    result = dict(name=name, profile=profile, corner=corner, sha256=hashes(case),
                  depth=case.graph["depth"], period_ps=case.chain["period_ps"],
                  tx_period_ps=case.source.get("tx_period_ps"), cycles=case.cycles, bounds=[])
    for data, timing, grouped in budgets(name, corner, profile):
        targets = detailed and (data, timing) in ((50000, 0), (50000, 5000), (20000, 20000))
        check = bound(**inputs(case), data_ppm=data, timing_ppm=timing, grouped=grouped, trace=targets)
        result["bounds"].append(summarize(check))
        if targets:
            result.setdefault("width_targets", []).append(dict(data_ppm=data, timing_ppm=timing,
                                                               driver_ppm=check["needed_ppm"]))
    if name == "tile" and profile.startswith(("fanout/1.", "cadence")):
        result["witness"] = [trial(case, p) for p in (0, 40000, 50000)]
    if detailed:
        tests = [(50000, 0, pct * 10000) for pct in (10, 20, 30, 40, 45)]
        tests.extend((d, t, TARGET[corner]) for d, t in
                     ((50000, 5000), (50000, 10000), (20000, 20000), (50000, 50000)))
        result["hypothetical_widths"] = [
            summarize(bound(**inputs(case), data_ppm=d, timing_ppm=t,
                            extend_ppm={"sbuf": w, "sxor": w})) for d, t, w in tests]
    return result


def generate():
    cases = []
    drivers = set()
    for config in settings():
        case = record(*config)
        cases.append(case)
        for plan in case.get("width_targets", ()):
            drivers.update(plan["driver_ppm"])
        print(*config, file=sys.stderr, flush=True)
    for case in cases:
        if "width_targets" not in case:
            continue
        corner = case["corner"]
        experiment = load("tile", corner, case["profile"])
        sizes = dict.fromkeys(sorted(drivers), TARGET[corner])
        case["selective"] = []
        for d, t in ((50000, 0), (50000, 5000), (20000, 20000)):
            run = summarize(bound(**inputs(experiment), data_ppm=d, timing_ppm=t, extend_ppm=sizes))
            del run["extend_ppm"]
            case["selective"].append(run)
    return dict(witness_words=list(WORDS), drivers=sorted(drivers), extension_ppm=TARGET, cases=cases)


if __name__ == "__main__":
    print(json.dumps(generate(), indent=2, allow_nan=False))
