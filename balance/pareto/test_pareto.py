"""Check K-wave constraints, per-replica paths and chain cancellation."""

from dataclasses import replace
import shutil
import unittest

from balance.graph import Arc, EDGES, Graph
from balance.mixed import pulse_bound
from balance.pareto.local import chain, counts_for, improve, stages
from balance.pareto.optimize import continuous
from balance.pareto.replicas import average
from balance.pareto.snapshot import decode, encode, strip
from balance.physical import PREFIX

try:
    from scipy.optimize import linprog
except ImportError:
    linprog = None


def example(prefix=""):
    launch, inputs, ends = {}, {}, {}
    for edge in EDGES:
        start, out, end = (prefix + pin for pin in ("a/Q", "m/X", "r/D"))
        launch[start, edge] = 200, 200
        inputs[out, edge] = [Arc((start, edge), prefix + "m/A", 50, 50)]
        inputs[end, edge] = [Arc((out, edge), end, 0, 0)]
        ends[end, edge] = 0, 10, 10
    return Graph("tt", launch, inputs, {prefix + "m/X": 10}, ends, 0)


class ReplicaTests(unittest.TestCase):
    def test_archived_polarity(self):
        g = example()
        self.assertEqual(decode("tt", encode(g, 90)), g)
        padded = g.edited([("r/D", 2, dict(rise=40, fall=75))])
        self.assertEqual(strip(padded, {"edits": [{"count": 2}]}), g)
        padded.inputs["wp_delay_0_0/X", "rise"][0] = Arc(("m/X", "fall"), "u/A", 2, 2)
        with self.assertRaisesRegex(ValueError, "polarity"):
            strip(padded, {"edits": [{"count": 2}]})

    def test_matching_copies(self):
        a, b = example("one"), example("two")
        tile = Graph("tt", a.launch | b.launch, a.inputs | b.inputs,
                     a.guard | b.guard, a.endpoints | b.endpoints, 0)
        self.assertEqual(average([tile], example(), ["one", "two"]), example())
        tile.inputs["twom/X", "rise"].clear()
        with self.assertRaisesRegex(ValueError, "paths"):
            average([tile], example(), ["one", "two"])

    def test_pulse_at_each_stage(self):
        counts = 0, 1, 1, 4
        changes = [("r/D", 1, dict(rise=r, fall=f)) for r, f in stages(counts)]
        _, _, high, low = chain(counts)
        measured = pulse_bound(example().edited(changes))
        self.assertEqual(measured["min_period_ps"], max(high, low) + 1)

    def test_cannot_silently_change_segment_order(self):
        edits = [dict(sink="onem/A", count=1, cell=PREFIX + name)
                 for name in ("buf_1", "dlygate4sd3_1")]
        with self.assertRaises(ValueError):
            counts_for(dict(edits=edits), ["m/A"], ["one"])

    @unittest.skipUnless(linprog and shutil.which("c++"), "requires SciPy and C++17")
    def test_compiled_step_adds_delay_to_reach_fourth_cycle(self):
        pins = ["m/A", "r/D"]
        start = [(0, 0, 0, 0)] * 2
        result = improve([example("one")], pins, ["one"], start, 4, 100, 1)
        self.assertTrue(any(any(x) for x in result.values()))


@unittest.skipUnless(linprog, "requires SciPy")
class PeriodTests(unittest.TestCase):
    def test_hold_counts_k_minus_one(self):
        # The early path is 250 ps and hold costs 10 ps. Three intervals
        # between launch and next-wave capture need 60 ps more delay.
        _, edits3 = continuous(example(), 3, 100)
        _, edits4 = continuous(example(), 4, 100)
        self.assertFalse(edits3)
        self.assertEqual(sum(edits4.values()), 60)
        with self.assertRaisesRegex(ValueError, "failed"):
            continuous(example(), 3, 86)

    def test_separation_does_not_scale_with_k(self):
        graph = example()
        slower = replace(graph, guard={"m/X": 135})
        for k in (2, 3, 4, 7):
            self.assertEqual(continuous(slower, k)[0], 135)
        with self.assertRaisesRegex(ValueError, "failed"):
            continuous(slower, 5, 120)
