"""Check sparse parity factoring and its independent registered SAT comparisons."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from frontend.infer_region import infer_manifest
from . import Region
from .linear import certify, coefficients, grouped, network, prove_basis
from .pipeline import build, digest
from .prove import prove
from .schedule import scheduler


HERE = Path(__file__).resolve().parent
PRODUCTS = HERE.parents[2]/"wave-array/surfing/fec/eval/products/generate.py"


@unittest.skipUnless(shutil.which("yosys"), "Yosys required for RTL SAT")
class Linear(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def region(self, source):
        path = self.root/"ports.json"
        path.write_text(json.dumps(infer_manifest([source], allow_bypass=True)))
        return Region.read(path, [source], allow_bypass=True)

    def test_alpha_and_direct_copies(self):
        region = self.region(HERE/"alpha.sv")
        masks = [1 << ((i-1) % 10) for i in range(10)]
        masks[3] ^= 1 << 9
        self.assertEqual(coefficients(region), masks)
        g, _ = build(region, mapper="linear", scheduler="relay", duplicate=True)
        self.assertEqual(g["depth"], 1)
        self.assertEqual(sum(n["op"] == "sbuf" for n in g["nodes"]), 9)
        prove(g, region.manifest, region.module, region.sources)

    def test_affine_constants_and_faults(self):
        src = self.root/"affine.sv"
        src.write_text("""
            module affine(input clk, input [7:0] x, output reg [4:0] y);
                reg [7:0] q;
                always @(posedge clk) begin
                    q <= x;
                    y[0] <= ^q[7:3];
                    y[1] <= ~^q[6:2];
                    y[2] <= ~q[0];
                    y[3] <= q[6] ^ q[7] ^ q[1];
                    y[4] <= q[2] ~^ q[3];
                end
            endmodule
        """)
        region = self.region(src)
        expected = [0xf8, 0x17c, 0x101, 0xc2, 0x10c]
        self.assertEqual(coefficients(region), expected)
        for net in (network(8, expected), network(8, expected, 8), grouped(8, expected, 3)):
            g = scheduler(region, net)
            self.assertTrue(certify(region, g))
            prove(g, region.manifest, region.module, region.sources)
        graph, method = build(region, mapper="linear", scheduler="auto", score="cells",
                              duplicate=True, capture_lead=2)
        self.assertIn("affine coefficients", method)
        prove_basis(region, graph)
        for kind in ("gate", "sign", "permutation"):
            bad = deepcopy(graph)
            if kind == "gate":
                node = next(n for n in bad["nodes"] if n["op"] == "sxor")
                node["op"] = "sand"
            elif kind == "sign":
                bad["output_invert"][2] ^= True
            else:
                bad["outputs"][0], bad["outputs"][1] = bad["outputs"][1], bad["outputs"][0]
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "nonlinear|mismatch"):
                certify(region, bad)
        with self.assertRaises(subprocess.CalledProcessError):
            prove(bad, region.manifest, region.module, region.sources)

    def test_reject_nonlinear_input(self):
        r = Region.read(HERE/"add8.json", [HERE/"add8.sv"])
        for mapper in ("linear", "linear_grouped"):
            with self.subTest(mapper=mapper), self.assertRaisesRegex(ValueError, "requires XOR"):
                build(r, mapper=mapper, scheduler="relay")

    @unittest.skipUnless(PRODUCTS.is_file(), "wave-array product generator required")
    def test_nonlinear_product_uses_full_sat(self):
        subprocess.run([sys.executable, "-B", PRODUCTS, "--out", self.root], check=True,
                       stdout=subprocess.DEVNULL)
        source = self.root/"fec_pow3.sv"
        ports = self.root/"ports.json"
        ports.write_text(json.dumps(infer_manifest([source], top="fec_pow3_wave")))
        r = Region.read(ports, [source])
        with self.assertRaisesRegex(ValueError, "requires XOR"):
            build(r, mapper="linear_grouped", scheduler="relay")
        graph, method = build(r, mapper="generic", scheduler="relay")
        self.assertEqual(method, "RTL SAT")
        next(n for n in graph["nodes"] if n["op"] == "sand")["op"] = "sxor"
        with self.assertRaises(subprocess.CalledProcessError) as error:
            prove(graph, r.manifest, r.module, r.sources)
        self.assertIn("proof did fail", error.exception.stderr)

    def test_cancellation(self):
        r = self.region(HERE/"alpha.sv")
        gate = next(cell for cell in r.module["cells"].values() if cell["type"] == "$_XOR_")
        gate["connections"]["B"] = gate["connections"]["A"]
        with self.assertRaisesRegex(ValueError, "constant after XOR cancellation"):
            coefficients(r)

    def test_group_selection(self):
        # Repeat five local masks across unrelated sets of outputs. Use seven
        # groups and an affine bias to exercise uneven support and rail swaps.
        source = self.root/"group.sv"
        width, rows = 35, 27
        patterns = [0b00011, 0b11000, 0b10101, 0b11110, 0b10111]
        expected, terms = [], []
        for i in range(rows):
            mask = sum(patterns[(i * (j + 1) + i//5 + j) % 5] << (5*j) for j in range(7))
            expected.append(mask | ((i % 2) << width))
            terms.append(f"y[{i}] <= ^(q & {width}'d{mask}) ^ 1'b{i % 2};")
        source.write_text(f"""
            module bank(input clk, input [{width-1}:0] x, output reg [{rows-1}:0] y);
                reg [{width-1}:0] q;
                always @(posedge clk) begin
                    q <= x;
                    {' '.join(terms)}
                end
            endmodule
        """)
        r = self.region(source)
        self.assertEqual(coefficients(r), expected)
        report = self.root/"mapping.json"
        graph, _ = build(r, mapper="linear_grouped", scheduler="relay", score="cells",
                         report=report, duplicate=True)
        methods = json.loads(report.read_text())["candidates"]
        self.assertEqual(len(methods), 3)
        self.assertTrue(any("groups_" in entry["key"] for entry in methods))
        prove_basis(r, graph)
        with self.assertRaisesRegex(ValueError, "group size"):
            grouped(width, expected, 0)

    def test_multiple_outputs_reuse_subtrees(self):
        src = self.root/"bank.sv"
        src.write_text("""
            module bank(input clk, input [19:0] x, output reg [7:0] y);
                reg [19:0] q;
                always @(posedge clk) begin
                    q <= x;
                    for (int i = 0; i < 8; i++)
                        y[i] <= ^q[11:0] ^ q[i+12];
                end
            endmodule
        """)
        r = self.region(src)
        data = coefficients(r)
        packed = scheduler(r, network(len(r.launch), data))
        graph, _ = build(r, mapper="linear", scheduler="relay")
        self.assertLess(len(graph["nodes"]), len(packed["nodes"]))
        self.assertTrue(certify(r, graph))
        self.assertEqual(digest(graph), digest(build(r, mapper="linear", scheduler="relay")[0]))
