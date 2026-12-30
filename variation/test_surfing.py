from itertools import product
import json
from pathlib import Path
import unittest

if __package__:
    from .surfing import Pulse, SOURCE, STAGES, experiment
else:
    from surfing import Pulse, SOURCE, STAGES, experiment


def sample():
    return {
        "phase_ps": [-50, -25, 0, 25, 50],
        "fast_width_ps": 30,
        "data_width_ps": 40,
        "curves": {"tt": {"delay_ps": [30, 30, 20, 20, 30], "width_ps": [35] * 5,
                          "unassisted_ps": 30, "recovery_ps": 90}},
    }


class SurfingTests(unittest.TestCase):
    def setUp(self):
        self.pulse = Pulse.from_sweep(sample(), "tt")

    def test_finite_pulse_and_launch_identity(self):
        p = self.pulse
        self.assertAlmostEqual(p.delay_at(-12.5), 25)
        self.assertEqual(p.delay_at(200), p.slow)
        for n in (-1, 0, 1):
            self.assertAlmostEqual(p.delay_at(n * p.period + 10), 20)
        inside, outside = p.late_launch(-1), p.late_launch(1)
        self.assertEqual(inside["isolated_target_pulse"], 0)
        self.assertIsNone(inside["first_recovery_hazard_stage"])
        self.assertEqual(outside["isolated_target_pulse"], 1)
        self.assertLess(outside["first_recovery_hazard_stage"], outside["settled_stage"])

    def test_phase_extremes_match_all_four_stage_signs(self):
        p = self.pulse
        launch = (-25, 0)
        bounds = p.bounds(0.02, launch)
        times = []
        for start, signs in product(launch, product((0.98, 1.02), repeat=8)):
            data, fast = start, 0
            for d, f in zip(signs[::2], signs[1::2]):
                data += d * p.delay_at(data - fast)
                fast += f * p.hop
            times.append(data - fast)
        self.assertAlmostEqual(max(times) - min(times), bounds["phase_span_ps"]["4"])
        self.assertLess(bounds["phase_span_ps"][str(STAGES)], 25)
        self.assertGreater(bounds["flat_phase_span_ps"], 25)
        self.assertGreater(bounds["recovery_margin_bound_ps"], 0)

    def test_invariant_endpoints_and_loss_of_lock(self):
        p = self.pulse
        lock = p.lock(0.05)
        lo, hi = lock["invariant_ps"]
        a, b = lock["capture_open_ps"]
        self.assertLess(a, lo)
        self.assertLess(lo, hi)
        self.assertLess(hi, b)
        self.assertAlmostEqual(p.delay_at(lo) * 0.95, 1.05 * p.hop)
        self.assertAlmostEqual(p.delay_at(hi) * 1.05, 0.95 * p.hop)
        self.assertAlmostEqual(p.delay_at(a) * 0.95, 1.05 * p.hop)
        self.assertAlmostEqual(p.delay_at(b) * 1.05, 0.95 * p.hop)
        self.assertIsNone(p.lock(0.15))
        lo, hi = p.hop_range(0.15)
        self.assertGreater(lo, hi)

    def test_common_mode_shifts_absolute_arrival(self):
        p = self.pulse
        stable, _ = p.crossings(p.hop)
        data, fast = stable, 0
        for _ in range(STAGES):
            data += 1.02 * p.delay_at(data - fast)
            fast += 1.02 * p.hop
        self.assertAlmostEqual(data - fast, stable)
        self.assertAlmostEqual(data - stable - STAGES * p.hop,
                               p.bounds(0.02, [stable, stable])["common_drift_ps"])

    def test_threshold_variants_and_cascade_controls(self):
        p = self.pulse
        sweep = sample()
        shifted = sweep["curves"]["tt"].copy()
        shifted["delay_ps"] = [d + 1 for d in p.delay[1:-1]]
        shifted["unassisted_ps"] += 1
        sweep["mismatch"] = {"tt": {"plus": shifted}}
        plus = Pulse.from_sweep(sweep, "tt", variant="plus", period=p.period)
        launch = [-25, 0]
        nominal = p.propagate(launch, 0, 0)
        stressed = p.propagate(launch, 0, 0, [plus])
        self.assertEqual(nominal["final_phase_ps"][0], stressed["final_phase_ps"][0])
        self.assertGreater(stressed["final_phase_ps"][1], nominal["final_phase_ps"][1])
        trial = {"period_ps": p.period, "phase_ps": [launch] * 7, "hop_ps": 0}
        self.assertEqual(p.cascade(launch, trial)["predicted_span_ps"], 25)
        trial["hop_ps"] = p.hop
        self.assertLess(p.cascade(launch, trial)["predicted_span_ps"], 25)
        with self.assertRaisesRegex(ValueError, "different operating points"):
            p.cascade([-15, 10], trial)

    def test_reject_bad_samples_and_nonmonotone_arrivals(self):
        for field, value in (("delay_ps", [30, 20, None, 25, 30]),
                             ("width_ps", [40]), ("recovery_ps", 900)):
            sweep = sample()
            sweep["curves"]["tt"][field] = value
            with self.assertRaises(ValueError):
                Pulse.from_sweep(sweep, "tt")
        sweep = sample()
        sweep["curves"]["tt"]["delay_ps"][1] = 60
        with self.assertRaisesRegex(ValueError, "nonmonotone"):
            Pulse.from_sweep(sweep, "tt").bounds(0.02, [-25, 0])

    @unittest.skipUnless(SOURCE.is_file(), "requires sibling gate sweep")
    def test_saved_chain(self):
        saved = Path(__file__).with_name("results") / "surfing.json"
        result = json.loads(saved.read_bytes())
        self.assertEqual(result, json.loads(json.dumps(experiment(SOURCE.read_bytes()))))
        tt = result["curves"]["tt"]["hop_ps"]
        for name, curve in result["curves"].items():
            scenarios = curve["error_pct"]
            self.assertIsNotNone(scenarios["5"]["lock"])
            self.assertIsNone(scenarios["10"]["lock"])
            lo, hi = scenarios["5"]["hop_open_ps"]
            self.assertLess(lo, curve["tt_ratio_hop_ps"])
            self.assertLess(curve["tt_ratio_hop_ps"], hi)
            self.assertEqual(lo < tt < hi, name == "tt")
            connected = curve["stage_6_hop_pct"]["100"]
            self.assertLess(connected["predicted_span_ps"], connected["cascade_span_ps"])
            self.assertLess(connected["cascade_span_ps"], curve["hop_ps"])
        ss = result["curves"]["ss"]["stage_6_hop_pct"]
        self.assertTrue(ss["115"]["in_isolated_2pct_range"])
        self.assertFalse(ss["120"]["in_isolated_2pct_range"])
        self.assertLess(ss["120"]["cascade_span_ps"], ss["115"]["cascade_span_ps"])
        self.assertGreater(abs(ss["120"]["cascade_mean_drift_ps"]),
                           abs(ss["115"]["cascade_mean_drift_ps"]))


if __name__ == "__main__":
    unittest.main()
