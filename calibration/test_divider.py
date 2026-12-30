from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from .divider import select
else:
    from divider import select


HERE = Path(__file__).resolve().parent
BALANCED = (HERE.parent / "timing/examples/balanced.json").read_bytes()


def encode(obj):
    return json.dumps(obj).encode()


def summary(timing, floors):
    return {"sha256": {"timing.json": sha256(timing).hexdigest()}, "routed": True, "flops": 2,
            "corners": {name: {"pulse": {"min_period_ps": floor, "checks": 4},
                               "slew_or_cap_violations": False} for name, floor in floors.items()}}


class DividerTests(unittest.TestCase):
    def test_edges_and_interior(self):
        result = select(BALANCED, tick_ps=5, jitter_ps=0, drift_ppm=0)
        fixed = result["fixed"]
        self.assertFalse(result["pulse_checked"])
        self.assertEqual(fixed["divisors"], [100, 102, 104, 106, 108, 110])
        self.assertEqual(fixed["fastest"]["period_ps"], 500)
        self.assertEqual(fixed["interior"]["period_ps"], 520)  # same margin as 530
        self.assertEqual(fixed["interior"]["period_margin_ps"], 20)

    def test_extra_error_rounds_up_and_hurts_both_edges(self):
        fixed = select(BALANCED, tick_ps=5)["fixed"]
        self.assertEqual(fixed["divisors"], [102, 104, 106, 108])
        point = fixed["fastest"]
        self.assertEqual((point["short_ps"], point["long_ps"]), (504, 516))
        slacks = {key: check["slack_ps"] for key, check in point["checks"].items()}
        self.assertEqual(slacks, dict(setup=8, hold=34, internal=44))
        self.assertEqual(select(BALANCED, tick_ps=5, jitter_ps=20)["fixed"]["rejected_by"],
                         "clock_guards")

    def test_pulse_width_uses_short_half_period(self):
        report = summary(BALANCED, {"fast": 100, "slow": 508})
        fixed = select(BALANCED, summary=encode(report), tick_ps=5)["fixed"]
        self.assertEqual(fixed["fastest"]["short_half_ps"], 254)
        self.assertEqual(fixed["fastest"]["period_ps"], 520)
        self.assertEqual(fixed["fastest"]["period_margin_ps"], 0)
        report["corners"]["slow"]["pulse"]["min_period_ps"] = 509
        self.assertEqual(select(BALANCED, summary=encode(report), tick_ps=5)
                         ["fixed"]["fastest"]["period_ps"], 530)
        report["corners"]["slow"]["pulse"]["min_period_ps"] = 551
        result = select(BALANCED, summary=encode(report), tick_ps=5)
        self.assertEqual(result["fixed"]["rejected_by"], "pulse")
        self.assertTrue(result["calibrated_feasible"])

    def test_multi_layout_summary(self):
        report = summary(BALANCED, {"fast": 100, "slow": 508})
        combined = encode({"layouts": {"example": report}})
        result = select(BALANCED, summary=combined, layout="example", tick_ps=5)
        self.assertTrue(result["pulse_checked"])
        self.assertEqual(result["fixed"]["pulse_min_period_ps"], 508)
        with self.assertRaises(ValueError):
            select(BALANCED, layout="example")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            select(BALANCED + b" ", summary=combined, layout="example")

    def test_nonempty_window_missed_by_grid_or_range(self):
        for opts in (dict(tick_ps=60), dict(tick_ps=5, max_divisor=98)):
            result = select(BALANCED, **opts, jitter_ps=0, drift_ppm=0)
            self.assertEqual(result["fixed"]["rejected_by"], "divider_range_or_step")
        self.assertEqual(select(BALANCED, tick_ps=5, max_divisor=100, jitter_ps=0, drift_ppm=0)
                         ["fixed"]["divisors"], [100])

    def test_disjoint_and_internal_failure(self):
        data = json.loads(BALANCED)
        data["corners"][1]["endpoints"][0]["early_ps"] = 535
        result = select(encode(data), tick_ps=10)
        self.assertTrue(result["calibrated_feasible"])
        self.assertEqual(result["fixed"]["rejected_by"], "timing")
        data["corners"][0]["internal"][0]["guard_ps"] = 300
        self.assertFalse(select(encode(data), tick_ps=10)["calibrated_feasible"])

    def test_against_duration_bounds(self):
        # Evaluate the fixture's original inequalities without the period solver.
        floors = {"fast": 509, "slow": 505}
        report = encode(summary(BALANCED, floors))
        for k in (1, 2):
            for tick in (5, 12, 50):
                for jitter in (0, 5, 30):
                    result = select(BALANCED, summary=report, cycles=k, tick_ps=tick,
                                    jitter_ps=jitter, drift_ppm=2500)
                    passing = []
                    for d in range(2, 257, 2):
                        period = d * tick
                        error = jitter + (period + 399) // 400
                        pulse = period // 2 - jitter - (period // 2 + 399) // 400
                        if (k * (period - error) >= 930 + 50 + 20
                                and (k - 1) * (period + error) <= 590 - 20 - 20
                                and period - error >= 670 - 270 + 40 + 20
                                and 2 * pulse >= max(floors.values())):
                            passing.append(d)
                    self.assertEqual(result["fixed"]["divisors"], passing)
                    codes = [set(c["divisors"]) for c in result["per_corner"].values()]
                    self.assertEqual(set.intersection(*codes), set(passing))

    def test_registered_hold_is_period_independent(self):
        data = json.loads(BALANCED)
        for corner in data["corners"]:
            del corner["internal"]
        with self.assertRaisesRegex(ValueError, "internal"):
            select(encode(data))
        fixed = select(encode(data), cycles=1)["fixed"]
        self.assertEqual(fixed["fastest"]["period_ps"], 1200)
        self.assertIsNone(fixed["max_period_ps"])
        self.assertIsNone(fixed["interior"])
        data["corners"][1]["endpoints"][0]["hold_ps"] = 571
        self.assertEqual(select(encode(data), cycles=1)["fixed"]["rejected_by"], "timing")

    def test_reject_invalid_clocks_and_summaries(self):
        for opts in (dict(cycles=3), dict(tick_ps=0), dict(tick_ps=True), dict(max_divisor=257),
                     dict(max_divisor=7), dict(jitter_ps=-1), dict(drift_ppm=1_000_000)):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                select(BALANCED, **opts)
        report = summary(BALANCED, {"slow": 500, "fast": 200})
        for bad in (dict(report, routed=False), dict(report, flops=1), dict(report, corners={}),
                    dict(report, sha256={"timing.json": "unrelated"}),
                    summary(BALANCED, {"slow": True, "fast": 200})):
            with self.assertRaises(ValueError):
                select(BALANCED, summary=encode(bad))
        report["corners"]["slow"]["slew_or_cap_violations"] = True
        with self.assertRaises(ValueError):
            select(BALANCED, summary=encode(report))

    def test_cli(self):
        cmd = [sys.executable, str(HERE / "divider.py"), str(HERE.parent / "timing/examples/balanced.json")]
        for args, code in [([], 2), (["--timing-only"], 1), (["--timing-only", "--tick-ps", "5"], 0)]:
            proc = subprocess.run(cmd + args, capture_output=True, text=True)
            self.assertEqual(proc.returncode, code, proc.stderr)
            if code != 2:
                self.assertFalse(json.loads(proc.stdout)["pulse_checked"])

    def test_cli_requires_explicit_calibration(self):
        data = json.loads(BALANCED)
        data["corners"][1]["endpoints"][0]["early_ps"] = 535
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "timing.json"
            path.write_bytes(encode(data))
            cmd = [sys.executable, str(HERE / "divider.py"), str(path), "--tick-ps", "10", "--timing-only"]
            fixed = subprocess.run(cmd, capture_output=True)
            calibrated = subprocess.run(cmd + ["--require", "calibrated"], capture_output=True)
            self.assertEqual(fixed.returncode, 1, fixed.stderr)
            self.assertEqual(calibrated.returncode, 0, calibrated.stderr)
            self.assertEqual(fixed.stdout, calibrated.stdout)


if __name__ == "__main__":
    unittest.main()
