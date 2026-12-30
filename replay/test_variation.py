import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay import cases, stress, variation


LAYOUT = """DIEAREA ( 0 0 ) ( 200 100 ) ;
 - L cell + PLACED ( 50 25 ) N ;
 - C cell + SOURCE TIMING + PLACED ( 100 50 ) N ;
 - U cell + FIXED ( 150 75 ) FS ;
"""
WIRE = "(INTERCONNECT L/Q U/D (0.001000:0.002000:0.003000) (0.001000:0.002000:0.003000))"
ARC = "(1.000000:2.000000:3.000000) (0.000010:0.000020:0.000030)"
SDF = f"""(TIMESCALE 1ns)
(INSTANCE)
{WIRE}
(INSTANCE L)
(IOPATH (posedge CLK) Q {ARC})
(INSTANCE C)
(IOPATH A X {ARC})
(INSTANCE U)
(COND B
 (IOPATH A X {ARC}))
(COND !B
 (IOPATH A X {ARC}))
"""


class VariationTest(unittest.TestCase):
    def test_static_scaling_and_fs_rounding(self):
        self.assertEqual(variation.derate(SDF, LAYOUT, "x", 0), (SDF, 0))
        shifted, count = variation.derate(SDF, LAYOUT, "upper", -5)
        self.assertEqual(count, 1)
        self.assertIn(WIRE, shifted)
        self.assertEqual(shifted.count(ARC), 2)
        self.assertEqual(shifted.count("(0.950000:1.900000:2.850000) (0.000010:0.000019:0.000029)"), 2)
        split, count = variation.derate(SDF, LAYOUT, "split", -5)
        self.assertEqual(count, 3)
        self.assertIn("(IOPATH (posedge CLK) Q (1.050000:2.100000:3.150000)", split)

    def test_gradients_at_placement_origin(self):
        for mode in ("x", "y"):
            ratios = variation.factors(LAYOUT, mode, 5)
            self.assertEqual({cell: n/d for cell, (n, d) in ratios.items()},
                             {"L": 0.975, "C": 1, "U": 1.025})

    def test_reject_invalid_fields_and_missing_cells(self):
        for mode, pct in [("z", 1), ("x", -100), ("upper", True)]:
            with self.assertRaises(ValueError):
                variation.derate(SDF, LAYOUT, mode, pct)
        for data in (SDF.replace("1ns", "1ps"), SDF.replace("INSTANCE C", "INSTANCE U"),
                     SDF.replace("INSTANCE C", "INSTANCE M"), SDF.replace("1.000000", "1.0")):
            with self.assertRaises(ValueError):
                variation.derate(data, LAYOUT, "upper", -5)

    def test_scale_signed_requirements_before_rounding(self):
        rows = [dict(name="U/D:" + edge, setup_ps=22, hold_ps=-10) for edge in ("rise", "fall")]
        timing = dict(uncertainty_ps=20, corners=[dict(name="ss_corner", endpoints=rows)])
        ratios = variation.factors(LAYOUT, "upper", -5)
        with TemporaryDirectory() as tmp:
            paths = Path(tmp) / "paths.tsv"
            header = "pin\tsense\tedge\tmargin_ps\n"
            body = [f"U/D\t{sense}\t{edge}\t{ps}\n" for edge in ("rise", "fall")
                    for sense, ps in (("min", -10.1), ("max", 21.1))]
            paths.write_text(header + "".join(body))
            scaled = variation.scaled_margins(timing, "ss", ["U/D"], paths, ratios)
            self.assertEqual(scaled, {"U/D": [(41000, 11000)] * 2})
            self.assertEqual(stress.margins(timing, "ss", ["U/D"]), {"U/D": [(42000, 10000)] * 2})
            paths.write_text(header + "".join(body[:-1]))
            with self.assertRaises(ValueError):
                variation.scaled_margins(timing, "ss", ["U/D"], paths, ratios)


class SavedWitnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        summary = Path(__file__).parent / "results/variation_tile_joint2.json"
        cls.report = json.loads(summary.read_text())
        cls.fields = cls.report["fields"]

    def test_split_layout_comparison(self):
        root = Path(__file__).parent / "results"
        for layout, tag, ps in (("tile_cm3100", "cm3100", 12400),
                                ("tile_cm2700", "cm2700", 10700),
                                ("tile_clone_robust", "clone", 17300)):
            with self.subTest(layout=layout):
                replay = json.loads((root / f"variation_{layout}.json").read_text())
                comparison = json.loads((root / f"split_{tag}_ss{ps}.json").read_text())
                cae = comparison["cases"][f"ss_{ps}"]
                self.assertTrue(cae["passed"] and cae["checked_vcs"] and replay["cuda_checked"])
                runs = [r for field in replay["fields"].values() for r in field["runs"].values()]
                self.assertEqual(len(runs), 28)
                for row in runs:
                    self.assertEqual(row["captures"], 400000)
                    self.assertFalse(row["sample_errors"] or row["aperture_errors"] or row["overflow"])
                split = replay["fields"]["ss_split_-5"]
                self.assertEqual(split["sdf_sha256"], cae["sdf_sha256"])
                self.assertEqual(split["runs"][str(ps)]["changes"], cae["changes"])
                points = stress.operating_points({"ss": ps}, 5, 1000)
                self.assertEqual(set(split["runs"]), {str(p) for _, p in points.values()})

    def test_same_sdf_and_first_wrong_bit_in_cae(self):
        root = Path(__file__).parent / "results"
        for prefix, field, p, launch in (("synthetic", "upper", 18200, 142),
                                          ("synthetic", "upper", 17650, None),
                                          ("split", "split", 18200, 142),
                                          ("split", "split", 18000, 1264)):
            archive = json.loads((root / f"{prefix}_ss{p}.json").read_text())
            case = archive["cases"][f"ss_{p}"]
            swept = self.fields[f"ss_{field}_-5"]
            self.assertEqual(case["sdf_sha256"], swept["sdf_sha256"])
            self.assertTrue(case["checked_vcs"])
            self.assertEqual(case["trace_errors"], 0)
            if launch is None:
                self.assertEqual(case["captures"], 400000)
                self.assertTrue(case["passed"])
            else:
                self.assertEqual(case["vcs_failure"]["launch_id"], launch)
                self.assertEqual(case["vcs_failure"], case["first_sample_error"])
                self.assertEqual(case["vcs_failure"]["pin"], "_2134_/D" if launch == 1264 else "_2096_/D")
            if str(p) in swept["runs"]:
                self.assertEqual(case["first_sample_error"], swept["runs"][str(p)]["first_sample_error"])

    def test_same_sdf_at_all_recovery_points(self):
        self.assertTrue(self.report["cuda_checked"])
        for tag, p in (("tt", 4800), ("ff", 3100), ("ss", 18200)):
            nominal = self.fields[f"{tag}_nominal_0"]
            self.assertEqual(nominal["sdf_sha256"], nominal["source_sdf_sha256"])
            row = nominal["runs"][str(p)]
            self.assertTrue(row["passed"] and row["checked_vcs"])
            self.assertEqual(row["captures"], 400000)
        changed = self.fields["ss_upper_-5"]
        self.assertNotEqual(changed["sdf_sha256"], changed["source_sdf_sha256"])
        bad = changed["runs"]["18200"]
        self.assertEqual(bad["sample_errors"], 5)
        self.assertEqual(bad["first_sample_error"]["launch_id"], 142)
        self.assertEqual(bad["pair"]["dt_fs"], -90859)
        self.assertEqual(bad["pair"]["repeated_actual"], 1)
        for _, ps in stress.operating_points({"ss": 17650}, 5, 1000).values():
            row = changed["runs"][str(ps)]
            self.assertTrue(row["passed"])
            self.assertEqual(row["nominal_aperture_errors"], 0)
            self.assertEqual(row["pair"]["dt_fs"], -90859 + (18200 - ps) * 1000)

    def test_independent_transitions_exclude_common_period_in_nominal_window(self):
        row = self.fields["ss_split_-5"]["runs"]["18200"]
        early, late = row["pair"], row["settling"]
        for witness, index in ((early, 0), (late, 1)):
            result = cases._result(self.report["top"], 32, int(witness["words"][index], 16))
            self.assertEqual((result >> witness["bit"]) & 1, witness["expected"])
        # The falling edge replaces the older 1 at T. The other receiver
        # still reads 0 at 2T until its last rise.
        fall = row["period_ps"] * 1000 + early["dt_fs"]
        (low, zero), (rise, one) = late["events_fs"][-2:]
        self.assertEqual((early["expected"], zero, one), (1, 0, 1))
        self.assertLess(low, 2 * 17660000)
        self.assertLess(2 * fall, rise)
