"""Shared delay chains, pulse cancellation and joint area constraints."""

import unittest

from balance.__main__ import check_plan, compare
from balance.mixed import SITE_UM2, delay_area, mixed, pulse_bound
from balance.physical import PREFIX
from balance.test_balance import shared, uniform, retime

try:
    from ortools.sat.python import cp_model
except ImportError:
    cp_model = None


class MixedChainTests(unittest.TestCase):
    def test_share_then_split(self):
        g = shared()
        stage = dict(cell=PREFIX + "buf_1", count=1, sink="g/A")
        joint = dict(stage, also=["h/A"])
        plan = dict(top="g_wave", mapped_sha256="f", edits=[joint, stage])
        summary = dict(top="g_wave", sha256={"mapped.v": "f"})
        check_plan(plan, summary, g)
        self.assertEqual(delay_area(plan), round(6 * SITE_UM2, 4))
        new = g.edited([(("g/A", "h/A"), 1, uniform(40)), ("g/A", 1, uniform(40))])
        self.assertEqual(len(new.guard), len(g.guard) + 2)
        times = new.arrivals([])
        self.assertEqual(times["g/X", "rise"], (100, 170))
        self.assertEqual(times["h/X", "fall"], (150, 150))
        self.assertEqual(g.arrivals([])["h/X", "fall"], (110, 110))
        for edits in ([dict(stage, also=["g/A"])], [dict(stage, also=["g/B"])],
                      [stage, joint], [joint, joint]):
            with self.assertRaises(ValueError):
                check_plan(dict(plan, edits=edits), summary, g)
        with self.assertRaisesRegex(ValueError, "unrelated"):
            g.edited([(("g/A", "g/B"), 1, uniform(40))])

    def test_pulse_risk_despite_static_pass(self):
        # The second falling output stays pending for 110 ps beyond the
        # earliest rising input of the following wave at the same stage.
        g = shared().edited([("g/A", 2, dict(rise=40, fall=75))])
        self.assertTrue(retime(g, [])["feasible"])
        self.assertEqual(pulse_bound(g), dict(min_period_ps=111, sink="wp_delay_0_1/A"))

    def test_order_changes_pulse_bound(self):
        fast = ("g/A", 1, dict(rise=10, fall=60))
        slow = ("g/A", 1, uniform(80))
        first = shared().edited([fast, slow])
        second = shared().edited([slow, fast])
        self.assertEqual(first.estimate([])["endpoints"], second.estimate([])["endpoints"])
        self.assertEqual(pulse_bound(first)["min_period_ps"], 131)
        self.assertEqual(pulse_bound(second)["min_period_ps"], 91)

    def test_resized_launch_requires_extraction(self):
        original = shared()
        resize = dict(instance="a", resize=PREFIX + "dfxtp_2")
        stage = dict(cell=PREFIX + "buf_1", count=2, sink="g/A")
        plan = dict(top="g_wave", mapped_sha256="f", edits=[resize, stage])
        summary = dict(top="g_wave", sha256={"mapped.v": "f"},
                       corners={"tt": dict(pulse=dict(min_period_ps=90))})
        with self.assertRaisesRegex(ValueError, "require --trial"):
            check_plan(plan, summary, original)
        check_plan(plan, summary, original, routed=True)
        for invalid in ([resize, resize], [dict(resize, sink="g/A")]):
            with self.assertRaises(ValueError):
                check_plan(dict(plan, edits=invalid), summary, original, routed=True)
        # The resize occupies edit index zero. Only the delay stages at
        # index one add guarded pins to the measured graph.
        actual = original.edited([("h/A", 0, {}), ("g/A", 2, uniform(40))])
        before = dict(corners=[original.estimate([])], uncertainty_ps=0)
        trial = ({"tt": actual}, dict(before, corners=[actual.estimate([])]), summary)
        result = compare(before, {"tt": original}, summary, {"tt": (100, 0)}, plan, trial)
        self.assertTrue(result["targets_met"])
        self.assertNotIn("estimate", result["corners"]["tt"])
        self.assertEqual(result["resized_cells"], 1)
        self.assertEqual(result["delay_area_um2"], round(6 * SITE_UM2, 4))


@unittest.skipUnless(cp_model, "OR-Tools CP-SAT support required")
class AreaTests(unittest.TestCase):
    def test_minimum_cost_and_budget(self):
        args = ({"tt": shared()}, {"tt": (100, 0)},
                {"buf_1": {"tt": uniform(35)}, "dlygate4sd3_1": {"tt": uniform(80)}})
        # One eight-site delay costs less than three three-site buffers.
        self.assertEqual(mixed(*args, area_limit=8 * SITE_UM2),
                         [dict(sink="g/A", count=1, cell=PREFIX + "dlygate4sd3_1")])
        for budget in (7 * SITE_UM2, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                mixed(*args, area_limit=budget)
        with self.assertRaises(ValueError):
            mixed(*args, candidates={"g_reg/D"})

    def test_joint_corners_require_mixing(self):
        args = ({"tt": shared(), "ss": shared("ss")}, {"tt": (100, 0), "ss": (100, 0)},
                {"buf_1": {"tt": uniform(20), "ss": uniform(75)},
                 "dlygate4sd3_1": {"tt": uniform(70), "ss": uniform(15)}})
        edits = mixed(*args, candidates={"g/A"}, area_limit=11 * SITE_UM2)
        self.assertEqual(edits, [dict(sink="g/A", count=1, cell=PREFIX + c) for c in args[2]])

    def test_pulse_constraint(self):
        delay = dict(rise=40, fall=75)
        with self.assertRaisesRegex(ValueError, "INFEASIBLE"):
            mixed({"tt": shared()}, {"tt": (100, 0)}, {"buf_1": {"tt": delay}},
                  candidates={"g/A"})
