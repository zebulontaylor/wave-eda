"""Check grouping, relay polarity, duplicate transmitters and timing rejection."""

from collections import Counter
from copy import deepcopy
from dataclasses import replace
from itertools import combinations
from random import Random
import unittest

from . import _choose, driver_sites, materialize, schedule
from .emit import prove
from .events import replay
from .example import TRIAL
from .monitored import pulses


def lanes(width=16, depth=5, copies=1):
    """Keep the input and receiver polarity explicit for each relay lane."""
    count = width*copies
    nodes = []
    for level in range(1, depth+1):
        for lane in range(count):
            i = len(nodes)+count
            nodes.append(dict(id=i, op="sbuf", args=[i-count], level=level,
                              invert=[lane % 3 == 0 and level == 2]))
    return dict(name="lanes", depth=depth, inputs=list(range(count)),
                input_bits=[j//copies for j in range(count)], nodes=nodes,
                launch=[f"x{j}" for j in range(width)],
                capture=[f"y{j}" for j in range(count)],
                outputs=list(range(depth*count, (depth+1)*count)),
                output_invert=[j % 3 == 0 for j in range(count)])


class TestDefer(unittest.TestCase):
    def test_optimum(self):
        rng = Random(1820)
        for _ in range(50):
            caps = [rng.randrange(7) for _ in range(rng.randrange(1, 60))]
            copies = [rng.randrange(1, 5) for _ in caps]
            banks = rng.randrange(5)

            def score(levels):
                drivers = Counter()
                for i, d in enumerate(levels):
                    drivers[d] += (copies[i]+1)//2
                gross = 9*sum(a*b for a, b in zip(levels, copies))
                return gross-sum(driver_sites(d, tx) for d, tx in drivers.items() if d)

            def brute_force():
                for n in range(banks+1):
                    for taps in combinations(range(1, 7), n):
                        yield score([max([0]+[d for d in taps if d <= cap]) for cap in caps])

            levels = _choose(caps, copies, banks)
            self.assertLessEqual(len(set(levels)-{0}), banks)
            self.assertTrue(all(0 <= d <= limit for d, limit in zip(levels, caps)))
            self.assertEqual(score(levels), max(brute_force()))

    def test_chain(self):
        g = lanes(copies=2)
        p = schedule(g, TRIAL)
        self.assertEqual(p["levels"], [3]*16)
        self.assertEqual(p["tx_per_level"], {"3": 16})
        self.assertEqual(p["removed"], 96)
        tx, nodes = materialize(g, p)
        self.assertEqual(len(nodes), 64)
        self.assertEqual(tx[0], dict(id=96, bit=0, level=3, invert=True))
        self.assertFalse(tx[1]["invert"])
        self.assertEqual(tx[1]["bit"], 0)
        prove(g, p)

        def repeat(word):
            return sum(((word >> i) & 1)*3 << (2*i) for i in range(16))

        replay(g, p, [0, 1, 1, 0xffff, 0], expected=repeat)

    def test_shortest_copy(self):
        g = lanes(copies=2)
        # The first pair branches immediately. Its other TX2 output must
        # move with it even though it has a full private relay chain.
        g["nodes"][2].update(op="sxor", args=[2, 0], invert=[False, True])
        p = schedule(g, TRIAL)
        self.assertEqual(p["levels"][:3], [0, 0, 3])
        prove(g, p)
        self.assertEqual(schedule(g, TRIAL, banks=0)["removed"], 0)
        self.assertEqual(schedule(lanes(width=1), TRIAL)["removed"], 0)

    def test_overwrite(self):
        g = lanes()
        p = schedule(g, TRIAL)
        words = [1, 1, 2]
        replay(g, p, words, arrivals=[336]*16, writes={1: [(626, 1)]}, expected=lambda x: x)
        with self.assertRaisesRegex(ValueError, "overwritten"):
            replay(g, p, words, writes={1: [(625, 1)]})
        with self.assertRaisesRegex(ValueError, "arrives"):
            replay(g, p, words, arrivals=[337]*16)
        limited = replace(TRIAL, stable_ps=[290]+[700]*15)
        self.assertEqual(schedule(g, limited)["levels"], [0]+[3]*15)

    def test_reject(self):
        g = lanes()
        for kwargs in (dict(period_ps=382), dict(width_ps=112), dict(guard_ps=-1),
                       dict(stable_ps=289), dict(stable_ps=[680]*15)):
            with self.assertRaises(ValueError):
                schedule(g, replace(TRIAL, **kwargs))
        with self.assertRaisesRegex(ValueError, "spacer"):
            pulses(g, "too_fast", TRIAL, 382)
        broken = deepcopy(g)
        broken["nodes"][1].update(op="sxor", args=[1, 0], invert=[False, False])
        broken["nodes"][2].update(op="sxor", args=[2, 0], invert=[False, False])
        with self.assertRaisesRegex(ValueError, "fanout"):
            schedule(broken, TRIAL)
        p = schedule(g, TRIAL)
        p["levels"][1] = 2
        with self.assertRaisesRegex(ValueError, "changed"):
            materialize(g, p)


if __name__ == "__main__":
    unittest.main()
