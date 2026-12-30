"""Cross-check the interval solver against independent scalar and stream calculations."""

from itertools import product
import random
import unittest

from surfing.bounds.cases import inputs, load
from surfing.bounds.change import Change
from surfing.bounds.clock import Stage
from surfing.bounds.solver import bound, evaluate
from surfing.bounds.transfer import Box, Curve, UNIT, ceil, fixed, floor
from surfing.bounds.witness import WORDS, field, trial
from surfing.model import replay
from surfing.operating import schedule


def all_pairs(size):
    """Eulerian tour with every ordered pair of words, including repeats."""
    edges = [list(range(size)) for _ in range(size)]
    pending = [0]
    trail = []
    while pending:
        src = pending[-1]
        if edges[src]:
            pending.append(edges[src].pop())
        else:
            trail.append(pending.pop())
    return trail


def scalar(op, bits, rises, hop, leaf, gain):
    """A nonmonotonic curve with a discontinuity and two signed skew coefficients."""
    active = list(range(len(bits)))
    if op == "smaj":
        bit = int(sum(bits) >= 2)
        active = sorted((i for i in active if bits[i] == bit), key=rises.__getitem__)[:2]
    else:
        bit = int(all(bits)) if op == "sand" else sum(bits) % 2
    t = max(rises[i] for i in active)
    phase = t - hop - leaf
    if phase < -2 or phase > 2:
        delay, width = 4, 15
    else:
        delay, width = 14 - 4*abs(phase), 6 + 3*abs(phase)
    for i in active:
        lead = min(t - rises[i], 2)
        delay += lead * (.5, -.25, .125)[i]
        width += lead * (-.75, .25, .5)[i]
    return bit, t - hop + delay * gain, width * gain


