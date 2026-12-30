"""Check power accounting, mapped parity and unseen electrical holdouts."""

from collections import Counter
import math
import shutil
import unittest

from surfing.lower import Rail, balance, compile_region
from . import PROBES, WEAK_PROBES, VDD, calibration, estimate, graph_score, inventory, nominal_ff, terminal_counts
from .wires import switched_ff
from .compare import AUTO, DOT, EDA, SURF, compare, read, useful
from .parity import reduce


class Energy(unittest.TestCase):
    def test_pruned_bank_and_repeated_output(self):
        n = 33
        g = balance("pass", [f"a{i}" for i in range(n)], [f"z{i}" for i in range(n)],
                    {}, [Rail(i) for i in range(n)])
        counts, chains = inventory(g)
        self.assertEqual((chains, counts["surf_tap_240"], counts["spine"]), (2, 4, 24))
        self.assertEqual((counts["branch"], counts["leaf"]), (5, 14))
        # A shared terminal has two receivers, one wire and one charging rail.
        g = balance("share", ["a"], ["x", "y"], {}, [Rail(0), ~Rail(0)])
        g.update(nodes=g["nodes"][:1], outputs=[1, 1])
        counts, chains = inventory(g)
        self.assertEqual(counts["surf_rx"], 2)
        self.assertEqual(nominal_ff(counts, chains, terminal_counts(g))["sbuf"], 3)

    def test_double_tx(self):
        graph = balance("dual", ["a", "b", "c"], ["x", "y", "z"], {}, [Rail(i) for i in range(3)])
        graph.update(launch=["a", "b"], input_bits=[0, 0, 1])
        counts, _ = inventory(graph)
        self.assertEqual((counts["surf_tx"], counts["surf_tx2"]), (1, 1))
        self.assertIn("surf_tx2", estimate(graph)["components_fj"])
        graph["input_bits"] = [0, 1, 0]
        with self.assertRaises(ValueError):
            estimate(graph)

    def test_charge_once(self):
        g = balance("single", ["a"], ["q"], {}, [Rail(0)])
        e = estimate(g)
        self.assertAlmostEqual(sum(e["components_fj"].values()), graph_score(g)[0], places=5)
        loaded = estimate(g, wire_ff=e["wire_ff"]+1)
        self.assertAlmostEqual(loaded["estimated_fj"]-e["estimated_fj"], VDD**2)
        for x in (-1, 0, math.inf, math.nan, True):
            with self.assertRaises(ValueError):
                estimate(g, wire_ff=x)
        values = ["transmitter", "logic", "stored_output", "tap", "root_clock", "clear", "other_inputs"]
        self.assertEqual(switched_ff({k: {"class": k, "cap_ff": 1} for k in values}), 2.25)

    def test_all_probe_draws_conserved(self):
        cells, assists, _ = calibration()
        self.assertEqual(assists.keys(), {"sbuf", "sand", "sxor", "sxor3", "smaj"})
        self.assertTrue(all(0 < v < cells[k] for k, v in assists.items()))
        for row in read(PROBES):
            total = sum(row["sensor_fj"].values())*row["launches"]/1000
            self.assertAlmostEqual(total, row["energy_pj"], places=6)

    def test_weak_probes(self):
        cells, assists, key = calibration(weak=True)
        folded, _, default = calibration()
        self.assertNotEqual(key, default)
        self.assertEqual(assists.keys(), {"smaj", "sxor", "sxor3"})
        self.assertEqual(cells.keys(), folded.keys())
        for kind in ("sand", "sbuf"):
            self.assertLess(cells[kind], folded[kind])
        for row in read(WEAK_PROBES):
            self.assertIn("weak.spice", row["includes_sha256"])
            total = sum(row["sensor_fj"].values())*row["launches"]/1000
            self.assertAlmostEqual(total, row["energy_pj"], places=6)
        g = balance("wire", ["a"], ["z"], {}, [Rail(0)])
        self.assertLess(graph_score(g, weak=True)[0], graph_score(g)[0])
        self.assertEqual(estimate(g, weak=True)["components_fj"]["assist"], 0)
        self.assertEqual(estimate(g)["model_sha256"], default)

    @unittest.skipUnless(shutil.which("yosys"), "needs Yosys to regenerate electrical holdouts")
    def test_weak_holdouts(self):
        from surfing.lower.launch import sites
        from .compare import weak_graphs

        report = compare(weak=True)
        self.assertEqual(report["unseen_graphs"], 4)
        self.assertEqual(report["within_design_pairs"], 1)
        self.assertLess(report["max_abs_pct"], 5)
        self.assertEqual(report["correct_order"]["estimated_pj"], 1)
        for (_, g, path), row in zip(weak_graphs(), report["holdouts"], strict=True):
            self.assertAlmostEqual(sites(g, weak=True)*.46*5.44, row["cell_area_um2"])
            self.assertEqual(row["estimated_pj"], graph_score(g, weak=True)[0]/1000)
            with self.assertRaises(ValueError):
                useful(g, read(path))

    def test_full_parity_levels(self):
        for n in range(1, 260):
            counts = Counter()
            def emit(op, values):
                self.assertEqual(len(values), 2 if op == "sxor" else 3)
                level, = {d for _, d in values}
                counts[level] += 1
                return sum(v for v, _ in values), level+1
            value, depth = reduce([(1 << i, 0) for i in range(n)], emit)
            self.assertEqual(value, (1 << n)-1)
            width = n
            for level in range(depth):
                width = (width+2)//3
                self.assertEqual(counts[level], width)
            self.assertEqual(width, 1)

    def test_failed_burst_does_not_count(self):
        g = read(DOT/"automatic.json")
        r = read(DOT/"evidence/auto_holdout720.json")
        self.assertGreater(useful(g, r), 0)
        for change in (dict(verdict="fail"), dict(errors={"driver": 1}), dict(graph_sha256=""),
                       dict(q=dict(r["q"], fixed=False)), dict(q=dict(r["q"], margin_ps=[0, 21]))):
            with self.assertRaises(ValueError):
                useful(g, dict(r, **change))

    @unittest.skipUnless(shutil.which("yosys"), "needs Yosys to regenerate RTL graphs")
    def test_holdouts(self):
        report = compare()
        self.assertEqual(report["unseen_graphs"], 7)
        self.assertLess(report["max_abs_pct"], 5)
        self.assertEqual(report["correct_order"]["estimated_pj"], report["within_design_pairs"])
        packed, = (r for r in report["holdouts"] if r["variant"] == "packed")
        prior, = (r for r in report["holdouts"] if r["variant"] == "opt" and r["name"] == packed["name"])
        for key in ("measured_pj", "cell_area_um2"):
            self.assertLess(packed[key], prior[key])

    @unittest.skipUnless(shutil.which("yosys"), "needs Yosys to regenerate the duplicated graph")
    def test_early_outputs(self):
        g = compile_region(EDA/"frontend/dot4.json", [EDA.parent/"wave-array/rtl/dot4.sv"],
                           duplicate=True, capture_lead=2, **AUTO)
        reference = read(SURF/"compile_tx2/evidence/tt720_holdout.json")
        actual = useful(g, reference)
        cost = estimate(g)
        self.assertEqual(cost["counts"]["surf_tx2"], reference["cells"]["surf_tx2"])
        levels = {g["nodes"][i-len(g["inputs"])]["level"] for i in g["outputs"]}
        self.assertEqual(max(levels)-min(levels), 2)
        self.assertEqual(sum(terminal_counts(g).values()), len(set(g["outputs"])))
        self.assertLess(abs(cost["estimated_fj"]/(1000*actual)-1), .05)


if __name__ == "__main__":
    unittest.main()
