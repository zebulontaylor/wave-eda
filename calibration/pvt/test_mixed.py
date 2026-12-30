from pathlib import Path
import unittest

from calibration.pvt import mixed, solve
from variation.pvt import study

HERE = Path(__file__).resolve().parent


class MixedTests(unittest.TestCase):
    def test_input_requires_positive_residual_after_bank_shift(self):
        # A 5% shift of 21 fs rounds up to 2 fs. Setup and hold allow
        # equality. The input aperture must have a positive fs left.
        data = {"bank_offset_fs": 21}
        slack = dict(setup=2, hold=2, launch_setup=3, launch_hold=3, directional=1)
        self.assertEqual(mixed.bank_margin(data, slack), 0)
        for key in ("launch_setup", "launch_hold"):
            self.assertIsNone(mixed.bank_margin(data, slack | {key: 2}))

    def test_maximize_weakest_tolerance_with_faster_tie_break(self):
        grids = {"one": {10: 5, 20: 7, 30: 8}, "two": {10: 5, 20: 7, 30: 8}}
        scores = {"one": {10: 9, 20: 8, 30: 9}, "two": {10: 2, 20: 8, 30: 8}}
        choice = solve.choose(grids, list(grids), scores)
        self.assertEqual((choice["period_ps"], choice["margin_fs"]), (20, 7))

    def test_shifted_grids_match_variation_study(self):
        reference = solve.autotune.read(study.HERE / "results.json")
        for name in ("tile_cm3100", "tile_r3"):
            path = study.DATAPATH / f"{name}.json"
            report, nominal, _, _, _ = solve.inputs(path, study.MONITOR, 4, 0)
            shifted, scores, _, standard = mixed.qualify(path, report, nominal)
            for corner, row in reference[name]["corners"].items():
                self.assertEqual(list(standard[corner]), row["grid_ps"])
                self.assertEqual(list(shifted[corner]), row["shifted_grid_ps"])
                self.assertTrue(all(scores[corner][p] >= 50000 for p in shifted[corner]))

    def test_mismatched_sensor_source(self):
        with self.assertRaisesRegex(ValueError, "belongs to another sensor"):
            mixed.build(study.DATAPATH / "tile_cm3100.json", study.MONITOR)

    def test_measured_tables_and_shared_decoder(self):
        for variant in mixed.SOURCES:
            decoder = None
            monitor = study.MONITOR.with_name(f"{variant}.json")
            for design in study.DESIGNS:
                path = study.DATAPATH / f"{design}.json"
                table = mixed.build(path, monitor, variant=variant)
                self.assertEqual(table, solve.autotune.read(HERE / variant / path.name))
                if (variant, design) == ("mixed4", "tile_r3"):
                    self.assertFalse(table["entries"])
                    self.assertEqual(table["conflicts"][0]["counts"], [3] * 4)
                    continue
                self.assertTrue(table["feasible"])
                rows = [e["counts"] for e in table["entries"]]
                self.assertEqual(len(rows), 11 if variant == "mixed4r" else 10)
                self.assertEqual([e["clk_code"] for e in table["entries"]], list(range(1, len(rows) + 1)))
                if decoder is None:
                    decoder = rows
                self.assertEqual(decoder, rows)
                self.assertEqual(sum(len(e["corners"]) for e in table["entries"]), 14)
                if design == "binary_dot":
                    self.assertEqual(table["data_ocv_ppm"], 0)
                else:
                    self.assertGreaterEqual(table["data_limit_ppm"], 50000)
                    self.assertEqual(table["launch_bank_ppm"], 50000)
                    self.assertEqual(table["skew_ps"], 20)
                    self.assertTrue(all(c["shifted_pass"] for n, c in table["corners"].items()
                                        if n not in table["rejected"]))

    def test_sensor_tolerance_separate_from_data(self):
        for variant, ppm, slack in (("mixed4", 10091, 141), ("mixed4r", 6265, 122)):
            monitor = study.MONITOR.with_name(f"{variant}.json")
            path = study.DATAPATH / "tile_cm3100.json"
            result = mixed.build(path, monitor, ppm, variant=variant)
            self.assertTrue(result["feasible"])
            self.assertEqual(result["supported_limit_ppm"], ppm)
            self.assertEqual(min(c["guarded_margin_ps"] for n, c in result["corners"].items()
                                 if n not in result["rejected"]), slack)
            self.assertFalse(mixed.build(path, monitor, ppm + 1, variant=variant)["entries"])
