"""Check period and phase together, including the launch aperture and duty limits."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from calibration import aperture, autotune, ocv, programmable
from variation import bounds

if __package__:
    from .test_autotune import sensor
    from .test_launch_aware import sample
else:
    from test_autotune import sensor
    from test_launch_aware import sample


def fixture():
    timing = dict(uncertainty_ps=20, corners=[])
    pulses, directional, strobe = {}, {}, dict(corners={})
    for tag, name in autotune.CORNERS.items():
        pin = dict(name="q/D", early_ps=1170, late_ps=2031, setup_ps=0, hold_ps=0)
        node = dict(name="x/Y", early_ps=20, late_ps=680, guard_ps=20)
        timing["corners"].append(dict(name=name, endpoints=[pin], internal=[node]))
        pulses[name] = 600
        directional[tag] = dict(source="x/Y", sink="y/A", threshold_fs=740000, min_period_ps=761)
        codes = []
        for code in range(8):
            phase = (code - 1) * 100
            row = dict(code=code, phase_ps=phase, min_high_ps=200, min_low_ps=200)
            for clock, delay in (("launch", 200), ("capture", 200 + phase)):
                row.update({clock + "_rise_ps": delay, clock + "_fall_ps": delay,
                            clock + "_min_high_ps": 200, clock + "_min_low_ps": 200})
            codes.append(row)
        strobe["corners"][tag] = dict(codes=codes)
    return timing, pulses, directional, strobe


class Programmable(unittest.TestCase):
    def setUp(self):
        self.timing, self.pulses, self.directional, self.strobe = fixture()
        self.inputs, self.manifest, self.hashes = sample()

    def screen(self, **options):
        launch = aperture.bind(self.inputs, self.manifest, 20, self.hashes)
        result = programmable.select(self.timing, self.pulses, self.directional, launch,
                                     self.strobe, jitter_ps=0, drift_ppm=0, **options)
        return result["scenarios"]["tt"]

    def test_ocv_pulse_reserve_is_per_half_cycle(self):
        needs = dict(setup=0, hold=-1500000, internal=0, directional=0,
                     launch_setup=0, launch_hold=0, pulse=960000)
        clock = dict(step_ps=100, margin_ps=25, jitter_ps=0, drift_ppm=0,
                     capture_cycles=2, ocv_ppm=50000)
        point = programmable.sweep(needs, {}, [], clock)["point"]
        # A 1000 ps period leaves only 20 ps on each half of the pulse.
        self.assertEqual(point["period_ps"], 1100)
        self.assertEqual(point["margins_fs"]["clock"], 70000)

    def test_edge_sampling_rejects_negative_hold_credit(self):
        for corner in self.timing["corners"]:
            corner["endpoints"][0].update(early_ps=1090, hold_ps=-199)
        self.assertEqual(self.screen()["fixed"]["period_ps"], 1100)
        self.assertIsNone(self.screen(sample_at_edge=True)["fixed"])
        self.assertEqual(self.screen()["fixed"]["period_ps"], 1100)

    def test_sampled_variation_recovers_pin_dropped_from_signed_envelope(self):
        corner = self.timing["corners"][0]
        corner["endpoints"][0].update(early_ps=1180, hold_ps=-20)
        corner["endpoints"].append(dict(name="r/D", early_ps=1150, late_ps=2000,
                                        setup_ps=0, hold_ps=-80))
        # q dominates r with the signed checks. Clipping the 60 ps hold
        # credit makes r limiting, including its 10 ps extra insertion.
        rows = dict(hold=[bounds.constraint("q/D", 1180000, early=1190000)],
                    setup=[bounds.constraint("q/D", -2051000, late=2041000)])
        variation = dict(rows=rows, capture_ps={"q": 210, "r": 210}, clock_floor_ps=200)
        sampled = programmable.sampled_rows(corner, 20, variation)
        checks = bounds.margins(sampled, dict(setup=-20000, hold=-20000), 50000, 50000)
        self.assertEqual(checks["hold"]["node"], "r/D")
        self.assertEqual(checks["hold"]["slack_fs"], 1072000)
        self.assertEqual(len(rows["hold"]), 1)
        # A prepared envelope without the clock map must still be conservative.
        del variation["capture_ps"]
        sampled = programmable.sampled_rows(corner, 20, variation)
        checks = bounds.margins(sampled, dict(setup=-20000, hold=-20000), 50000, 50000)
        self.assertEqual(checks["hold"]["slack_fs"], 1069000)

    def test_fastest_code_and_zero_phase_are_separate(self):
        row = self.screen()
        self.assertEqual(row["fixed"]["period_ps"], 1100)
        point = row["point"]
        self.assertEqual((point["period_ps"], point["code"], point["phase_ps"]), (1000, 2, 100))
        self.assertEqual(point["capture_ps"], 2100)
        self.assertEqual(point["margin_fs"], 48000)
        self.assertEqual(self.screen(margin_ps=49)["point"]["period_ps"], 1100)
        self.strobe = None
        self.assertEqual(self.screen()["point"], row["fixed"])

    def test_launch_input_does_not_track_capture_phase(self):
        self.inputs["tt"]["pins_fs"]["a"]["SETUP"][1] = 479999
        row = self.screen()
        self.assertEqual(row["point"]["period_ps"], 1000)
        self.assertEqual(row["point"]["margins_fs"]["launch_setup"], 0)
        self.inputs["tt"]["pins_fs"]["a"]["SETUP"][1] += 1
        row = self.screen()
        self.assertEqual(row["launch_min_period_ps"], 1100)
        self.assertEqual(row["point"]["period_ps"], 1100)

    def test_duty_distortion_and_source_width(self):
        codes = self.strobe["corners"]["tt"]["codes"]
        codes[2].update(capture_fall_ps=500, min_low_ps=400)
        row = self.screen()
        self.assertEqual(row["codes"][2]["pulse_min_period_ps"], 1002)
        self.assertEqual(row["point"]["period_ps"], 1100)
        for code in codes:
            code.update(min_high_ps=650)
        row = self.screen()
        self.assertIsNone(row["point"])
        self.assertEqual(row["fixed"]["period_ps"], 1100)
        self.assertGreater(row["closest"]["deficit_fs"], 0)

    def test_directional_equality_and_internal_failure(self):
        self.directional["tt"].update(threshold_fs=980000, min_period_ps=1001)
        self.assertEqual(self.screen()["point"]["period_ps"], 1100)
        self.timing["corners"][1]["internal"][0]["late_ps"] = 1800
        row = self.screen()
        self.assertIsNone(row["point"])
        self.assertLess(row["closest"]["margins_fs"]["internal"], 0)

    def test_shift_and_rounding_guards(self):
        self.timing["corners"][1]["endpoints"][0].update(late_ps=2480, early_ps=1550)
        row = self.screen()
        # At 1000 ps the +500 ps tap is exactly half a cycle. The
        # next period allows +400 ps while retaining a unique index.
        self.assertEqual(row["point"]["period_ps"], 1100)
        codes = programmable.settings(self.strobe, "tt", 600, 50000)
        self.assertEqual(codes[2]["phase_error_ps"], 26)
        self.assertEqual(codes[2]["distortion_ps"], 31)

    def test_reject_missing_corner_code_or_invalid_grid(self):
        for option in (dict(step_ps=3), dict(margin_ps=-1), dict(ocv_ppm=50000)):
            with self.assertRaises(ValueError):
                self.screen(**option)
        codes = self.strobe["corners"]["tt"]["codes"]
        codes[0]["phase_ps"] = 0
        with self.assertRaisesRegex(ValueError, "inconsistent phase"):
            self.screen()
        codes.pop()
        with self.assertRaisesRegex(ValueError, "eight"):
            self.screen()
        self.strobe["corners"].pop("ss")
        with self.assertRaisesRegex(ValueError, "complete"):
            self.screen()

    def test_reject_ambiguous_sensor_program(self):
        launch = aperture.bind(self.inputs, self.manifest, 20, self.hashes)
        table = programmable.select(self.timing, self.pulses, self.directional, launch, self.strobe)
        samples = sensor()
        samples["corners"]["ss"].update(code=1, capture_cycles=[1, 2])
        program = programmable.program(table, samples)
        self.assertFalse(program["feasible"])
        self.assertEqual(program["entries"], [])
        self.assertIn("ss: overlapping sensor code 1", program["errors"])


R3 = Path(__file__).resolve().parents[2] / "wave-lab/reports/calibration/robust/validation/tile_r3"
STROBE = autotune.PHYSICAL / "strobe/results.json"
SENSOR = autotune.PHYSICAL / "sensor/results.json"


@unittest.skipUnless(all(path.exists() for path in (R3, STROBE, SENSOR)), "needs saved timing inputs")
class RoutedProgram(unittest.TestCase):
    def test_extract_for_new_route_and_reject_explicit_mismatch(self):
        timing, pulses, directional, _ = autotune.reports(
            R3 / "timing.json", R3 / "summary.json", R3 / "directional.json", R3 / "manifest.json")
        summary = autotune.read(R3 / "summary.json")
        with tempfile.TemporaryDirectory() as tmp, patch.object(ocv, "RESULTS", Path(tmp)):
            path = R3 / "bounds.json"
            args = (summary, timing, pulses, directional, 50000)
            expected = ocv.load(*args, path)
            self.assertEqual(ocv.load(*args, extract=lambda: autotune.read(path))[0], expected[0])
            with self.assertRaisesRegex(ValueError, "matching routed"):
                ocv.load(*args, SENSOR, extract=lambda: autotune.read(path))

    def test_r3_fixed_and_programmable_under_stress(self):
        timing, pulses, directional, hashes = autotune.reports(
            R3 / "timing.json", R3 / "summary.json", R3 / "directional.json", R3 / "manifest.json")
        launch = aperture.bind(autotune.read(R3 / "launch_inputs.json"), autotune.read(R3 / "manifest.json"),
                               timing["uncertainty_ps"], hashes, ocv_ppm=50000)
        variation, _ = ocv.load(autotune.read(R3 / "summary.json"), timing, pulses, directional,
                                50000, R3 / "bounds.json")
        table = programmable.select(timing, pulses, directional, launch, autotune.read(STROBE),
                                    ocv_ppm=50000, variation=variation)
        program = programmable.program(table, autotune.read(SENSOR))
        self.assertTrue(program["feasible"])
        with patch.object(ocv, "sensor_margin_fs", return_value=24999):
            marginal = programmable.program(dict(table, margin_ps=25), autotune.read(SENSOR))
        self.assertFalse(marginal["feasible"])
        self.assertEqual(marginal["entries"], [])
        self.assertIn("ss: insufficient sensor margin", marginal["errors"])
        self.assertEqual([(e["tag"], e["period_ps"], e["code"], e["phase_ps"])
                          for e in program["entries"]],
                         [("ss", 12400, 1, 424), ("tt", 2700, 6, 684), ("ff", 1800, 4, 277)])
        for tag, row in table["scenarios"].items():
            self.assertEqual(row["fixed"]["period_ps"],
                             autotune.read(R3 / "ocv/table.json")["scenarios"][tag]["point"]["period_ps"])
            self.assertGreaterEqual(row["point"]["margin_fs"], 0)


if __name__ == "__main__":
    unittest.main()
