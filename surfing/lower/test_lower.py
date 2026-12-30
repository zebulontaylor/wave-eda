from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from frontend import check_wave
from . import Rail, balance, lower
from .examples import BURSTS, vectors
from .prove import prove, validate


HERE = Path(__file__).resolve().parent
EDA = HERE.parents[1]
RTL = EDA.parent / "wave-array/rtl"


class GraphTests(unittest.TestCase):
    def test_vectors(self):
        for name, (ni, no, *_) in BURSTS.items():
            with self.subTest(top=name):
                seen = set()
                for holdout in (False, True):
                    rows = [tuple(int(x, 16) for x in line.split())
                            for line in vectors(name, holdout).splitlines()]
                    self.assertEqual(len(rows), 6)
                    self.assertTrue(all(0 <= x < 1 << ni for x, _ in rows))
                    self.assertTrue(seen.isdisjoint(x for x, _ in rows))
                    seen.update(x for x, _ in rows)
                    self.assertTrue(any(x ^ y == (1 << no) - 1
                                        for (_, x), (_, y) in zip(rows, rows[1:])))

    def test_odd_fanout_and_guardrails(self):
        g = balance("example", ["a", "b"], list("pqrst"),
                    {2: ("sand", [Rail(0), Rail(1)])}, [Rail(2)]*4 + [~Rail(2)])
        validate(g)
        self.assertEqual(g["depth"], 3)
        self.assertEqual(g["output_invert"], [False]*4 + [True])
        with self.assertRaisesRegex(ValueError, "fanout"):
            validate(dict(g, outputs=[g["outputs"][0]]*5))
        with self.assertRaisesRegex(ValueError, "polarity"):
            validate(dict(g, output_invert=[0]*5))
        with self.assertRaisesRegex(ValueError, "invalid edge"):
            validate(dict(g, outputs=[0]*5))

    def test_inversion_only_still_has_a_stage(self):
        g = balance("inverse", ["a"], ["z"], {}, [~Rail(0)])
        validate(g)
        self.assertEqual(g["depth"], 1)
        self.assertEqual(g["nodes"][0]["op"], "sbuf")
        self.assertEqual(g["output_invert"], [True])


@unittest.skipUnless(shutil.which("yosys"), "Yosys required for RTL proof")
class RTLTests(unittest.TestCase):
    def test_registered_examples(self):
        for top in BURSTS:
            with self.subTest(top=top):
                stem = top.removesuffix("_wave")
                manifest = check_wave.read_manifest((HERE if stem == "add8" else EDA/"frontend")
                                                    / f"{stem}.json")
                sources = [(HERE if stem == "add8" else RTL)/f"{stem}.sv"]
                module = check_wave.elaborate(top, sources)
                basic = lower(module, manifest)
                optimized = lower(module, manifest, optimize=True)
                for g in (basic, optimized):
                    prove(g, manifest, module, sources)
                self.assertLess(len(optimized["nodes"]), len(basic["nodes"]))
                self.assertNotIn("sxor3", {n["op"] for n in basic["nodes"]})
                self.assertIn("sxor3", {n["op"] for n in optimized["nodes"]})

    def test_mux_ties_swaps_and_bus_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"mixed.sv"
            path.write_text("""
                module mixed(input clk, s, input [0:1] a, input [4:3] b,
                             output reg [1:0] y, output reg z);
                    reg [0:1] aq;
                    reg [4:3] bq;
                    reg sel;
                    always @(posedge clk) begin
                        aq <= a;
                        bq <= b;
                        sel <= s;
                        y[1] <= (sel ? 1'b1 : aq[0]) ^ bq[4];
                        y[0] <= (sel ? aq[1] : 1'b0) ^ bq[3];
                        z <= ~(aq[1] ^ bq[4]) | (sel ? bq[3] : aq[0]);
                    end
                endmodule
            """)
            manifest = dict(top="mixed", clock="clk", launch=["b", "s", "a"], capture=["z", "y"])
            module = check_wave.elaborate("mixed", [path])
            for optimize in (False, True):
                g = lower(module, manifest, optimize=optimize)
                self.assertEqual(g["launch"], ["b[3]", "b[4]", "s", "a[1]", "a[0]"])
                self.assertEqual(g["capture"], ["z", "y[0]", "y[1]"])
                self.assertTrue(any(g["output_invert"]))
                prove(g, manifest, module, [path])
            g["output_invert"][0] = not g["output_invert"][0]
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                prove(g, manifest, module, [path])
            self.assertIn("proof did fail", failure.exception.stderr)

    def test_reject_midpoint_register(self):
        manifest = check_wave.read_manifest(EDA/"frontend/parity.json")
        manifest["top"] = "parity_pipe"
        module = check_wave.elaborate("parity_pipe", [RTL/"parity.sv"])
        with self.assertRaisesRegex(ValueError, "unexpected state"):
            lower(module, manifest)
