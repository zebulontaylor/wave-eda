import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import check_wave
else:
    import check_wave


FRONTEND = Path(__file__).resolve().parent
CHECKER = FRONTEND / "check_wave.py"
WORKSPACE = FRONTEND.parents[1]
BUILD = WORKSPACE / "wave-physical/build"
DESIGNS = {"dot4": ("wave-array", 32, 10), "parity": ("wave-array", 64, 1),
           "sll": ("wave-rv32", 37, 32)}


class CheckWaveTests(unittest.TestCase):
    def run_checker(self, body, *, merge=False, **overrides):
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
            command = [sys.executable, CHECKER, spec, rtl]
            if merge:
                command.append("--merge")
            return subprocess.run(command, capture_output=True, text=True)

    def test_merge_only_identical_flops(self):
        body = """
            logic replica;
            always_ff @(posedge clk) replica <= a[0];
            always_ff @(posedge clk) y <= (q[0] & q[1]) ^ replica;
        """
        strict = self.run_checker(body)
        self.assertEqual(strict.returncode, 1)
        self.assertIn("multiple launch flops", strict.stderr)
        merged = self.run_checker(body, merge=True)
        self.assertEqual(merged.returncode, 0, merged.stderr)
        for trigger, diagnostic in [("@(posedge other)", "expected posedge clk"),
                                    ("@(posedge clk) if (other)", "unsupported $_DFFE_")]:
            result = self.run_checker(body.replace("@(posedge clk)", trigger, 1), merge=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn(diagnostic, result.stderr)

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
            "$_DFFE_PP_": "always_ff @(posedge clk) if (other) y <= ^q;",
            "logic loop": """
                wire feedback;
                assign feedback = feedback ^ q[1];
                always_ff @(posedge clk) y <= q[0] ^ feedback;
            """,
            "unsupported x": "always_ff @(posedge clk) y <= ^q ^ 1'bx;",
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


class MappedTests(unittest.TestCase):
    def setUp(self):
        self.spec = dict(top="dut", clock="clk", launch=["a"], capture=["y"])
        self.cells = {}
        self.top = dict(cells=self.cells, netnames={}, ports={
            "clk": dict(direction="input", bits=[2]),
            "a": dict(direction="input", bits=[3, 4], offset=5, upto=1),
            "y": dict(direction="output", bits=[9, 10], offset=7),
        })
        self.modules = {"dut": self.top}
        self.add("left", "dfxtp_1", CLK=2, D=3, Q=5)
        self.add("right", "dfxtp_2", CLK=2, D=4, Q=6)
        self.add("inv", "clkinv_1", A=5, Y=7)
        self.add("xor", "xor2_1", A=7, B=6, X=8)
        self.add("low", "dfxtp_1", CLK=2, D=7, Q=9)
        self.add("high", "dfxtp_1", CLK=2, D=8, Q=10)

    def add(self, name, family, **pins):
        kind = check_wave.SKY130 + family
        directions = {pin: "output" if pin in ("Q", "X", "Y") else "input" for pin in pins}
        self.modules[kind] = dict(ports={p: dict(direction=d) for p, d in directions.items()})
        self.cells[name] = dict(type=kind, port_directions=directions,
                                connections={p: [bit] for p, bit in pins.items()})

    def data(self):
        return json.dumps({"modules": self.modules}).encode()

    def reject(self, diagnostic):
        with self.assertRaisesRegex(ValueError, diagnostic):
            check_wave.check(check_wave.read_mapped(self.data(), "dut"), self.spec)

    def test_pin_map_and_index_order(self):
        with tempfile.TemporaryDirectory() as directory:
            spec = Path(directory) / "spec.json"
            netlist = spec.with_name("mapped.json")
            report = spec.with_name("pins.json")
            spec.write_text(json.dumps(self.spec))
            netlist.write_bytes(self.data())
            result = subprocess.run([sys.executable, CHECKER, spec, "--mapped", netlist,
                                     "--out", report], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(report.read_text()), dict(
                top="dut", clock="clk", sha256=sha256(self.data()).hexdigest(),
                launch={"a[5]": "right/Q", "a[6]": "left/Q"},
                capture={"y[7]": dict(pin="low/D", launch=["a[6]"]),
                         "y[8]": dict(pin="high/D", launch=["a[5]", "a[6]"])},
                internal=["inv/Y", "xor/X"]))

    def test_rejects_mapped_cone_mutations(self):
        for inst, pin, value, diagnostic in [
            ("xor", "B", [8], "combinational loop"),
            ("xor", "B", [3], "raw input"),
            ("xor", "B", [5], "no launch path to the capture bank"),
            ("xor", "B", [], "pin mismatch"),
            ("xor", "B", [55], "no supported driver"),
            ("right", "D", [3], "multiple launch flops"),
            ("right", "CLK", [4], "expected posedge"),
            ("low", "CLK", [4], "expected posedge"),
            ("high", "D", [5], "direct register bypass"),
            ("high", "D", ["0"], "no launch path"),
            ("high", "Q", [9], "multiple drivers"),
        ]:
            with self.subTest(inst=inst, pin=pin, value=value):
                pins = self.cells[inst]["connections"]
                original, pins[pin] = pins[pin], value
                self.reject(diagnostic)
                pins[pin] = original

    def test_rejects_mapped_state(self):
        self.add("state", "dfxtp_1", CLK=2, D=7, Q=11)
        self.cells["xor"]["connections"]["A"] = [11]
        self.reject("unexpected state")
        self.add("state", "dlxtp_1", GATE=2, D=7, Q=11)
        self.reject("unsupported .*dlxtp")
        self.add("state", "edfxtp_1", CLK=2, DE=6, D=7, Q=11)
        self.reject("unsupported .*edfxtp")


class ExampleTests(unittest.TestCase):
    def check_cones(self, design, result):
        if design == "dot4":
            # A partial product of weight 2**k cannot affect bits below k.
            expected = {f"sum[{k}]": {f"{p}[{i}]" for p in "ab" for i in range(16)
                                       if i % 4 <= k} for k in range(10)}
        elif design == "sll":
            shifts = {f"shamt[{i}]" for i in range(5)}
            expected = {f"result[{k}]": shifts | {f"data[{i}]" for i in range(k + 1)}
                        for k in range(32)}
        else:
            expected = {"result": {f"data[{i}]" for i in range(64)}}
        self.assertEqual({label: set(row["launch"]) for label, row in result["capture"].items()},
                         expected)

    def test_rtl_pairs(self):
        for design, (repo, launches, captures) in DESIGNS.items():
            with self.subTest(design=design):
                spec = check_wave.read_manifest(FRONTEND / f"{design}.json")
                source = WORKSPACE / repo / "rtl" / f"{design}.sv"
                if not source.exists():
                    self.skipTest(f"missing sibling source {source}")
                module = check_wave.elaborate(spec["top"], [source])
                result = check_wave.check(module, spec)
                self.assertEqual(len(result["launch"]), launches)
                self.assertEqual(len(result["capture"]), captures)
                self.check_cones(design, result)
                spec["top"] = design + "_pipe"
                with self.assertRaisesRegex(ValueError, "unexpected state"):
                    check_wave.check(check_wave.elaborate(spec["top"], [source]), spec)

    def test_shared_tile_banks(self):
        rtl = WORKSPACE / "wave-array/rtl"
        sources = [rtl / "dot4.sv", rtl / "tiled.sv", rtl / "dot4cut.sv"]
        if not all(p.exists() for p in sources):
            self.skipTest("missing tile sources")
        spec = check_wave.read_manifest(FRONTEND / "tiled.json")
        result = check_wave.check(check_wave.elaborate(spec["top"], sources[:2]), spec)
        self.assertEqual(len(result["launch"]), 64)
        self.assertEqual(len(result["capture"]), 40)
        for bit in range(40):
            lane, weight = divmod(bit, 10)
            row, col = divmod(lane, 2)
            expected = {f"{port}[{16 * index + i}]" for port, index in (("rows", row), ("cols", col))
                        for i in range(16) if i % 4 <= weight}
            self.assertEqual(set(result["capture"][f"sums[{bit}]"]["launch"]), expected)
        spec["top"] = "tiled_pipe"
        with self.assertRaisesRegex(ValueError, "unexpected state"):
            check_wave.check(check_wave.elaborate(spec["top"], sources), spec)

    def test_physical_pairs(self):
        for design, (_, launches, captures) in DESIGNS.items():
            for variant in ("wave", "pipe"):
                top = f"{design}_{variant}"
                with self.subTest(top=top):
                    folder = BUILD / top
                    netlist = folder / "mapped.json"
                    if not netlist.exists():
                        self.skipTest(f"missing physical build {folder}")
                    spec = check_wave.read_manifest(FRONTEND / f"{design}.json")
                    spec["top"] = top
                    module = check_wave.read_mapped(netlist.read_bytes(), top)
                    if variant == "pipe":
                        with self.assertRaisesRegex(ValueError, "unexpected state"):
                            check_wave.check(module, spec)
                        continue
                    result = check_wave.check(module, spec)
                    self.assertEqual(len(result["launch"]), launches)
                    self.assertEqual(len(result["capture"]), captures)
                    self.check_cones(design, result)
                    self.check_reports(folder, result)
                    self.check_reports(BUILD / "route" / top, result)

    def check_reports(self, folder, result):
        pins = {row["pin"]: {result["launch"][bit] for bit in row["launch"]}
                for row in result["capture"].values()}
        timing = folder / "timing.json"
        if timing.exists():
            for corner in json.loads(timing.read_text())["corners"]:
                if "internal" in corner:
                    self.assertCountEqual([row["name"] for row in corner["internal"]],
                                          result["internal"])
        for report in folder.glob("*/paths.tsv"):
            with report.open() as stream:
                rows = list(csv.DictReader(stream, delimiter="\t"))
            self.assertCountEqual(
                ((r["pin"], r["sense"], r["edge"]) for r in rows),
                ((pin, sense, edge) for pin in pins for sense in ("min", "max")
                 for edge in ("rise", "fall")))
            for row in rows:
                self.assertIn(row["launch"], pins[row["pin"]], report)
