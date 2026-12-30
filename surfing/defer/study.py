"""Compare repeated launches for the dot product, tile, late residual and CPU source."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
from random import Random
import subprocess
import tempfile

from surfing.lower import compile_region
from surfing.lower.examples import dot
from surfing.lower.launch import sites
from . import schedule
from .emit import prove
from .events import replay
from .example import compile_dot, HERE, TRIAL

EDA = HERE.parents[1]
ARRAY = EDA.parent/"wave-array/rtl"


def arithmetic(top):
    files = [ARRAY/"dot4.sv"]
    if top == "tiled":
        files.append(ARRAY/"tiled.sv")
    with tempfile.TemporaryDirectory() as temp:
        return compile_region(EDA/f"frontend/{top}.json", files, mapper="arithmetic",
                              scheduler="relay", duplicate=True, report=Path(temp)/"mapping.json")


def tile(word):
    rows = [word >> offset & 65535 for offset in (0, 16)]
    cols = [word >> offset & 65535 for offset in (32, 48)]
    return sum(dot(a | b << 16) << (10*(2*r+c))
               for r, a in enumerate(rows) for c, b in enumerate(cols))


def sample(g, timing, words, expected, **options):
    plan = schedule(g, timing)
    prove(g, plan)
    wave = replay(g, plan, words, expected=expected, **options)
    result = {k: v for k, v in plan.items() if k not in {"levels", "timing", "banks"}}
    return dict(result, period_ps=timing.period_ps, width_ps=timing.width_ps,
                depth=g["depth"], before=len(g["nodes"]), baseline_sites=sites(g), **wave)


def corpus(width):
    rng = Random(0x44524654)
    full = (1 << width)-1
    words = [0, full, full, 0]
    while len(words) < 256:
        words.append(words[-1] if len(words) % 11 == 0 else rng.getrandbits(width))
    return words


def stress_rf(g):
    # The PC can advance at 35 ns relative to launch. The earliest trial RF
    # window opens at 26.8 ns. The next instruction arrives after the PC edge.
    if g["name"] != "rv32_cut_full" or len(g["launch"]) != 1054:
        raise ValueError("supply the full CPU primary graph")
    stable = [35000]*30 + [38500]*32 + [26800]*992
    timing = replace(TRIAL, period_ps=40000, width_ps=1400, guard_ps=100, stable_ps=stable)
    words = [i | 0x00108093 << 30 | i << 62 for i in range(32)]  # addi x1,x1,1
    writes = {i: [(26800, 0xffffffff << 62), (35000, (1 << 30)-1)] for i in range(32)}

    def expected(word):
        old = word >> 62
        return old+1 | 1 << 30 | (old+1) << 61 | old << 93 | 1 << 125

    result = sample(g, timing, words, expected, writes=writes)
    # A premature update after the original 1,400 ps pulse can still corrupt
    # a delayed transmitter. Reject it even on a repeated input word.
    try:
        replay(g, schedule(g, timing), words[:1], writes={0: [(1550, 0xffffffff << 62)]})
    except ValueError as error:
        if "overwritten too soon" not in str(error):
            raise
        result["early_write_rejected"] = True
    else:
        raise ValueError("missed early RF update")
    return result


def study(cpu=None):
    rows = {}
    for name, reference in (("dot4", dot), ("tiled", tile)):
        g = arithmetic(name)
        rows[name] = sample(g, TRIAL, corpus(len(g["launch"])), reference)
    g = compile_dot()
    for period in (720, 1400):
        timing = replace(TRIAL, period_ps=period, stable_ps=period-40)
        plan = schedule(g, timing)
        arrivals = [max(0, timing.pitch_ps*d-40) for d in plan["levels"]]
        rows[f"bias{period}"] = sample(g, timing, corpus(48),
            lambda w: dot(w & 0xffffffff)+(w >> 32), arrivals=arrivals)
    if cpu:
        rows["rf"] = stress_rf(json.loads(cpu.read_bytes()))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", type=Path, help="also check a full state-cut primary graph")
    parser.add_argument("--check", action="store_true", help="compare selected rows with results.json")
    args = parser.parse_args()
    try:
        results = study(args.cpu)
        if args.check:
            reference = json.loads((HERE/"results.json").read_bytes())
            if any(reference.get(k) != v for k, v in results.items()):
                raise ValueError("study changed")
        print(json.dumps(results, indent=2, sort_keys=True))
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
