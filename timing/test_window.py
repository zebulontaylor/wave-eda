import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from .window import solve
else:
    from window import solve


HERE = Path(__file__).resolve().parent
BALANCED = HERE / "examples/balanced.json"
COLLISION = HERE / "examples/collision.json"


def endpoint_only(early=8, late=12, setup=2, hold=1, uncertainty=0):
    pin = dict(name="q", early_ps=early, late_ps=late, setup_ps=setup, hold_ps=hold)
    return dict(corners=[dict(name="tt", endpoints=[pin])], uncertainty_ps=uncertainty)


class WindowTests(unittest.TestCase):
    def test_shared_bounds_and_slack(self):
        data = json.loads(BALANCED.read_text())
        result = solve(data, 2, period_ps=525)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["min_period_ps"], 500)
        self.assertEqual(result["max_period_ps"], 550)
        self.assertEqual(result["capture_ps"], 1050)
        self.assertEqual(result["worst_check"], "hold")
        self.assertEqual(result["checks"], {
            "setup": dict(corner="slow", node="result/D", slack_ps=50),
            "hold": dict(corner="fast", node="result/D", slack_ps=25),
            "internal": dict(corner="slow", node="merge/Y", slack_ps=65),
        })
        for t, ok in [(499, False), (500, True), (550, True), (551, False)]:
            result = solve(data, 2, period_ps=t)
            self.assertTrue(result["window_feasible"])
            self.assertEqual(result["feasible"], ok)

    def test_internal_failure_hidden_by_endpoints(self):
        data = json.loads(COLLISION.read_text())
        result = solve(data, 2, period_ps=550)
        self.assertFalse(result["window_feasible"])
        self.assertEqual(result["min_period_ps"], 560)
        self.assertEqual(result["max_period_ps"], 550)
        self.assertEqual(result["checks"]["internal"]["slack_ps"], -10)
        for corner in data["corners"]:
            del corner["internal"]
        result = solve(data, 2, period_ps=550)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["evidence"], "endpoints_only")
        self.assertNotIn("internal", result["checks"])

    def test_phase_at_fixed_period(self):
        balanced = json.loads(BALANCED.read_text())
        result = solve(balanced, 2, period_ps=490)
        self.assertFalse(result["feasible"])
        self.assertEqual(result["min_period_any_phase_ps"], 460)
        self.assertEqual(result["phase_window"], {
            "min_phase_ps": 20, "max_phase_ps": 60, "feasible": True,
        })
        for phase, ok in [(19, False), (20, True), (60, True), (61, False)]:
            self.assertEqual(solve(balanced, 2, phase, 490)["feasible"], ok)
        collision = json.loads(COLLISION.read_text())
        self.assertFalse(solve(collision, 2, period_ps=490)["phase_window"]["feasible"])
        self.assertEqual(solve(collision, 2)["min_period_any_phase_ps"], 560)
        self.assertEqual(solve(endpoint_only(), 2)["min_period_any_phase_ps"], 7)
        self.assertFalse(solve(endpoint_only(), 2, period_ps=6)["phase_window"]["feasible"])

    def test_no_common_period_despite_per_corner_success(self):
        data = json.loads(BALANCED.read_text())
        data["corners"][1]["endpoints"][0]["early_ps"] = 535
        for corner in data["corners"]:
            self.assertTrue(solve(dict(data, corners=[corner]), 2)["feasible"])
        self.assertFalse(solve(data, 2)["window_feasible"])

    def test_single_cycle_hold_is_period_independent(self):
        data = endpoint_only(early=1)
        self.assertTrue(solve(data, 1)["feasible"])
        self.assertIsNone(solve(data, 1)["max_period_ps"])
        result = solve(data, 1, phase_ps=1, period_ps=10000)
        self.assertFalse(result["window_feasible"])
        self.assertEqual(result["checks"]["hold"]["slack_ps"], -1)

    def test_multiple_pins_and_signed_checks(self):
        data = endpoint_only(early=9, late=17, setup=-2, hold=-2)
        data["corners"][0]["endpoints"].append(
            dict(name="r", early_ps=9, late_ps=10, setup_ps=0, hold_ps=1)
        )
        result = solve(data, 2)
        self.assertEqual(result["checks"]["setup"]["node"], "q")
        self.assertEqual(result["checks"]["hold"]["node"], "r")
        self.assertEqual(result["min_period_ps"], 8)
        self.assertEqual(result["max_period_ps"], 8)
        self.assertTrue(result["feasible"])

    def test_against_direct_arrival_checks(self):
        # Enumerate the original inequalities independently of interval arithmetic.
        data = endpoint_only(early=14, late=18, setup=1, hold=-1, uncertainty=1)
        data["corners"][0]["internal"] = [
            dict(name="n", early_ps=4, late_ps=7, guard_ps=1)
        ]
        for k in range(1, 6):
            for phase in range(-5, 18):
                result = solve(data, k, phase)
                passing = []
                for t in range(1, 31):
                    capture = k * t + phase
                    ok = 18 + 1 + 1 <= capture and capture - 1 + 1 <= t + 14
                    ok = ok and 7 + 1 + 1 <= t + 4
                    self.assertEqual(solve(data, k, phase, t)["feasible"], ok, (k, phase, t))
                    if ok:
                        passing.append(t)
                self.assertEqual(result["window_feasible"], bool(passing))
                self.assertEqual(result["feasible"], bool(passing))
                if passing:
                    self.assertEqual(result["min_period_ps"], passing[0])
                    if k > 1:
                        self.assertEqual(result["max_period_ps"], passing[-1])

    def test_nonpositive_capture_with_negative_setup(self):
        data = endpoint_only(early=1, late=2, setup=-3)
        result = solve(data, 1, phase_ps=-2, period_ps=2)
        self.assertFalse(result["feasible"])
        self.assertEqual(result["min_period_ps"], 3)
        self.assertEqual(result["worst_check"], "positive_capture")

    def test_invalid_inputs(self):
        good = endpoint_only()
        corner = good["corners"][0]
        pin = corner["endpoints"][0]
        invalid = [
            {}, dict(good, corners=[]), dict(good, corners=[corner, corner]),
            dict(good, extra=1), dict(good, uncertainty_ps=-1),
            endpoint_only(early=-1), endpoint_only(early=13),
            endpoint_only(hold=True), endpoint_only(setup=0.5),
            endpoint_only(late=None), endpoint_only(early="2"),
        ]
        for bad in [dict(corner, name=" "), dict(corner, internal=None),
                    dict(corner, endpoints=[]), dict(corner, endpoints=[pin, pin]),
                    dict(corner, internal=[dict(name="x", early_ps=0, late_ps=2, guard_ps=-1)])]:
            invalid.append(dict(good, corners=[bad]))
        for change in [dict(endpoints=[dict(pin, name="other")]),
                       dict(internal=[dict(name="x", early_ps=0, late_ps=2, guard_ps=1)])]:
            invalid.append(dict(good, corners=[corner, dict(corner, name="ss", **change)]))
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                solve(data, 2)
        for args in [(0,), (1.5,), (2, True), (1, 0, 0)]:
            with self.assertRaises(ValueError):
                solve(good, *args)

    def test_cli(self):
        def run(path):
            return subprocess.run([sys.executable, str(HERE / "window.py"), str(path),
                                   "--cycles", "2", "--phase-ps", "0"],
                                  text=True, capture_output=True)

        for path, code in [(BALANCED, 0), (COLLISION, 1)]:
            proc = run(path)
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["feasible"], code == 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for body in ['{"corners": [], "corners": []}', '{']:
                path.write_text(body)
                proc = run(path)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("error:", proc.stderr)
                self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
