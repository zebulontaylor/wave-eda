"""Check offline physical ranking, limits, report binding and independence from vectors."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from surfing.energy import estimate

from frontend.infer_region import infer_manifest
from . import Rail, Region, balance, compile_region
from .explore import compare, plan, preflight, rank
from .pipeline import PHYSICAL, digest


HERE = Path(__file__).resolve().parent
INVENTORY = (PHYSICAL/"surfing/compile_io/inventory.py").is_file()


class Exploration(unittest.TestCase):
    def test_plan_is_top_independent(self):
        cmd = [sys.executable, "-B", "-m", "surfing.lower.explore", "--plan"]
        records = json.loads(subprocess.check_output(cmd))
        self.assertEqual(records, plan())
        self.assertEqual(records[0]["flags"], [])
        self.assertEqual(len(records), len({p["label"] for p in records}))
        for row in records:
            self.assertRegex(row["label"], "^[a-z0-9_]+$")
            self.assertNotIn("--auto", row["flags"])
            if "--capture-lead" in row["flags"]:
                self.assertIn("--duplicate", row["flags"])

    def test_reject_bad_requests_before_inventory(self):
        a = balance("a", ["x"], ["y"], {}, [Rail(0)])
        b = dict(a, launch=["different"])
        with self.assertRaisesRegex(ValueError, "ordered logical interface"):
            rank({digest(g): g for g in (a, b)})
        with self.assertRaisesRegex(ValueError, "canonical digest"):
            rank({digest(a): b})
        with self.assertRaisesRegex(ValueError, "at least one"):
            rank({})
        for limits in (dict(max_area_um2=0), dict(max_depth=True), dict(max_depth=1.2),
                       dict(max_energy_fj=float("nan")), dict(max_energy_fj=float("inf"))):
            with self.subTest(**limits), self.assertRaisesRegex(ValueError, "positive finite"):
                rank({digest(a): a}, **limits)

    @unittest.skipUnless(shutil.which("yosys"), "Yosys required")
    def test_structural_dispatch_and_copy_checks(self):
        # Module names alone cannot opt a nonlinear cone into the affine proof.
        adder = Region.read(HERE / "add8.json", [HERE / "add8.sv"])
        self.assertFalse(preflight(adder)["affine"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "ordinary.sv"
            source.write_bytes((HERE / "alpha.sv").read_bytes())
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(infer_manifest([source], allow_bypass=True)))
            with self.assertRaisesRegex(ValueError, "direct register bypass"):
                Region.read(manifest, [source])
            region = Region.read(manifest, [source], allow_bypass=True)
            inspected = preflight(region)
            self.assertTrue(inspected["affine"])
            self.assertEqual(len(inspected["bypasses"]), 9)
            self.assertEqual(inspected["total_terms"], 11)
            self.assertEqual({row["flags"][1] for row in plan(affine=True)}, {"linear", "linear_grouped"})

    @unittest.skipUnless(INVENTORY and shutil.which("yosys"), "Yosys and sibling inventory required")
    def test_check_final_affine_rails_after_duplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = HERE / "alpha.sv"
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(infer_manifest([source], allow_bypass=True)))
            region = Region.read(manifest, [source], allow_bypass=True)
            record = root / "mapping.json"
            g = compile_region(manifest, [source], mapper="linear_grouped", scheduler="relay",
                               duplicate=True, allow_bypass=True, report=record)
            path = root / "logic/alpha_wave.json"
            path.parent.mkdir()
            path.write_text(json.dumps(g))
            verdict = compare([path], require_proof=True, region=region)
            self.assertEqual(verdict["affine"], preflight(region))
            metadata = json.loads(record.read_text())
            # Even a consistent relabeling of a faulty graph must fail the coefficient check.
            g["output_invert"][3] ^= True
            path.write_text(json.dumps(g))
            metadata["graph_sha256"] = digest(g)
            record.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, "coefficient mismatch"):
                compare([path], require_proof=True, region=region)

    @unittest.skipUnless(INVENTORY, "sibling SKY130 inventory required")
    def test_weak_inventory_energy_scope_and_limits(self):
        graph = balance("invert", ["x"], ["z"], {}, [~Rail(0)])
        key = digest(graph)
        graphs = {key: graph}
        estimate_weak = estimate(graph, weak=True)
        cap = estimate_weak["estimated_fj"]
        registered = rank(graphs, weak=True, registered=True, max_energy_fj=cap)
        core = rank(graphs, weak=True)["candidates"][key]
        row = registered["candidates"][key]
        self.assertEqual(registered["profile"], "weak")
        self.assertEqual(registered["ranking"], [key])
        self.assertEqual(row["energy_model_sha256"], estimate_weak["model_sha256"])
        self.assertEqual(row["estimated_fj"], core["estimated_fj"])
        self.assertAlmostEqual(row["area_um2"], core["area_um2"] + row["boundary_area_um2"])
        self.assertEqual(rank(graphs, weak=True, max_energy_fj=cap - .001)["ranking"], [])
        self.assertNotEqual(row["energy_model_sha256"], rank(graphs)["candidates"][key]["energy_model_sha256"])
        for recipe in plan(weak=True):
            if "--duplicate" in recipe["flags"]:
                self.assertIn("energy", recipe["flags"])

    @unittest.skipUnless(INVENTORY, "sibling SKY130 inventory required")
    def test_limit_equality_and_deterministic_tie(self):
        graph = balance("invert", ["x"], ["z"], {}, [~Rail(0)])
        same = dict(graph, capture_lead=1)
        graphs = {digest(g): g for g in (graph, same)}
        row = rank(graphs)["candidates"][digest(graph)]
        limits = dict(max_depth=1, max_energy_fj=row["estimated_fj"], max_area_um2=row["area_um2"])
        self.assertEqual(rank(graphs, **limits)["ranking"], sorted(graphs))
        report = rank(graphs, max_energy_fj=1, max_area_um2=1)
        self.assertEqual(report["ranking"], [])
        for failed in report["candidates"].values():
            self.assertFalse(failed["feasible"])
            self.assertEqual(len(failed["reasons"]), 2)

    @unittest.skipUnless(INVENTORY and shutil.which("yosys"), "Yosys and sibling inventory required")
    def test_verified_wide_graphs_with_registered_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for mapper in ("prefix", "increment"):
                folder = Path(tmp) / mapper
                folder.mkdir()
                manifest = folder / "manifest.json"
                manifest.write_bytes((HERE/"add32.json").read_bytes())
                graph = compile_region(manifest, [HERE/"add32.sv"], mapper=mapper,
                                       scheduler="relay", duplicate=True, capture_lead=2,
                                       report=folder/"mapping.json")
                path = folder / "logic/add32_wave.json"
                path.parent.mkdir()
                path.write_text(json.dumps(graph))
                paths.append(path)
            winner = digest(graph)
            direct = compare(paths, require_proof=True)
            self.assertEqual(direct["ranking"][0], winner)
            for name in ("training.hex", "holdout.hex"):
                (folder / name).write_text("unreadable vector file")
            self.assertEqual(compare([paths[1], *paths], require_proof=True), direct)
            interface = compare(paths, require_proof=True, registered=True)
            for key, row in interface["candidates"].items():
                core = direct["candidates"][key]
                self.assertIn("launch equivalence", row["proof"])
                self.assertGreater(row["physical_cells"], core["physical_cells"])
                self.assertAlmostEqual(row["area_um2"] - core["area_um2"], row["boundary_area_um2"])
                self.assertEqual(row["estimated_fj"], core["estimated_fj"])
            rejected = compare(paths, max_depth=1)
            self.assertEqual(rejected["ranking"], [])
            self.assertIn("depth", rejected["candidates"][winner]["reasons"][0])

            report = folder / "mapping.json"
            original = json.loads(report.read_bytes())
            for change in ("proof", "candidate", "launch"):
                data = deepcopy(original)
                if change == "proof":
                    data["proof"] = "failed"
                elif change == "candidate":
                    data["selected"] = "different"
                else:
                    data["duplication"]["input_bits"].reverse()
                report.write_text(json.dumps(data))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    compare(paths, require_proof=True)
            report.write_text(json.dumps(original))
            manifest.write_text(manifest.read_text() + " ")
            with self.assertRaisesRegex(ValueError, "manifests differ"):
                compare(paths, require_proof=True)
            graph["output_invert"][0] = not graph["output_invert"][0]
            path.write_text(json.dumps(graph))
            with self.assertRaisesRegex(ValueError, "successful compiler proof"):
                compare([path], require_proof=True)
