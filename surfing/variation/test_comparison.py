"""Check the launch screen and the shared inputs of the faster-clock comparison."""

import json
import unittest

from replay import routed, skew
from surfing.variation import accelerated, cadence, comparison, controls, fields, sense2, study


HERE = comparison.HERE


class ComparisonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((HERE / "comparison.json").read_bytes())
        cls.rows = cls.report["corners"]

    def test_launch_hold(self):
        # A 100 ps positive offset leaves 25 ps before the next drive at T=250 ps.
        src = routed.Source("data", 140000, 1, 1, 30, 40)
        circuit = routed.Circuit({"a/Q": src}, [], {"b/D": 40000})
        ref = dict(capture="b", uncertainty_ps=20, pins_fs={
            "a": dict(SETUP=[20000, 40000], HOLD=[-10000, 4001])})
        screen = comparison.screen(circuit, ref, 250, dict(a=(3, 2)))
        self.assertEqual(screen["offset_fs"], [100000, 100000])
        self.assertEqual(screen["input_setup_fs"], 125000 + 100000 - 40 - 80000)
        self.assertEqual(screen["input_hold_fs"], 25000 + 40 - 26002)
        self.assertGreater(skew.launch_check(circuit, ref, 250)["input_hold_fs"], 0)

    def test_shared_sources(self):
        self.assertEqual(self.report, comparison.report(self.rows))
        self.assertEqual(set(self.rows), set(study.CORNERS))
        fixed = json.loads((HERE / "fixed.json").read_bytes())
        self.assertEqual(self.report["confirmation"], fixed["holdout"])
        for group in self.rows.values():
            for row in [group["tile_r3"], group["compact_cut15"], *group["tx4"].values()]:
                self.assertEqual(set(row["long"]), {k for k, _, _ in study.tests(5)})
                self.assertTrue(row["long"]["nominal"]["passed"])
                for key in ("independent", "confirmation"):
                    self.assertEqual(len(row[key]), fields.DIES)

    def test_launch_reference(self):
        paths = skew.records("tile_r3")
        cases = json.loads(paths["replay"].read_bytes())["cases"]
        original = json.loads((HERE / "controls.json").read_bytes())["layouts"]["compact_cut15"]
        for corner, group in self.rows.items():
            row = group["tile_r3"]
            nominal = row["long"]["nominal"]
            archived = cases[corner]
            self.assertEqual(row["period_ps"], comparison.R3[corner])
            self.assertEqual(row["first_source_fs"], archived["first_source_fs"])
            self.assertEqual(row["sha256"][corner+".sdf"], archived["sdf_sha256"])
            self.assertEqual(row["reference_sha256"],
                             {k: skew.digest(paths[k]) for k in ("launch", "replay")})
            self.assertEqual(row["launch_delays"], [f"wp_launch_delay_{i}" for i in range(3)])
            for key in ("changes", "captures", "sample_errors", "trace_errors"):
                self.assertEqual(nominal["cae"][key], archived[key])
            for key in ("hold_min_fs", "setup_min_fs"):
                self.assertEqual(nominal[key], archived[key])
            for run in [*row["long"].values(), *row["independent"], *row["confirmation"]]:
                self.assertEqual(run["passed"], (run["input_hold_fs"] > 0 and run["input_setup_fs"] > 0
                                                and not run["aperture_errors"] and not run["sample_errors"]))
            cut = group["compact_cut15"]
            self.assertEqual(cut["period_ps"], controls.GUARDED["compact_cut15"][corner])
            self.assertEqual(cut["long"], original[corner]["guarded"])

    def test_faster_pulses(self):
        for corner, group in self.rows.items():
            for name, row in group["tx4"].items():
                model, digest = accelerated.network(corner, ss2450=corner == "ss")
                if name == "sense2":
                    model.io.update(json.loads(sense2.MEASURED.read_bytes())["envelope"][corner])
                self.assertEqual(row["period_ps"], model.period)
                self.assertEqual(row["period_ps"], comparison.TX4[corner])
                self.assertEqual(row["sha256"], cadence.hashes(model))
                self.assertEqual(row["tx_sha256"], digest)
                if "reused" in row:
                    source = json.loads((HERE / row["reused"]).read_bytes())["corners"][corner]
                    if corner == "ss":
                        source = source[name]
                    for key in ("long", "independent"):
                        self.assertEqual(row[key], source[key])
                for run in row["long"].values():
                    self.assertEqual(run["passed"], run["good"] == fields.LONG)
                for run in row["independent"] + row["confirmation"]:
                    self.assertEqual(run["first"] is None, run["good"] == fields.SHORT)
