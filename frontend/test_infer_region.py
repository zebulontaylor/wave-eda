import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import check_wave, infer_region
else:
    import check_wave
    import infer_region


EDA = Path(__file__).resolve().parents[1]
EXAMPLE = """
    module palette(input [3:5] zebra, output logic [8:6] upper, input step,
                   input [4:2] alpha, output logic [5:7] lower);
        logic [2:0] x, y;
        always_ff @(posedge step) begin
            x <= zebra;
            y <= alpha;
            upper <= x ^ y;
            lower <= x & y;
        end
    endmodule
"""


class InferRegionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.source = self.out / "new block.sv"

    def run_module(self, module, *args):
        return subprocess.run([sys.executable, "-B", "-m", module, *args],
                              cwd=EDA, capture_output=True, text=True)

    def test_packed_order_and_rtl_proof(self):
        self.source.write_text(EXAMPLE)
        manifest = self.out / "design/manifest.json"
        result = self.run_module("frontend.infer_region", "--out", manifest, self.source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(check_wave.read_manifest(manifest), dict(
            top="palette", clock="step", launch=["zebra", "alpha"], capture=["upper", "lower"]))
        proof = self.run_module("surfing.lower", manifest, self.source, "--out", self.out)
        self.assertEqual(proof.returncode, 0, proof.stderr)
        graph = json.loads((self.out / "palette.json").read_text())
        self.assertEqual(graph["launch"], ["zebra[5]", "zebra[4]", "zebra[3]",
                                           "alpha[2]", "alpha[3]", "alpha[4]"])
        self.assertEqual(graph["capture"], ["upper[6]", "upper[7]", "upper[8]",
                                            "lower[7]", "lower[6]", "lower[5]"])

    def test_parameterized_child(self):
        child = self.out / "reduce.sv"
        child.write_text("""
            module fold #(parameter W=1)(input [W-1:0] a, output y);
                assign y = ^a;
            endmodule
        """)
        self.source.write_text("""
            module all_bits(input [6:0] z, input edge_in, output logic parity);
                logic [6:0] q;
                wire r;
                fold #(.W(7)) f(q, r);
                always_ff @(posedge edge_in) begin q <= z; parity <= r; end
            endmodule
        """)
        manifest = infer_region.infer_manifest([self.source, child])
        self.assertEqual(manifest, dict(top="all_bits", clock="edge_in",
                                        launch=["z"], capture=["parity"]))

    def test_ambiguous_roots_require_top_before_export(self):
        self.source.write_text("(* top *)" + EXAMPLE + EXAMPLE.replace("palette", "other"))
        manifest = self.out / "manifest.json"
        error = self.run_module("frontend.infer_region", self.source, "--out", manifest)
        self.assertNotEqual(error.returncode, 0)
        self.assertRegex(error.stderr, "other, palette.*--top")
        self.assertFalse(manifest.exists())
        chosen = self.run_module("frontend.infer_region", "--top", "other", self.source)
        self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.assertEqual(json.loads(chosen.stdout)["top"], "other")
        with self.assertRaisesRegex(ValueError, "simple identifier"):
            infer_region.infer_manifest([self.source], top="palette; proc")

    def test_refuse_output_aliasing_source(self):
        self.source.write_text(EXAMPLE)
        alias = self.out / "alias.json"
        alias.symlink_to(self.source)
        error = self.run_module("frontend.infer_region", self.source, "--out", alias)
        self.assertNotEqual(error.returncode, 0)
        self.assertIn("paths must be distinct", error.stderr)
        self.assertEqual(self.source.read_text(), EXAMPLE)

    def test_reject_partial_or_controlled_banks(self):
        cases = [
            ("multiple clocks", "always_ff @(posedge extra) done <= ^q;"),
            ("reset or enable", "always_ff @(posedge p) if (extra) done <= ^q;"),
            ("reset or enable", "always_ff @(posedge p) done <= extra ? 0 : ^q;"),
            ("reset or enable", "always_ff @(posedge p or posedge extra) "
                                "if (extra) done <= 0; else done <= ^q;"),
            ("rising-edge", "always_ff @(negedge p) done <= ^q;"),
            ("DLATCH", "always_latch if (extra) done <= ^q;"),
            ("capture flop", "assign done = ^q;"),
            ("raw input extra", "always_ff @(posedge p) done <= ^q ^ extra;"),
            ("direct register bypass", "always_ff @(posedge p) done <= q[0];"),
            ("unexpected state", "logic m; always_ff @(posedge p) begin m <= ^q; done <= ~m; end"),
            ("extra: no launch path", "always_ff @(posedge p) done <= ^q;"),
            (r"value\[1\]: no launch path", "always_ff @(posedge p) done <= ~q[0];"),
        ]
        for diagnostic, body in cases:
            with self.subTest(body=body):
                self.source.write_text(f"""
                    module dut(input p, input [1:0] value, input extra, output logic done);
                        logic [1:0] q;
                        always_ff @(posedge p) q <= value;
                        {body}
                    endmodule
                """)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    infer_region.infer_manifest([self.source], top="dut")

    def test_clock_must_be_one_direct_input(self):
        for decl, clock in [("input [1:0] p", "p[0]"), ("input p, e", "(p & e)")]:
            with self.subTest(clock=clock):
                rtl = EXAMPLE.replace("input step", decl)
                self.source.write_text(rtl.replace("posedge step", f"posedge {clock}"))
                with self.assertRaisesRegex(ValueError, "single-bit input clock"):
                    infer_region.infer_manifest([self.source])

    def test_reject_unregistered_or_aliased_ports(self):
        for port, body, diagnostic in [
            ("inout io", "", "inout ports"),
            ("output wire stray", "assign stray = ^x;", "stray: expected a rising-edge"),
            ("output wire [2:0] dup", "assign dup = lower;", "distinct signal bit"),
            ("input bad$name", "", "simple identifier"),
        ]:
            with self.subTest(port=port):
                rtl = EXAMPLE.replace("input step", f"input step, {port}")
                self.source.write_text(rtl.replace("endmodule", f"{body} endmodule"))
                with self.assertRaisesRegex(ValueError, diagnostic):
                    infer_region.infer_manifest([self.source])
        self.source.write_text("module f(input a, b, output y); assign y = a ^ b; endmodule")
        with self.assertRaisesRegex(ValueError, "no rising-edge registers"):
            infer_region.infer_manifest([self.source])

    def test_copy_option_preserves_undriven_wire_rejection(self):
        self.source.write_text("""
            module missing(input clk, input [1:0] data, output logic [1:0] result);
                logic [1:0] q;
                wire stray;
                always_ff @(posedge clk) begin q <= data; result <= {^q ^ stray, q[0]}; end
            endmodule
        """)
        path = self.out / "manifest.json"
        error = self.run_module("frontend.infer_region", "--allow-bypass", "--out", path, self.source)
        self.assertNotEqual(error.returncode, 0)
        self.assertIn("no driver", error.stderr)
        self.assertFalse(path.exists())

    def test_existing_manifests(self):
        rv = EDA.parent / "wave-rv32/surfing/exec/operation.sv"
        rtl = EDA.parent / "wave-array/rtl"
        for spec, sources, top, merge in [
            (EDA / "surfing/lower/add8.json", [EDA / "surfing/lower/add8.sv"], None, False),
            (rv.with_suffix(".json"), [rv], None, False),
            (EDA / "frontend/small_hd.json", [rtl / "small_hd.sv"], "small_hd_wave", False),
            (EDA / "frontend/tiledcsa.json", [rtl / "dot4csa.sv", rtl / "tiledcsa.sv"], None, True),
        ]:
            with self.subTest(spec=spec):
                if not all(p.exists() for p in sources):
                    self.skipTest("missing sibling checkout")
                self.assertEqual(infer_region.infer_manifest(sources, top=top, merge=merge),
                                 check_wave.read_manifest(spec))
                if merge:
                    with self.assertRaisesRegex(ValueError, "multiple launch flops"):
                        infer_region.infer_manifest(sources)
