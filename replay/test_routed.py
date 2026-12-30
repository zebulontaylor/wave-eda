from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay.routed import GPURTL, LIB, Source, load


GATE = Path(__file__).resolve().parents[2] / "wave-physical/build/gate"


def example():
    # The receiver and its logic precede the launch cells in the SDF.
    wires = ["(INTERCONNECT clk tree/A (1:2:3) (4))",
             "(INTERCONNECT tree/X capture/CLK (7) (8))",
             "(INTERCONNECT xor3/X capture/D (5) (6))"]
    cells = []

    def cell(kind, name, paths):
        cells.append(f'(CELL (CELLTYPE "sky130_fd_sc_hd__{kind}") (INSTANCE {name}) '
                     f'(DELAY (ABSOLUTE {paths})))')

    ff = "(IOPATH (posedge CLK) Q (1:2:30) (3:4:40))"
    cell("dfxtp_1", "capture", ff)
    paths = []
    for pin, other in zip("ABC", ("B C", "A C", "A B")):
        lhs, rhs = other.split()
        paths.append(f"(COND {lhs} == {rhs} (IOPATH {pin} X (10) (20)))")
        paths.append(f"(COND {lhs} != {rhs} (IOPATH {pin} X (11) (21)))")
    cell("xor3_1", "xor3", " ".join(paths))
    for i, pin in enumerate("ABC"):
        name = f"launch{i}"
        wires.extend([f"(INTERCONNECT tree/X {name}/CLK (1))",
                      f"(INTERCONNECT a[{i}] {name}/D (2) (3))",
                      f"(INTERCONNECT {name}/Q xor3/{pin} (4))"])
        cell("dfxtp_1", name, ff)
    cell("clkbuf_4", "tree", "(IOPATH A X (1.0005) (2.125))")
    return f"""(DELAYFILE (SDFVERSION "3.0") (DIVIDER /) (TIMESCALE 1ps)
    (CELL (CELLTYPE "test") (INSTANCE) (DELAY (ABSOLUTE {' '.join(wires)})))
    {' '.join(cells)})"""


@unittest.skipUnless((GPURTL / "sdf/sdf.py").is_file() and LIB.is_file(),
                     "requires GPURTL and SKY130HD")
