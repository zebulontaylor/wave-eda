import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).with_name("check_wave.py")


class CheckWaveTests(unittest.TestCase):
    def run_checker(self, body, **overrides):
        manifest = {"top": "dut", "clock": "clk", "launch": ["a"], "capture": ["y"]}
        manifest.update(overrides)
        with tempfile.TemporaryDirectory() as directory:
            spec = Path(directory) / "wave.json"
            spec.write_text(json.dumps(manifest))
            rtl = Path(directory) / "dut.sv"
            rtl.write_text(f"""
                module dut(input logic clk, other, input logic [1:0] a, output logic y);
                    logic [1:0] q;
                    always_ff @(posedge clk) q <= a;
                    {body}
                endmodule
            """)
            return subprocess.run(
                [sys.executable, CHECKER, spec, rtl], capture_output=True, text=True
            )

    def test_registered_reduction(self):
        result = self.run_checker("""
            logic sideband;
            always_ff @(posedge clk) begin
                sideband <= other;
                y <= ^q;
            end
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 launch bits, 1 capture bit", result.stdout)

    def test_rejects_invalid_cones(self):
        cases = {
            "raw input a[0]": "always_ff @(posedge clk) y <= ^q ^ a[0];",
            "direct register bypass": "always_ff @(posedge clk) y <= q[0];",
            "unexpected state at middle": """
                logic middle;
                always_ff @(posedge clk) begin
                    middle <= ^q;
                    y <= ~middle;
                end
            """,
            "expected posedge clk": "always_ff @(posedge other) y <= ^q;",
            "raw input other": "always_ff @(posedge clk) y <= other ? ^q : ~^q;",
            "expected a rising-edge capture flop": "assign y = ^q;",
            "a[1]: no launch path": "always_ff @(posedge clk) y <= ~q[0];",
            "unsupported $_DLATCH_P_": """
                logic held;
                always_latch if (other) held <= ^q;
                always_ff @(posedge clk) y <= ~held;
            """,
        }
        for diagnostic, body in cases.items():
            with self.subTest(diagnostic=diagnostic):
                result = self.run_checker(body)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)

    def test_rejects_bad_manifest(self):
        result = self.run_checker("assign y = ^q;", launch=["a", "a"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("ports must be distinct", result.stderr)
