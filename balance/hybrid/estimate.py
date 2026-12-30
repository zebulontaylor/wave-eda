"""Price non-inverting receiver chains and bound the pending transitions at their inputs."""

from balance.mixed import SITES
from balance.robust.search import STAGES as RECEIVER_STAGES

STAGES = {**RECEIVER_STAGES, "clkdlybuf4s15_1": ((170, 170), (110, 112), (590, 605))}
LIMITS = dict(buf_1=12, clkdlybuf4s25_1=5, clkdlybuf4s50_1=4, dlygate4sd3_1=7,
              clkdlybuf4s15_1=3)


def chains():
    """Try a homogeneous prefix, optionally followed by a second cell family."""
    yield ()
    for cell, limit in LIMITS.items():
        for count in range(1, limit + 1):
            prefix = (cell,) * count
            yield prefix
            for other, tail in LIMITS.items():
                if other != cell:
                    for n in range(1, min(tail, 13 - count) + 1):
                        yield prefix + (other,) * n


def evaluate(chain, arrival, floor, age, short, long, corner=0):
    """Use measured arrival extrema relative to the receiver clock, in ps."""
    er, ef, lr, lf, hr, hf, sr, sf = arrival
    r = f = 0
    for cell in chain:
        dr, df = STAGES[cell][corner]
        # The next opposite input must arrive after the pending output.
        floor = max(floor, lr - ef + r - f + dr + 20, lf - er + f - r + df + 20)
        r += dr
        f += df
        # A new stage also needs the internal 20 ps guard and 20 ps uncertainty.
        floor = max(floor, max(lr + r, lf + f) - min(er + r, ef + f) + 40)
    hold = min(er + r - hr, ef + f - hf) - 20 - (age - 1) * long
    setup = age * short - max(lr + r + sr, lf + f + sf) - 20
    return min(setup, hold, short - floor)


def select(arrival, floor, age, short, long):
    def rank(option):
        sites = sum(SITES[cell] for cell in option)
        slack = evaluate(option, arrival, floor, age, short, long)
        return slack - 0.1 * sites if slack > 0 else float("-inf"), -sites

    best = max(chains(), key=rank)
    if rank(best)[0] == float("-inf"):
        raise ValueError("no chain meets estimated timing")
    return best
