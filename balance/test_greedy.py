"""Check backward timing propagation and the final pulse screen."""

import unittest

from balance.graph import Arc, EDGES
from balance.greedy import greedy
from balance.test_balance import retime, shared, uniform


def plan(graph, delay, slack=0, depth=None):
    return greedy({"tt": graph}, {"tt": (100, slack)}, {"tt": delay}, depth=depth)


class GreedyTests(unittest.TestCase):
    def test_reconvergence_and_depth(self):
        g = shared()
        self.assertEqual(plan(g, uniform(40)), {"g/A": 2})
        self.assertEqual(plan(g, uniform(40), slack=1), {"g/A": 3})
        with self.assertRaisesRegex(ValueError, "misses hold"):
            plan(g, uniform(40), depth=0)

    def test_one_load_drives_two_outputs(self):
        # Both outputs have a long B path that rules out padding capture D.
        # The A path needs one stage at X and two stages at Y.
        g = shared()
        g.guard["g/Y"] = g.guard.pop("h/X")
        for edge in EDGES:
            del g.inputs["h/X", edge]
            g.inputs["h_reg/D", edge] = [Arc(("g/Y", edge), "h_reg/D", 0, 0)]
            for output, dt in (("g/X", 40), ("g/Y", 0)):
                g.inputs[output, edge] = [Arc(("a/Q", edge), "g/A", dt, dt),
                                          Arc(("b/Q", edge), "g/B", 90, 90)]
        self.assertEqual(plan(g, uniform(40)), {"g/A": 2})
        g.inputs = dict(reversed(list(g.inputs.items())))
        self.assertEqual(plan(g, uniform(40)), {"g/A": 2})

    def test_last_stage_can_filter_a_pulse_despite_clean_outputs(self):
        g = shared()
        delay = dict(rise=40, fall=70)
        self.assertTrue(retime(g, [("g/A", 2, delay)])["feasible"])
        # The second stage's fall can coincide with its next rise input.
        with self.assertRaisesRegex(ValueError, "pulse at g/A"):
            plan(g, delay)

    def test_single_target_only(self):
        with self.assertRaisesRegex(ValueError, "one target corner"):
            greedy({"tt": shared(), "ss": shared("ss")}, {"tt": (100, 0), "ss": (120, 0)},
                   {"tt": uniform(40), "ss": uniform(60)})


if __name__ == "__main__":
    unittest.main()
