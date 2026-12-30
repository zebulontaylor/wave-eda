"""Enclose absolute leaf arrivals or track a shared pulse spine one hop at a time."""

from math import isfinite
from typing import NamedTuple

from ..operating import schedule
from ..variation.network import mapper
from .transfer import Box, UNIT, ceil, fixed, floor


class Stage(NamedTuple):
    hop: tuple
    leaf: tuple
    origin: tuple
    prev_span: int

    @property
    def span(self):
        return self.origin[1] - self.origin[0]

    def absolute(self, box):
        lo, hi = self.origin
        return Box(box.early+lo, box.late+hi, box.narrow, box.wide,
                   box.fall_lo+lo, box.fall_hi+hi)


def gains(ppm):
    if type(ppm) is not int or not 0 <= ppm < UNIT:
        raise ValueError("expected a nonnegative derate in ppm below 1000000")
    return UNIT - ppm, UNIT + ppm


def extent(values, gain):
    return floor(min(values), gain[0]), ceil(max(values), gain[1])


def loaded(graph, chain, io, data, timing, grouped):
    """Use all measured rows. Cover the repeated final row and arbitrary row pairs."""
    schedule(graph, chain, io, [0, 0])
    if "launch_peak_vdd" in chain:
        peaks = chain["launch_peak_vdd"]
        if len(peaks) != len(chain["root_ps"]) or any(not isfinite(v) or v < .9 for v in peaks):
            raise ValueError("invalid loaded launch peak")
    if grouped:
        # Each dot must fit on one spine from its first logic cell to its receivers.
        banks = mapper()(graph, by_output=True)
        limit = 256 if graph["name"] == "tile" else 64
        if any(len(b) > limit for b in banks[1:]):
            raise ValueError("logic bank exceeds available slots")

    period = fixed(chain["period_ps"])
    gap = period
    taps, leaves = [], []
    for group, bank in (("pulses", taps), ("leaves", leaves)):
        for j in range(graph["depth"] + 1):
            rows = [(fixed(r["rise_ps"][j]) - fixed(t), fixed(r["width_ps"][j]))
                    for t, r in zip(chain["root_ps"], chain[group], strict=True)]
            rises, widths = zip(*rows)
            if min(rises) < 0:
                raise ValueError("pulse precedes root")
            lo, hi = extent(rises, timing)
            gap = min(gap, period + lo - hi - ceil(max(widths), timing[1]))
            bank.append(rises)

    stages = []
    previous = (0, 0)
    for j in range(1, len(taps)):
        if grouped:
            # The transmitter can be on a different spine. Tap 1 therefore
            # starts at the root, independent of the transmitter arrival.
            base = taps[j-1] if j > 1 else [0] * len(taps[j])
            hops = [x-y for x, y in zip(taps[j], base)]
            if min(hops) <= 0:
                raise ValueError("nonpositive spine hop")
            hop = extent(hops, timing)
            leaf = extent([x-y for x, y in zip(leaves[j], taps[j])], timing)
            origin = extent(taps[j], timing)
        else:
            hop = origin = (0, 0)
            leaf = extent(leaves[j], timing)
        stages.append(Stage(hop, leaf, origin, previous[1] - previous[0]))
        previous = origin

    # Transmitter delay tracks data. The high time tracks the launch pulse.
    delay = io.get("tx_delay_range_ps", [io["tx_delay_ps"]])
    width = io.get("tx_width_range_ps", [io["tx_width_ps"]])
    a, b = extent(list(map(fixed, delay)), data)
    narrow, wide = extent(list(map(fixed, width)), timing)
    if a < 0 or narrow <= 0:
        raise ValueError("invalid TX envelope")
    start, end = extent(leaves[0], timing)
    lo, hi = start + a, end + b
    return period, Box(lo, hi, narrow, wide, lo+narrow, hi+wide), stages, gap
