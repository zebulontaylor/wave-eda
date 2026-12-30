"""Select the first capture age and replace private receiver padding."""

from copy import deepcopy
from itertools import groupby
from pathlib import Path

from balance.physical import PREFIX
from balance.robust.search import separate
from calibration.divider import error
from .estimate import select

PHYSICAL = Path(__file__).resolve().parents[3] / "wave-physical"
TRIALS = PHYSICAL / "build/trials"
BASE = TRIALS / "tile_compact/tiledcompact_wave"
TOP = "tiledcompact_pipe"


def choose(data, seed, period=1680):
    rows = data["rows"]
    keep, _ = separate(seed, set(rows))
    ages = [1 if i % 10 == 0 else 2 if i % 10 <= 4 else 3 for i in range(40)]
    delta = error(period, 5, 1000)
    for (sink, row), age in zip(rows.items(), ages, strict=True):
        chain = select(row, data["floor"], age, period - delta, period + delta)
        for cell, group in groupby(chain):
            keep.append(dict(sink=sink, cell=PREFIX + cell, count=len(list(group))))
    return dict(seed, edits=keep), ages


def feedback(plan, pins, widen_hold=False):
    """Replace private tails after measuring the first layout's TT pin arrivals."""
    edits = deepcopy(plan["edits"])
    for index, pin in enumerate(pins):
        dot, bit = divmod(index, 10)
        if bit <= 4:
            if bit in (1, 2, 3):
                last = next(e for e in reversed(edits) if e.get("sink") == pin)
                if last["cell"] == PREFIX + "buf_1":
                    last["count"] += 1
                else:
                    edits.append(dict(sink=pin, cell=PREFIX + "buf_1", count=1))
            continue
        edits = [e for e in edits if e.get("sink") != pin]
        # Short stages on the final carry bits avoid the pending-pulse
        # violations seen on the second dot's long delay cells.
        count = {5: 6, 6: 15, 7: 12, 8: 9 + (dot >= 2), 9: 9 + (dot >= 2)}[bit]
        # These fast paths limit the previous layout to just 1693 ps.
        if widen_hold and index in (26, 27, 37):
            count += 1
        cell = "clkdlybuf4s25_1" if bit == 5 else "buf_1"
        edits.append(dict(sink=pin, cell=PREFIX + cell, count=count))
    return dict(plan, edits=edits)
