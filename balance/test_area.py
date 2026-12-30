"""Check mixed branch delays with a separate launch-clock adjustment."""

from dataclasses import replace
import unittest

from balance.area import chain, estimate, plan_data
from balance.mixed import delay_area
from balance.physical import CORNERS
from balance.test_balance import shared


class AreaTests(unittest.TestCase):
    def setUp(self):
        # Scale the two-gate fixture into the range of the SS delay cells.
        graph = shared(CORNERS[-1])
        graph.launch = {v: (lo * 30, hi * 30) for v, (lo, hi) in graph.launch.items()}
        graph.inputs = {v: [replace(a, early=30 * a.early, late=30 * a.late) for a in rows]
                        for v, rows in graph.inputs.items()}
        self.graph = graph

    def test_skew_reduces_padding_but_costs_setup(self):
        direct = plan_data(self.graph, 3000, 0, 0, 0, 0, 8)
        shifted = plan_data(self.graph, 3000, 800, 0, 0, 0, 8)
        self.assertLess(delay_area(dict(edits=shifted)), delay_area(dict(edits=direct)))
        self.assertEqual([e["sink"] for e in shifted], ["g/A"])
        for edits, skew in ((direct, 0), (shifted, 800)):
            row = estimate(self.graph, edits, skew, 0)
            self.assertLessEqual(row["min_period_ps"], 3000)
            self.assertGreaterEqual(row["max_period_ps"], 3000)
        self.assertLess(estimate(self.graph, shifted, 0, 0)["max_period_ps"], 3000)
        self.assertGreater(estimate(self.graph, shifted, 1000, 0)["min_period_ps"], 3000)

    def test_internal_limits_apply_to_each_stage(self):
        stages = chain((("dlygate4sd3_1", 2), ("buf_1", 1)), CORNERS[-1], 20)
        self.assertEqual(stages.sites, 19)
        self.assertEqual(stages.total, dict(rise=4127, fall=4496))
        # The second falling output must settle before the next rising input.
        self.assertEqual(stages.separation, dict(rise=1920, fall=2300))

    def test_retiming_respects_pulse_floor_and_input_order(self):
        edits = plan_data(self.graph, 3000, 0, 0, 0, 0, 8)
        row = estimate(self.graph, edits, 0, 4000)
        self.assertGreater(row["pulse"]["min_period_ps"], row["data_min_ps"])
        self.assertEqual(row["min_period_ps"], 4000)
        self.graph.inputs = dict(reversed(list(self.graph.inputs.items())))
        self.assertEqual(plan_data(self.graph, 3000, 0, 0, 0, 0, 8), edits)


if __name__ == "__main__":
    unittest.main()
