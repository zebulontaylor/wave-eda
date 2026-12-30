"""Cross-check mapper selection, word-level certificates and export failure behavior."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import Netlist, Rail, Region, balance, compile_region, map_region
from . import pipeline
from .prove import EQUATIONS, prove, prove_cells, validate, validate_netlist


HERE = Path(__file__).resolve().parent


class Contracts(unittest.TestCase):
    def test_early_receivers_require_explicit_lead(self):
        graph = dict(name="chain", launch=["x"], inputs=[0], capture=["y", "z"],
                     depth=3, outputs=[1, 3], output_invert=[False, True],
                     nodes=[dict(id=i, op="sbuf", args=[i-1], invert=[False], level=i)
                            for i in range(1, 4)])
        with self.assertRaisesRegex(ValueError, "invalid edge"):
            validate(graph)
        validate(dict(graph, capture_lead=2))
        for lead in (1, 3, True, -1):
            with self.subTest(lead=lead), self.assertRaises(ValueError):
                validate(dict(graph, capture_lead=lead))
        with self.assertRaisesRegex(ValueError, "invalid edge"):
            validate(dict(graph, capture_lead=2, depth=2, nodes=graph["nodes"][:2], outputs=[0, 2]))
        with self.assertRaisesRegex(ValueError, "requires --duplicate"):
            pipeline.build(None, capture_lead=1)

    def test_mapper_diagnostics(self):
        ports = SimpleNamespace(launch=["a", "b"], capture=["y"])
        for op, args, error in [
            ("sfoo", [Rail(0), Rail(1)], "unsupported mapped cell"),
            ("sand", [Rail(0)], "expected 2 inputs"),
            ("sand", [Rail(0), Rail(2)], "invalid rail"),
            ("sand", [Rail(0), Rail(1, 1)], "invalid rail"),
        ]:
            with self.subTest(op=op, args=args):
                with self.assertRaisesRegex(ValueError, error):
                    validate_netlist(ports, Netlist({2: (op, args)}, [Rail(2)]))

    def test_custom_mapper_with_inverted_buffer(self):
        ports = SimpleNamespace(manifest={"top": "inv"}, launch=["a"], capture=["y"])
        net = Netlist({1: ("sbuf", [~Rail(0)])}, [Rail(1)])
        graph = map_region(ports, mapper=lambda _: net, optimize=True)
        self.assertEqual(graph["output_invert"], [True])
        self.assertEqual(graph["nodes"][0]["invert"], [False])

    def test_nonfinite_cost_is_rejected(self):
        g = balance("invert", ["a"], ["z"], {}, [~Rail(0)])
        with self.assertRaisesRegex(ValueError, "finite"):
            pipeline.rank([dict(graph_sha256="a")], {"a": g}, lambda g: [float("nan")], True)


@unittest.skipUnless(shutil.which("yosys"), "Yosys required for RTL proof")
class Compile(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.report = self.root / "selection.json"
        self.rtl = self.root / "miter.sv"

    def test_deterministic_ranking_without_physical_checkout(self):
        with patch.object(pipeline, "PHYSICAL", self.root):
            def run():
                g = compile_region(HERE/"add32.json", [HERE/"add32.sv"],
                                   mapper="auto", scheduler="auto",
                                   report=self.report, emit_rtl=self.rtl)
                return g, self.report.read_bytes(), self.rtl.read_bytes()

            graph, raw, miter = run()
            self.assertEqual((graph, raw, miter), run())
        data = json.loads(raw)
        self.assertEqual(data["score"], "cells")
        self.assertIn("fallback", data)
        self.assertEqual(data["graph_sha256"], pipeline.digest(graph))
        self.assertIn("prefix.brent_kung.", data["selected"])
        self.assertEqual(data["proof"], "RTL SAT")
        self.assertIn(b"add32_wave rtl", miter)
        selected, = (r for r in data["candidates"] if r["status"] == "selected")
        other = [r for r in data["candidates"] if r["mapper"] == "arithmetic"]
        self.assertTrue(all(selected["depth"] < r["depth"] for r in other))

    def test_uneven_prefix_and_intermediate_wrap(self):
        src = self.root/"mixed.sv"
        src.write_text("""
            module mixed(input clk, input [12:0] a, input [4:0] b, input c, output reg [12:0] y);
                reg [12:0] aq;
                reg [4:0] bq;
                reg cq;
                always @(posedge clk) begin
                    aq <= a;
                    bq <= b;
                    cq <= c;
                    y <= aq + bq + cq;
                end
            endmodule
        """)
        manifest = self.root/"ports.json"
        manifest.write_text(json.dumps(dict(top="mixed", clock="clk", launch=["b", "a", "c"],
                                            capture=["y"])))
        with self.assertRaisesRegex(ValueError, "operand requires a bit-level proof"):
            compile_region(manifest, [src], mapper="prefix", scheduler="relay")
        wrapped = compile_region(manifest, [src], mapper="auto", scheduler="relay", score="cells")
        self.assertEqual(len(wrapped["outputs"]), 13)
        low = compile_region(manifest, [src], mapper="increment", scheduler="relay")
        self.assertEqual(len(low["outputs"]), 13)
        src.write_text(src.read_text().replace("output reg [12:0]", "output reg [13:0]"))
        g = compile_region(manifest, [src], mapper="prefix", scheduler="relay")
        self.assertEqual(g["launch"][:2], ["b[0]", "b[1]"])
        self.assertEqual(len(g["outputs"]), 14)

    def test_arithmetic_and_full_rtl_agree(self):
        for name in ("add8", "add32"):
            with self.subTest(name=name):
                r = Region.read(HERE/f"{name}.json", [HERE/f"{name}.sv"])
                graph, method = pipeline.build(r, mapper="arithmetic", scheduler="relay")
                self.assertIn("weighted", method)
                prove(graph, r.manifest, r.module, r.sources)

    def test_duplicate_proof_and_report(self):
        path = self.root / "bank.sv"
        manifest = self.root / "region.json"
        manifest.write_text(json.dumps(dict(top="bank", clock="clk",
                                            launch=["x", "s"], capture=["y"])))
        path.write_text("""
            module bank(input clk, input [15:0] x, input s, output reg [15:0] y);
                reg [15:0] a;
                reg b;
                always @(posedge clk) begin
                    a <= x;
                    b <= s;
                    y <= a ^ {16{b}};
                end
            endmodule
        """)
        graph = compile_region(manifest, [path], duplicate=True, report=self.report, emit_rtl=self.rtl)
        report = json.loads(self.report.read_bytes())
        self.assertIn("launch equivalence", report["proof"])
        self.assertEqual(report["graph_sha256"], pipeline.digest(graph))
        self.assertEqual(report["duplication"]["input_bits"], graph["input_bits"])
        self.assertGreater(len(graph["inputs"]), 17)
        self.assertIn("input [16:0] word", self.rtl.read_text())

    def test_corrupt_selected_graph_stops_export(self):
        def swapped(region, net):
            g = balance(region.manifest["top"], region.launch, region.capture, *net)
            g["output_invert"][0] = True
            return g

        with self.assertRaises(subprocess.CalledProcessError) as exc:
            compile_region(HERE/"add8.json", [HERE/"add8.sv"], mapper="arithmetic",
                           scheduler=swapped, report=self.report, emit_rtl=self.rtl)
        self.assertIn("proof did fail", exc.exception.stderr)
        self.assertFalse(self.rtl.exists())
        failure = json.loads(self.report.read_text())
        self.assertEqual(failure["proof"], "failed")
        self.assertEqual(failure["candidates"][0]["status"], "rejected")

    def test_corrupt_primitive_fails_cell_proof(self):
        with patch.dict(EQUATIONS, {"smaj": (EQUATIONS["smaj"][0], "af")}):
            with self.assertRaises(subprocess.CalledProcessError) as exc:
                prove_cells()
        self.assertIn("proof did fail", exc.exception.stderr)

    def test_masked_prefix_and_subtract(self):
        path = self.root / "select.sv"
        manifest = self.root / "region.json"
        manifest.write_text(json.dumps(dict(top="select_arith", clock="clk",
                                            launch=["x", "y", "s"], capture=["z"])))
        template = """
            module select_arith(input clk, input [8:0] x, y, input s, output reg [8:0] z);
                reg [8:0] a, b;
                reg mask;
                always @(posedge clk) begin
                    a <= x;
                    b <= y;
                    mask <= s;
                    z <= EXPR;
                end
            endmodule
        """
        for mapper in ("prefix", "increment"):
            for expr in ("a + (b ^ {9{mask}}) + mask", "a - (b & {9{mask}})",
                         "(a | {9{mask}}) + (b ~^ 9'h155)"):
                with self.subTest(expr=expr, mapper=mapper):
                    path.write_text(template.replace("EXPR", expr))
                    graph = compile_region(manifest, [path], mapper=mapper, scheduler="relay")
                    self.assertEqual(len(graph["outputs"]), 9)

    def test_carry_increment_reduces_wide_alignment(self):
        region = Region.read(HERE/"add32.json", [HERE/"add32.sv"])
        for options in ({}, {"duplicate": True, "capture_lead": 2}):
            with self.subTest(**options):
                a, b = [pipeline.build(region, mapper=kind, scheduler="relay", **options)[0]
                        for kind in ("prefix", "increment")]
                self.assertEqual(b["depth"], a["depth"])
                self.assertLess(len(b["nodes"]), len(a["nodes"]))
                def relays(g):
                    return sum(n["op"] == "sbuf" for n in g["nodes"])
                self.assertLess(relays(b), relays(a))

    def test_prefix_product_certificate(self):
        from .prefix_product import certify

        path = self.root / "product.sv"
        manifest = self.root / "region.json"
        manifest.write_text(json.dumps(dict(top="product", clock="clk",
                                            launch=["x", "y"], capture=["p"])))
        path.write_text("""
            module product(input clk, input [2:0] x, input [4:0] y, output reg [7:0] p);
                reg [2:0] a;
                reg [4:0] b;
                always @(posedge clk) begin
                    a <= x;
                    b <= y;
                    p <= a * b;
                end
            endmodule
        """)
        region = Region.read(manifest, [path])
        graph, method = pipeline.build(region, mapper="prefix_product", scheduler="relay")
        self.assertIn("prefix", method)
        prove(graph, region.manifest, region.module, region.sources)
        graph["output_invert"][0] = True
        with self.assertRaisesRegex(ValueError, "differs from the witness"):
            certify(region, graph)