class RoutedTests(unittest.TestCase):
    def read(self, text):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "test.sdf"
            file.write_text(text)
            return load(file)

    def test_max_delays_clock_tree_and_xor3_conditions(self):
        circuit = self.read(example())
        self.assertEqual(circuit.receivers, {"capture/D": 11001})
        self.assertEqual(circuit.sources, {
            f"launch{i}/Q": Source(f"a[{i}]", 5001, 30000, 40000, 2000, 3000)
            for i in range(3)})
        names = set(circuit.sources)
        for node in circuit.nodes:
            self.assertTrue(names.issuperset(node.inputs))
            names.add(node.name)
        *wires, xor, capture = circuit.nodes
        self.assertEqual(len(wires), 3)
        self.assertEqual(capture.name, "capture/D")
        self.assertEqual(capture.delays, ((5000, 6000),) * 2)
        self.assertEqual(xor.lut, 0x96)
        self.assertEqual(xor.inputs, ("xor3/A", "xor3/B", "xor3/C"))
        for i in range(3):
            for state in range(8):
                parity = (state & ~(1 << i)).bit_count() % 2
                self.assertEqual(xor.delays[8 * i + state],
                                 ((10 + parity) * 1000, (20 + parity) * 1000))

    def test_padding_on_capture_branch(self):
        for kind in ("clkdlybuf4s25_1", "clkdlybuf4s50_1", "dlygate4sd2_1"):
            with self.subTest(kind=kind):
                text = example().replace("xor3/X capture/D",
                                         "xor3/X pad/A (2)) (INTERCONNECT pad/X capture/D")
                extra = f"""(CELL (CELLTYPE "sky130_fd_sc_hd__{kind}") (INSTANCE pad)
                    (DELAY (ABSOLUTE (IOPATH A X (45) (46)))))"""
                circuit = self.read(text[:-1] + extra + ")")
                pad, capture = circuit.nodes[-2:]
                self.assertEqual(pad.name, "pad/X")
                self.assertEqual(capture.inputs, ("pad/X",))
                self.assertEqual(pad.lut, 2)
                self.assertEqual(pad.delays, ((45000, 46000),) * 2)

    def test_omitted_dummy_load_must_have_open_output(self):
        with TemporaryDirectory() as tmp:
            sdf, netlist = Path(tmp) / "test.sdf", Path(tmp) / "routed.v"
            sdf.write_text(example().replace("(INTERCONNECT clk tree",
                                              "(INTERCONNECT tree/X clkload2/A (2)) (INTERCONNECT clk tree"))
            netlist.write_text("sky130_fd_sc_hd__inv_6 clkload2 (.A(leaf));")
            self.assertEqual(load(sdf), self.read(example()))
            netlist.write_text("sky130_fd_sc_hd__inv_6 clkload2 (.A(leaf), .Y(out));")
            with self.assertRaises(ValueError):
                load(sdf)

    def test_reject_edge_qualified_logic_paths(self):
        for path in ("(posedge A) X", "(negedge A) X", "(01 A) X", "A (posedge X)"):
            for delay in ("(10)", "(1.0005)"):
                with self.subTest(path=path, delay=delay), self.assertRaisesRegex(
                        ValueError, "IOPATH edge qualifier"):
                    self.read(example().replace(f"IOPATH A X {delay}", f"IOPATH {path} {delay}"))

    def test_negative_delay_only_on_unused_clock_load(self):
        valid = example()
        extra = """(CELL (CELLTYPE "sky130_fd_sc_hd__inv_6") (INSTANCE clkload0)
                       (DELAY (ABSOLUTE (IOPATH A Y (1) (-2)))))"""
        text = valid[:-1].replace("(INTERCONNECT clk tree/A",
                                  "(INTERCONNECT tree/X clkload0/A (1)) (INTERCONNECT clk tree/A")
        text += extra + ")"
        self.assertEqual(self.read(text), self.read(valid))
        for bad in [text.replace("tree/X capture/CLK", "clkload0/Y capture/CLK"),
                    text.replace("tree/X clkload0/A", "launch0/Q clkload0/A"),
                    text.replace("(10)", "(-10)"),
                    text.replace("(3:4:40)", "(-40)")]:
            with self.assertRaisesRegex(ValueError, "negative"):
                self.read(bad)

    def test_reject_incomplete_or_ambiguous_annotations(self):
        valid = example()
        wire = "(INTERCONNECT tree/X launch0/CLK (1))"
        for bad, error in [
            (valid[:-1], "EOF"),
            (valid.replace(wire, ""), "missing clock path"),
            (valid.replace(wire, wire * 2), "duplicate INTERCONNECT"),
            (valid.replace("tree/X launch0/CLK", "tree/A launch0/CLK"), "direction"),
            (valid.replace("xor3/X capture/D", "clk capture/D"), "clock drives a data input"),
            (valid.replace("posedge", "negedge"), "positive-edge"),
            (valid.replace("(posedge CLK)", "CLK", 1), "positive-edge"),
            (valid.replace("(COND B != C (IOPATH A X (11) (21)))", ""), "incomplete"),
            (valid.replace("B != C", "B == C"), "overlapping"),
            (valid.replace("launch0/Q", "xor3/X"), "cycle"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.read(bad)

    @unittest.skipUnless(all((GATE / f"{c}.sdf").is_file() for c in ("tt", "ff", "ss")),
                         "requires the three exported parity SDFs")
    def test_parity_receiver_clocks(self):
        # First VCS capture minus the initial clock time and two periods.
        for corner, insertion in [("tt", 455136), ("ff", 315933), ("ss", 1462437)]:
            with self.subTest(corner=corner):
                circuit = load(GATE / f"{corner}.sdf")
                self.assertEqual(circuit.receivers, {"_126_/D": insertion})
                self.assertEqual(len(circuit.sources), 64)
                self.assertEqual(len(circuit.nodes), 63 * 3 + 1)
                self.assertEqual(circuit.sources["_127_/Q"].port, "data[0]")
