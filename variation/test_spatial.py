"""Offline invariants and tiny graphs for the static variation experiment."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from balance.graph import Arc, Graph, EDGES
from variation import spatial as s


class Selection(unittest.TestCase):
    def test_min_hold_and_max_setup(self):
        _, _, flop = s.arc_tables([
            "c/CLK\tc/D\thold\t^\tv\t0\t-20e-12\t-10e-12",
            "c/CLK\tc/D\tsetup\t^\tv\t0\t40e-12\t50e-12",
        ])
        self.assertAlmostEqual(flop["hold", "c/D", "fall"], -20)
        self.assertAlmostEqual(flop["setup", "c/D", "fall"], 50)

    def test_source_guard_and_resolution(self):
        w = s.Window(17597, 17716, 16106, 16924, 5254)
        self.assertEqual(s.guard(17650), 23)
        self.assertEqual(w.violations(17700), ["hold"])
        self.assertFalse(w.codes())
        self.assertEqual([t for t in s.FINE_GRID if not w.violations(t)], [17650])
        self.assertEqual(s.Window(18476, 17716, 0, 0, 0).violations(18200), ["setup", "hold"])

    def test_separate_half_cycle_guard(self):
        w = s.Window(94, 206, 94, 94, 89)
        self.assertEqual(w.violations(100), ["clock"])
        self.assertEqual(list(w.codes()), [200])
        self.assertEqual(s.Window(94, 106, 0, 0, 88).violations(100), [])

    def test_monitors_do_not_see_the_true_bounds(self):
        nominal = s.Window(800, 1200, 50, 0, 0)
        shifted = s.Window(1100, 1250, 50, 0, 0)
        readings = [[1.] * 5, [1., .8, .8, 1.2, 1.2]]
        rows = s.characterize([nominal, shifted], readings, 1000)
        choices = rows[1]["selected_ps"]
        self.assertEqual(choices, dict(preset=1000, center=1000, four_mean=1000, four_guard=None))
        self.assertEqual(s.summarize(rows)["controllers"]["four_guard"]["rejected_with_code"], 1)

    def test_def_coverage(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.def"
            die = "DESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 2000 2000 ) ;\n"
            placement = "  - a buf + SOURCE TIMING + PLACED ( 500 1200 ) FS ;\n"
            path.write_text(die + placement)
            self.assertEqual(s.placements(path, "t", 2, {"a"}), {"a": (.5, 1.2)})
            with self.assertRaisesRegex(ValueError, "missing placements"):
                s.placements(path, "t", 2, {"a", "b"})
            path.write_text(die + 2 * placement)
            with self.assertRaisesRegex(ValueError, "invalid placement"):
                s.placements(path, "t", 2, {"a"})


@unittest.skipIf(s.np is None, "NumPy required to propagate sampled delays")
class Variation(unittest.TestCase):
    def test_correlated_field_and_independent_mismatch(self):
        xy = {"a": (45, 70), "b": (45, 70), "c": (45, 35)}
        f, _, groups = s.fields(xy, 100, 7, 12)
        self.assertTrue(s.np.array_equal(f["a"], s.fields(xy, 100, 7, 12)[0]["a"]))
        for name in ("common", "regional"):
            self.assertTrue(s.np.array_equal(f["a"][groups[name]], f["b"][groups[name]]))
        self.assertFalse(s.np.array_equal(f["a"][groups["independent"]], f["b"][groups["independent"]]))
        self.assertEqual(f["a"][groups["step"]].tolist(), [.95, .95])
        self.assertEqual(f["c"][groups["step"]].tolist(), [1., 1.05])

    def test_common_clock_and_reconvergence(self):
        # Two samples share a 2x clock root. The second slows only gate a.
        root = "clkbuf_0_clk"
        factors = {name: s.np.array(pair) for name, pair in
                   {root: (2, 2), "l": (1, 1), "a": (1, 2), "b": (1, 1),
                    "z": (1, 1), "c": (1, 1)}.items()}
        buffers = {(root + "/X", e): (root + "/A", 25) for e in EDGES}
        wires = {(name + "/CLK", e): (root + "/X", 5, 5) for name in ("l", "c") for e in EDGES}
        shifts = s.clock_deltas({"l", "c"}, factors, wires, buffers)
        self.assertEqual(shifts["c", "rise"].tolist(), [25, 25])
        inputs = {}
        for src, sink, dst, cell in (("l/Q", "a/A", "a/X", 10), ("l/Q", "b/A", "b/X", 15),
                                     ("a/X", "z/A", "z/X", 10), ("b/X", "z/B", "z/X", 10),
                                     ("z/X", "c/D", "c/D", 0)):
            wires[sink, "rise"] = src, 2, 2
            inputs.setdefault((dst, "rise"), []).append(Arc((src, "rise"), sink, cell + 2, cell + 2))
        flop = {("Reg Clk to Q", "l/Q", "rise"): 20, ("setup", "c/D", "rise"): 4,
                ("hold", "c/D", "rise"): -3}
        g = Graph("example", {("l/Q", "rise"): (50, 50)}, inputs, {}, {("c/D", "rise"): (30, 4, -3)}, 1)
        times = s.propagate(g, wires, flop, shifts, factors)
        setup, hold, _, clipped, limiting = s.endpoints(g, times, shifts, flop, factors)
        self.assertEqual(setup.tolist(), [28, 31])
        self.assertEqual(hold.tolist(), [48, 53])
        self.assertEqual(clipped.tolist(), [46, 51])
        self.assertEqual(limiting[0].tolist(), ["c/D:rise", "c/D:rise"])

    def test_directional_gate_delay_and_strict_threshold(self):
        # A rise only needs to survive until the next fall.
        times = {("a/X", "rise"): (50, 100), ("a/X", "fall"): (70, 80)}
        wires = {("b/A", edge): ("a/X", 5, 5) for edge in EDGES}
        inputs = {("a/X", edge): [] for edge in EDGES}
        for edge, cell in zip(EDGES, (20, 10)):
            inputs["b/X", edge] = [Arc(("a/X", edge), "b/A", cell + 5, cell + 5)]
        graph = Graph("example", {}, inputs, {"a/X": 20, "b/X": 20}, {}, 20)
        factors = {"b": s.np.array([1., 2.])}
        self.assertEqual(s.pulse_floor(graph, wires, times, factors).tolist(), [71, 91])


class SavedEvidence(unittest.TestCase):
    def test_all_saved_cases(self):
        paths = list(Path(__file__).with_name("results").glob("spatial_*.json"))
        self.assertTrue(paths)
        for path in paths:
            data = json.loads(path.read_text())
            self.assertEqual(set(data["corners"]), set(s.physical.CORNERS))
            self.assertRegex(data["sha256"]["routed.def"], r"^[0-9a-f]{64}$")
            for name, corner in data["corners"].items():
                with self.subTest(layout=path.name, corner=name):
                    for row in corner["deterministic"].values():
                        w = s.Window(**row["bounds_ps"])
                        self.assertEqual(list(w.codes()), row["codes_ps"])
                        self.assertEqual([t for t in s.FINE_GRID if not w.violations(t)], row["fine_codes_ps"])
                        for mode, t in row["selected_ps"].items():
                            if t is not None:
                                self.assertEqual(w.violations(t), row["failed_checks"][mode])
                    for case in corner["random"].values():
                        possible = case["oracle_pass"]
                        n = case["samples"]
                        self.assertEqual(possible + case["crossed_bounds"] + case["no_guarded_code"], n)
                        for m in case["controllers"].values():
                            self.assertEqual(m["pass_count"] + m["failed"] + m["rejected"], n)
                            self.assertLessEqual(m["pass_count"] + m["rejected_with_code"], possible)
                            self.assertLessEqual(m["failed"], sum(m["failed_checks"].values()))
