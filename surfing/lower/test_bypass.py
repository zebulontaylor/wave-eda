"""Exercise opt-in relay insertion on mixed logic and registered copies."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from frontend import check_wave
from frontend.infer_region import infer_manifest
from . import Region, compile_region
from .prove import prove, relay_paths, validate


@unittest.skipUnless(shutil.which("yosys"), "Yosys required for registered RTL proofs")
class RelayCopies(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rtl = Path(folder.name) / "logic.sv"
        self.spec = Path(folder.name) / "manifest.json"
        self.report = Path(folder.name) / "report.json"
        self.rtl.write_text("""
            module weighted(input pulse, input [5:0] x, input [4:0] y, input [3:0] z,
                            output logic [7:0] out);
                logic [5:0] a;
                logic [4:0] b;
                logic [3:0] c;
                always_ff @(posedge pulse) begin
                    a <= x;
                    b <= y;
                    c <= z;
                    out <= a + (b << 1) + (c << 2);
                end
            endmodule
        """)

    def test_strict_by_default_even_with_inferred_manifest(self):
        with self.assertRaisesRegex(ValueError, "direct register bypass"):
            infer_manifest([self.rtl])
        spec = infer_manifest([self.rtl], allow_bypass=True)
        self.spec.write_text(json.dumps(spec))
        with self.assertRaisesRegex(ValueError, "direct register bypass"):
            Region.read(self.spec, [self.rtl])
        module = check_wave.elaborate(spec["top"], [self.rtl])
        with self.assertRaisesRegex(ValueError, "direct register bypass"):
            check_wave.check(module, spec)

    def test_relay_paths_and_rtl_proof_after_launch_rewrite(self):
        spec = infer_manifest([self.rtl], allow_bypass=True)
        self.spec.write_text(json.dumps(spec))
        module = check_wave.elaborate(spec["top"], [self.rtl])
        for mapper, scheduler, lead in [("generic", "balanced", 0), ("auto", "relay", 2)]:
            with self.subTest(mapper=mapper):
                graph = compile_region(self.spec, [self.rtl], allow_bypass=True, mapper=mapper,
                                       scheduler=scheduler, duplicate=bool(lead), capture_lead=lead,
                                       score="cells", report=self.report)
                validate(graph)
                prove(graph, spec, module, [self.rtl])
                paths = json.loads(self.report.read_text())["bypasses"]
                self.assertEqual(list(paths), ["out[0]"])
                path = paths["out[0]"]
                self.assertEqual(path["launch"], "x[0]")
                self.assertEqual(len(path["relays"]), graph["depth"] - lead)
                nodes = {n["id"]: n for n in graph["nodes"]}
                wire = path["input"]
                for i in path["relays"]:
                    self.assertEqual(nodes[i]["op"], "sbuf")
                    self.assertEqual(nodes[i]["args"], [wire])
                    wire = i
                self.assertEqual(wire, graph["outputs"][0])
                graph["output_invert"][0] = True
                with self.assertRaisesRegex(ValueError, "without inversion"):
                    relay_paths(graph, {"out[0]": "x[0]"})
                with self.assertRaises(subprocess.CalledProcessError):
                    prove(graph, spec, module, [self.rtl])

    def test_copies_still_need_two_register_banks_and_a_logic_cone(self):
        cases = [
            ("raw input", "y <= {^q, a[0]};"),
            ("unexpected state", "middle <= q[0]; y <= {^q, middle};"),
            ("every output", "y <= q;"),
            ("no launch path", "y <= {1'b0, q[0]};"),
            ("no launch path", "y <= {~q[0], q[0]};"),
        ]
        for diagnostic, body in cases:
            with self.subTest(body=body):
                self.rtl.write_text(f"""
                    module m(input clk, input [1:0] a, output logic [1:0] y);
                        logic [1:0] q;
                        logic middle;
                        always_ff @(posedge clk) begin q <= a; {body} end
                    endmodule
                """)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    infer_manifest([self.rtl], allow_bypass=True)