class EnvelopeTest(unittest.TestCase):
    def encloses(self, box, rise, width):
        for low, high, sample in ((box.early, box.late, rise), (box.narrow, box.wide, width),
                                  (box.fall_lo, box.fall_hi, rise + width)):
            self.assertLessEqual(low / UNIT - 1e-8, sample)
            self.assertGreaterEqual(high / UNIT + 1e-8, sample)

    def test_all_orders_and_ties(self):
        # Spans interior knots, a skew clip and both unassisted table boundaries.
        stage = Stage((0, 2*UNIT), (0, 2*UNIT), (0, 2*UNIT), 0)
        src = Box(0, 4*UNIT, 9*UNIT, 9*UNIT, 9*UNIT, 13*UNIT)
        for op, n in (("sbuf", 1), ("sxor", 2), ("sand", 2), ("smaj", 3), ("sxor3", 3)):
            row = Curve(dict(pattern="0"*n, phase_ps=[-2, 0, 2], delay_ps=[6, 14, 6],
                             width_ps=[12, 6, 12], unassisted_ps=4, unassisted_width_ps=15,
                             min_overlap_ps=2, recovery_ps=8, skew_limit_ps=2,
                             delay_per_ps=[.5, -.25, .125][:n], width_per_ps=[-.75, .25, .5][:n]))
            for bits in product(range(2), repeat=n):
                args = tuple((None, src) if b else (src, None) for b in bits)
                rails, margins, _ = evaluate(op, 1, args, stage, (750000, 1250000),
                                             {(op, bits, 1): row}, 40*UNIT)
                self.assertLess(margins["table"][0], 0)
                for rises in product((0, 1, 2, 4), repeat=n):
                    for h, leaf, scale in product(range(3), range(3), (.75, 1.25)):
                        bit, t, w = scalar(op, bits, rises, h, leaf, scale)
                        self.encloses(rails[bit], t, w)

    def test_both_limits_of_phase_jump(self):
        row = Curve(dict(pattern="0", phase_ps=[1, 2, 3], delay_ps=[5, 10, 4],
                         width_ps=[1, 2, 3], unassisted_ps=20, unassisted_width_ps=1,
                         min_overlap_ps=0, recovery_ps=4))

        def box(low, high):
            return row.response(fixed(low), fixed(high), (), (), (0, 0), (UNIT, UNIT))

        self.assertEqual(box(1, 3).late, 12*UNIT)
        # The outer edge, as approached from below, also matters.
        self.assertEqual(box(0, 3).late, 21*UNIT)
        self.assertEqual(box(1, 4).late, 24*UNIT)

    def compare(self, case, report, timing, words, rx, scale=None):
        run = replay(case.graph, case.cells, timing, words, scale=scale, receiver=rx, trace=True)
        for key, margin in run["margins_ps"].items():
            if key != "launch_index":
                self.assertLessEqual(report["margins_ps"][key], margin + 1e-8, key)
        if report["bounded"]:
            self.assertTrue(run["passed"])
            self.assertFalse(run["outside_table"])
        for i, row in enumerate(run["trace"]):
            root = timing["root_ps"][0] + i * timing["period_ps"]
            for node, p in enumerate(row):
                box = report["wires"][node][p["bit"]]
                self.encloses(box, p["rise_ps"] - root, p["width_ps"])
        return run

    def test_consecutive_additions(self):
        stream = all_pairs(16)
        self.assertEqual(set(zip(stream, stream[1:])), set(product(range(16), repeat=2)))
        for corner in ("tt", "ff", "ss"):
            case = load("add2", corner, "tapered")
            report = bound(**inputs(case), trace=True)
            self.assertTrue(report["bounded"])
            self.compare(case, report, *schedule(case.graph, case.chain, case.io, stream, capture_cycles=1))

    def test_opposing_derates(self):
        # Rebuild absolute timestamps independently. Every cell gets its own gain.
        case = load("add2", "tt", "tapered")
        graph, chain, io = case.graph, case.chain, case.io
        n = len(graph["inputs"])
        size = n + len(graph["nodes"])
        rng = random.Random(9421)

        def factor():
            return rng.choice((.95, 1.05))

        for grouped in (True, False):
            report = bound(**inputs(case), trace=True, data_ppm=50000,
                           timing_ppm=50000, grouped=grouped)
            stream = all_pairs(16)
            timing, words, rx = schedule(graph, chain, io, stream, capture_cycles=1)
            scale = [factor() for _ in range(size)]
            pulses = []
            for key in ("min_width_ps", "min_gap_ps", "min_contamination_ps", "max_settle_ps"):
                rx[key] *= factor()
            for i, entry in enumerate(words):
                k = min(i, len(chain["pulses"])-1)
                t = chain["root_ps"][k]
                root = timing["root_ps"][0] + i*timing["period_ps"]
                leaf = chain["leaves"][k]["rise_ps"]
                tap = chain["pulses"][k]["rise_ps"]
                entry["rise_ps"] = [root + (leaf[0]-t)*factor() + io["tx_delay_ps"]*factor()
                                    for _ in range(n)]
                entry["width_ps"] = [io["tx_width_ps"]*factor() for _ in range(n)]
                bases = [0]
                for a, b in zip(tap[1:], [t]+tap[1:-1]):
                    bases.append(bases[-1] + (a-b)*factor())
                rises = [root]*n
                for gate in graph["nodes"]:
                    j = gate["level"]
                    delay = (bases[j] + (leaf[j]-tap[j])*factor() if grouped else
                             (leaf[j]-t)*factor())
                    rises.append(root + delay)
                pulses.append(dict(rise_ps=rises, width_ps=100))
            timing.update(pulses=pulses, per_node=True)
            self.compare(case, report, timing, words, rx, scale)

    def test_nominal_witnesses(self):
        # Reuse just the two words at the failure under the repeated final clock row.
        for c, profile, words, node, margin in (
            ("tt", "short", [5957422752901758857, 18222307170241490486], 1961, -9.375166),
            ("ff", "tapered", [6165264509400419684, 16691526961160982910], 1962, -.389312)):
            case = load("tile", c, profile)
            report = bound(**inputs(case), trace=True)
            self.assertIn("overlap", report["inconclusive"])
            timing, entries, rx = schedule(case.graph, case.chain, case.io, [0, 0, 0] + words)
            run = self.compare(case, report, timing, entries, rx)
            self.assertEqual(run["first_failure"]["node"], node)
            self.assertAlmostEqual(run["first_failure"]["margin_ps"], margin, places=5)
            self.assertEqual(run["outside_table"] > 0, "table" in report["inconclusive"])

    def test_extension_delays_reset(self):
        case = load("add2", "tt", "short")
        original = bound(**inputs(case), trace=True)
        ext = {"sbuf": 300000, "sxor": 300000}
        stretched = bound(**inputs(case), extend_ppm=ext, trace=True)
        self.assertTrue(stretched["bounded"])
        for gate in case.graph["nodes"]:
            node, delta = gate["id"], ext.get(gate["op"], 0)
            for before, after in zip(original["wires"][node], stretched["wires"][node]):
                self.assertEqual(before[:2], after[:2])
                self.assertEqual(after.narrow, before.narrow + floor(before.narrow, delta))
                self.assertEqual(after.wide, before.wide + ceil(before.wide, delta))
                self.assertGreaterEqual(after.fall_lo, before.fall_lo + floor(before.narrow, delta))
                self.assertLessEqual(after.fall_hi, before.fall_hi + ceil(before.wide, delta))
        # An excessive change can restore overlap and still miss the next trigger.
        run = bound(**inputs(case), extend_ppm={"sbuf": 4000000})
        self.assertIn("recovery", run["inconclusive"])
        self.assertIn("input_width", run["inconclusive"])
        with self.assertRaises(ValueError):
            bound(**inputs(case), extend_ppm={"sxor": -1})

    def test_variable_extensions(self):
        src = Box(10*UNIT, 12*UNIT, 3*UNIT, 8*UNIT, 13*UNIT, 20*UNIT)
        for lo, hi in ((-.1, .5), (-.3, -.1), (.2, .6)):
            effect = Change(fixed(lo), fixed(hi), 2*UNIT, 5*UNIT)
            effect.validate()
            out, ready = effect.apply(src, 40*UNIT)
            for rise, width, delta, shift in product((10, 11, 12), (3, 5, 8),
                                                    (lo, hi), (-2, 0, 2)):
                self.encloses(out, rise+shift, width*(1+delta))
                self.assertGreaterEqual(ready/UNIT, 45 + shift + max(width*delta, 0) - 1e-9)
        for invalid in (Change(-UNIT, 0), Change(10, 9), Change(0, 0, -1)):
            with self.assertRaises(ValueError):
                invalid.validate()

    def test_quarter_window(self):
        stage = Stage((0, 0), (10*UNIT, 10*UNIT), (0, 0), 0)
        tx = Box(*[fixed(x) for x in (10, 10, 30, 30, 40, 40)])
        row = Curve(dict(pattern="0", phase_ps=[-1, 1], delay_ps=[5, 5], width_ps=[20, 20],
                         unassisted_ps=5, unassisted_width_ps=20, min_overlap_ps=5, recovery_ps=88))
        _, checks, _ = evaluate("sbuf", 1, ((tx, None),), stage, (UNIT, UNIT),
                                {("sbuf", (0,), 1): row}, 100*UNIT, quarter_window=True)
        # Reset at 98 ps precedes the next trigger at 110 ps, but misses
        # the slice's earlier deadline at 85 ps.
        for key, value in {"window_trigger": 25, "window_reset": -13, "window_fall": 50,
                           "recovery": 12}.items():
            self.assertEqual(checks[key][0], fixed(value))

    def test_opposing_cones(self):
        case = load("tile", "ff", "fanout/1.15")
        self.assertTrue(trial(case, 0)["passed"])
        report = bound(**inputs(case), data_ppm=50000, trace=True)
        self.assertIn("overlap", report["inconclusive"])
        scale = field(case.graph, 50000)
        self.assertEqual(scale.count(.95), 175)
        self.assertEqual(scale.count(1.05), 129)
        run = self.compare(case, report, *schedule(case.graph, case.chain, case.io, WORDS),
                           scale=scale)
        self.assertEqual(run["outside_table"], 0)
        self.assertEqual(run["first_failure"]["node"], 1649)
        self.assertAlmostEqual(run["margins_ps"]["overlap"], -7.760025, places=5)
        self.assertEqual(set(report["needed_ppm"]).intersection(range(1600, 1610)), {1603, 1604})
        plan = dict.fromkeys(report["needed_ppm"], 150000)
        self.assertTrue(bound(**inputs(case), data_ppm=50000, extend_ppm=plan)["bounded"])

    def test_guard_and_input_rejections(self):
        case = load("add2", "tt", "short")
        self.assertIn("hold", bound(**inputs(case), cycles=2)["inconclusive"])
        self.assertIn("timing_gap", bound(**inputs(case), timing_ppm=900000)["inconclusive"])
        for bad in (-1, 1000000, .1):
            with self.assertRaises(ValueError):
                bound(**inputs(case), data_ppm=bad)
        case.chain["launch_peak_vdd"][0] = .85
        with self.assertRaises(ValueError):
            bound(**inputs(case))
