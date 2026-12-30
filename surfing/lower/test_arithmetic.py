from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from . import Region, map_region
from .arithmetic import UnsupportedArithmetic, certify, mapper, terms
from .prove import prove, prove_cells


HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1] / "frontend"
RTL = HERE.parents[2] / "wave-array/rtl"


@unittest.skipUnless(shutil.which("yosys"), "Yosys required for RTL proof")
class ArithmeticTests(unittest.TestCase):
    def sample(self, width, result, expression, declarations=""):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        manifest = root / "ports.json"
        manifest.write_text(json.dumps(dict(top="sample", clock="clk", launch=["x"], capture=["y"])))
        rtl = root / "region.sv"
        rtl.write_text(f"""
            module sample(input clk, input [{width-1}:0] x, output reg [{result-1}:0] y);
                reg [{width-1}:0] q;
                {declarations}
                always @(posedge clk) begin
                    q <= x;
                    y <= {expression};
                end
            endmodule
        """)
        return Region.read(manifest, [rtl])

    def test_mac_and_tile(self):
        prove_cells()
        for stem, outputs in (("dot4", 1), ("tiled", 4)):
            with self.subTest(stem=stem):
                sources = [RTL / "dot4.sv"] + ([RTL / "tiled.sv"] if outputs > 1 else [])
                region = Region.read(FRONTEND / f"{stem}.json", sources)
                graph = map_region(region, mapper=mapper, scheduler="auto", optimize=True)
                counts = Counter(node["op"] for node in graph["nodes"])
                self.assertEqual(counts["sxor3"], outputs * 54)
                self.assertEqual(counts["smaj"], outputs * 54)
                self.assertEqual(counts["sand"], outputs * 70)
                self.assertEqual(counts["sxor"], outputs * 6)
                self.assertLess(len(graph["nodes"]), 400 * outputs)
                self.assertTrue(certify(region, graph))
                self.assertEqual(len(list(terms(region))), outputs)
                self.assertEqual(graph, map_region(region, mapper=mapper, scheduler="auto",
                                                   optimize=True))

    def test_uneven_inputs_and_non_power_of_two_lane_count(self):
        region = self.sample(22, 9, "q[2:0] * q[7:3] + q[12:8] * q[14:13] + q[17:15] * q[21:18]")
        graph = map_region(region, mapper=mapper, scheduler="relay")
        self.assertTrue(certify(region, graph))
        start, width, poly = next(terms(region))
        self.assertEqual((start, width, len(poly)), (0, 9, 37))
        self.assertEqual(poly[2, 7], 64)
        self.assertEqual(poly[12, 14], 32)
        self.assertEqual(poly[17, 21], 32)

    def test_signs_and_truncation_against_full_rtl_miter(self):
        for expr, width, declarations, supported in [
                ("q[2:0] * q[4:3]", 4, "", True),
                ("$signed(q[2:0]) * $signed(q[4:3])", 5, "", True),
                ("$signed(q[2:0]) * q[4:3]", 5, "", True),
                ("$signed(q[2:0]) + $signed(q[4:3])", 4, "", True),
                ("small_p + q[2:0]", 4, "wire [2:0] small_p = q[2:0] * q[4:3];", False),
                ("sum * q[4:3]", 5, "wire [2:0] sum = q[2:0] + q[4:3];", False)]:
            with self.subTest(expression=expr):
                region = self.sample(5, width, expr, declarations)
                graph = map_region(region, mapper=mapper, optimize=True)
                self.assertEqual(certify(region, graph), supported)
                prove(graph, region.manifest, region.module, region.sources)

    def test_shared_product_and_distinct_output_slices(self):
        region = self.sample(5, 11, "{p, p + {3'b000, q[2:0]}}",
                             "wire [4:0] p = q[2:0] * q[4:3];")
        graph = map_region(region, mapper=mapper, optimize=True)
        prove(graph, region.manifest, region.module, region.sources)

    def test_mutated_graph(self):
        region = Region.read(HERE / "add8.json", [HERE / "add8.sv"])
        graph = map_region(region, mapper=mapper)
        self.assertTrue(certify(region, graph))
        wrong = deepcopy(graph)
        wrong["outputs"][0], wrong["outputs"][1] = wrong["outputs"][1], wrong["outputs"][0]
        self.assertFalse(certify(region, wrong))
        for inversions in (graph["output_invert"], graph["nodes"][0]["invert"]):
            inversions[0] = True
            self.assertFalse(certify(region, graph))
            inversions[0] = False

        region = self.sample(4, 3, "q[0] * q[3:1]")
        graph = map_region(region, mapper=mapper)
        graph["outputs"].reverse()
        with self.assertRaisesRegex(ValueError, "arithmetic mismatch"):
            certify(region, graph)

    def test_unsupported_operation(self):
        region = self.sample(6, 3, "q[2:0] ^ q[5:3]")
        with self.assertRaisesRegex(UnsupportedArithmetic, "unsupported word-level cell"):
            mapper(region)
        graph = map_region(region, mapper="auto")
        self.assertFalse(certify(region, graph))
        prove(graph, region.manifest, region.module, region.sources)
