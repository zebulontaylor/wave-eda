"""Cross-check the interval scan with separate point-by-point D sampling."""

import random
from types import SimpleNamespace
import unittest

from replay import engine, stress
from replay.pareto.phase import FIRST, LIB, intervals, scan
from replay.pareto.sweep import refine
from replay.pareto.workload import neighbors


class IntervalTests(unittest.TestCase):
    def test_intervals_preserve_rejected_gaps(self):
        self.assertEqual(intervals([1, 0, 1, 0, 0, 5, 0], 91), [[92, 92], [94, 95], [97, 97]])
        self.assertRaises(ArithmeticError, intervals, [-1], 0)

    def test_refine_each_bracket(self):
        def row(sample, aperture):
            return dict.fromkeys(["bench", "holdout"],
                                 dict(sample_errors=sample, aperture_errors=aperture))

        rows = {1200: row(2, 1), 1220: row(0, 1), 1230: row(0, 0), 1235: row(0, 0), 1236: row(0, 3)}
        self.assertEqual(refine(rows), [1210, 1225])

    def test_early_and_late_index_are_checked_as_words(self):
        q = {"a": [(9, 1), (2009, 0)], "b": [(8, 1), (2010, 0)]}
        self.assertEqual(neighbors(list(q), q, {"a": 10, "b": 12}, 1, [3, 3, 0]),
                         dict(words=2, earlier_k=1, later_k=1))

    @unittest.skipUnless(LIB.exists(), "Build replay/pareto/phase.so to check the native scan")
    def test_all_phases_against_sampling_and_directional_apertures(self):
        pins = ["u/D", "v/D"]
        starts = {pins[0]: 0, pins[1]: 502}
        limits = {pins[0]: [(9000, 0), (0, 3000)], pins[1]: [(8012, 4000), (1017, 2004)]}
        tile = SimpleNamespace(pins=pins, limits=limits, circuit=SimpleNamespace(receivers=starts))
        period_ps, n, capacity = 30, 12, 120
        words = [0, 3, 1, 3, 2, 0, 0, 2, 1, 1, 2, 0]
        packed = SimpleNamespace(pins=pins, counts=[0]*4,
                                 batch=SimpleNamespace(streams=2, capacity=capacity),
                                 events=(engine.U64 * (4*capacity))())
        for seed in range(4):
            rng = random.Random(seed)
            traces = {}
            for bit, pin in enumerate(pins):
                times = sorted(set([0, 5000, 30000] + [rng.randint(-40, 500)*1000 for _ in range(80)]))
                queue = traces[pin] = [(FIRST + starts[pin] + x, rng.randrange(4)) for x in times]
                row = 2*bit + 1
                packed.counts[row] = len(queue)
                for j, (time, value) in enumerate(queue):
                    packed.events[row*capacity + j] = (time << 2) | value
            s, a = scan(tile, packed, 1, -10, 111, period_ps, words)
            for idx, phase in enumerate(range(-10, 112)):
                reference = dict(sample_errors=0, aperture_errors=0, setup_min_fs=None, hold_min_fs=None)
                for bit, pin in enumerate(pins):
                    stress.check(reference, 1, words, traces[pin], pin, bit, FIRST+starts[pin]+phase*1000,
                                 period_ps*1000, limits[pin], words)
                self.assertEqual((s[idx], a[idx]),
                                 (reference["sample_errors"], reference["aperture_errors"]), (seed, phase))
