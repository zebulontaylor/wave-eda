import unittest

from calibration.gaps import crossings, holdout, report
from calibration.gaps.coverage import minimum, windows


class VoltageTest(unittest.TestCase):
    def test_no_remaining_signature(self):
        entry = dict(corners=["a"], period_ps=500, counts=[1, 2, 3, 4])
        fit = holdout({}, "a", entry, {"a": {500: 1}}, lambda t: 0)
        self.assertEqual(fit["status"], "unmapped")
        self.assertNotIn("period_ps", fit)

    def test_boundary_does_not_force_a_switch(self):
        fast = dict(setup_ps=900, max_period_ps=550, limiting=dict(setup="A", hold="B"))
        slow = dict(fast, setup_ps=1000, max_period_ps=650)
        self.assertEqual(list(crossings(slow, fast, [500, 600], lambda t: 0)), [])
        slow["setup_ps"] += 1
        self.assertEqual(len(list(crossings(slow, fast, [500, 600], lambda t: 0))), 1)
        fast["max_period_ps"] = 600
        self.assertEqual(list(crossings(slow, fast, [500, 600], lambda t: 0)), [])

    def test_same_pins_and_continuous_overlap(self):
        fast = dict(setup_ps=900, max_period_ps=550, limiting=dict(setup="A", hold="B"))
        slow = dict(fast, setup_ps=1100, max_period_ps=650)
        switch, = crossings(slow, fast, [500, 600], lambda t: 0)
        self.assertEqual(switch["model"]["common_slack_ps"], 0)
        guarded, = crossings(slow, fast, [500, 600], lambda t: 3)
        self.assertEqual(guarded["model"]["common_slack_ps"], -4)
        self.assertEqual(guarded["model"]["fraction_from_fast"], "49/100")
        slow["limiting"] = dict(setup="C", hold="B")
        self.assertEqual(list(crossings(slow, fast, [500, 600], lambda t: 3)), [])

    def test_short_uncovered_interval(self):
        fast = dict(setup_ps=900, max_period_ps=550)
        slow = dict(setup_ps=1101, max_period_ps=650)
        with self.assertRaisesRegex(ValueError, "no passing period"):
            list(windows(fast, slow, [500, 600], [1000, 1200], [500, 600]))
        choices = set(windows(fast, slow, [500, 550, 600], [1000, 1100, 1200], [500, 550, 600]))
        self.assertEqual(minimum(choices, [500, 600]), [550])


class ArchivedTileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = report()

    def test_holdouts(self):
        fits = self.data["held_out"]
        self.assertEqual({n: (r.get("period_ps"), r["status"]) for n, r in fits.items()}, {
            "ff_n40C_1v65": (3200, "outside_grid"),
            "ff_n40C_1v76": (2700, "pass"),
            "ss_n40C_1v44": (None, "unmapped"),
            "ss_n40C_1v60": (6400, "pass"),
        })
        self.assertEqual(fits["ff_n40C_1v65"]["hold_slack_ps"], -57)

    def test_modeled_request_and_stop(self):
        cases = {tuple(r["corners"]): r for r in self.data["same_pin_transitions"]
                 if r["model"]["common_slack_ps"] < 0}
        ff = cases["ff_n40C_1v76", "ff_n40C_1v95"]["model"]
        self.assertEqual(ff["monitor"]["period_ps"], 2100)
        self.assertAlmostEqual(ff["monitor"]["margin_ps"], 103.49, places=2)
        self.assertAlmostEqual(ff["common_slack_ps"], -63.13, places=2)
        ss = cases["ss_n40C_1v44", "ss_n40C_1v60"]
        self.assertEqual(ss["required_ratio"], 9315 / 6688)
        self.assertEqual(ss["model"]["monitor"]["status"], "unmapped")
        self.assertEqual(ss["model"]["common_slack_ps"], -979.25)
        self.assertEqual(self.data["max_measured_ratio"], 7406 / 5677)
        gap, = self.data["modeled_gaps_after_retuning"]
        self.assertEqual(gap["presets_ps"], [7100, 8300])
        self.assertAlmostEqual(gap["model"]["common_slack_ps"], -51.62, places=2)

    def test_ideal_observer(self):
        cover = self.data["modeled_ideal_observer"]
        self.assertEqual(cover["extra_periods_ps"], [2500, 5500, 6300, 7700, 8800, 12200])
        self.assertEqual(cover["minimum_periods_ps"],
                         [2200, 2600, 3000, 3400, 5000, 5800, 6700, 7700, 8800, 10100, 11600])
        self.assertEqual(cover["minimum_max_gap_ps"], 1600)
        self.assertEqual(cover["coarsest_uniform_step_ps"], 400)

    def test_modeled_alias(self):
        a, b = self.data["modeled_alias"]["states"]
        for state in (a, b):
            self.assertEqual(state["monitor"]["counts"], [2, 2, 2, 3])
            self.assertEqual(state["monitor"]["status"], "unmapped")
            self.assertGreater(state["monitor"]["margin_ps"], 120)
        self.assertEqual(a["hold_limit_ps"], 5992)
        self.assertEqual(b["setup_floor_ps"], 6033.1875)
