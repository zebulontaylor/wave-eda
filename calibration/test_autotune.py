import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from . import autotune as auto
else:
    import autotune as auto


def tile():
    corners, pulses, directional = [], {}, {}
    for tag, name in auto.CORNERS.items():
        t = dict(ff=3100, tt=4800, ss=18200)[tag]
        pin = dict(name="q/D", early_ps=t + 140, late_ps=2 * (t - 120) - 20, setup_ps=0, hold_ps=0)
        node = dict(name="x/Y", early_ps=20, late_ps=t - 200, guard_ps=20)
        corners.append(dict(name=name, endpoints=[pin], internal=[node]))
        pulses[name] = t - 200
        directional[tag] = dict(min_period_ps=t - 100)
    return dict(corners=corners, uncertainty_ps=20), pulses, directional


def sensor():
    samples = {}
    for tag, code, indices in (("ff", 3, [1, 1]), ("tt", 1, [1, 2]), ("ss", 0, [2, 5])):
        samples[tag] = dict(code=code, capture_cycles=indices, min_reference_ps=9500,
                            max_reference_ps=None if tag == "ff" else 10500, pulse_min_period_ps=8000)
    return dict(reference_ps=10000, hold_cycles=8, corners=samples)


class AutotuneTests(unittest.TestCase):
    def setUp(self):
        self.rows = auto.characterize(*tile())
        self.sensor = sensor()

    def test_sensor_indexes_external_presets(self):
        result = auto.calibrate(self.rows, self.sensor)
        self.assertTrue(result["feasible"])
        self.assertEqual([(r["lo"], r["hi"], r["clk_code"], r["period_ps"]) for r in result["entries"]],
                         [(0, 0, 3, 18200), (1, 1, 2, 4800), (3, 3, 1, 3100)])
        self.assertEqual(self.rows["ss"]["point"]["period_margin_ps"], 76)

    def test_three_cycle_fastest_nominal_code(self):
        data, pulses, directional = tile()
        for corner in data["corners"]:
            t = pulses[corner["name"]] + 200
            corner["endpoints"][0].update(early_ps=2*t + 250, late_ps=3*t - 380)
        rows = auto.characterize(data, pulses, directional, capture_cycles=3)
        self.assertEqual(rows["tt"]["periods_ps"], [4800, 4900])
        self.assertEqual(rows["tt"]["point"]["period_ps"], 4800)
        with self.assertRaises(ValueError):
            auto.characterize(data, pulses, directional, capture_cycles=3, variation=lambda *_: {})
        with self.assertRaises(ValueError):
            auto.characterize(data, pulses, directional, capture_cycles=4)

    def test_ambiguous_invalid_and_late_samples_fail_closed(self):
        for code, cycles in [(1, [1, 2]), (2, [2, 1]), (0, [2, 6]), (3, [2, 5])]:
            with self.subTest(code=code, cycles=cycles):
                self.sensor["corners"]["ss"].update(code=code, capture_cycles=cycles)
                result = auto.calibrate(self.rows, self.sensor)
                self.assertFalse(result["feasible"])
                self.assertEqual(result["entries"], [])

    def test_wrong_controller_or_missing_corner(self):
        for bad in (dict(self.sensor, reference_ps=5000), dict(self.sensor, hold_cycles=12),
                    dict(self.sensor, corners={})):
            with self.assertRaises(ValueError):
                auto.calibrate(self.rows, bad)

    def test_reference_edges_and_short_pulse(self):
        sample = self.sensor["corners"]["tt"]
        for key, ok, bad in (("min_reference_ps", 9985, 9986), ("max_reference_ps", 10015, 10014),
                             ("pulse_min_period_ps", 9980, 9981)):
            sample[key] = ok
            self.assertTrue(auto.calibrate(self.rows, self.sensor)["feasible"])
            sample[key] = bad
            self.assertFalse(auto.calibrate(self.rows, self.sensor)["feasible"])
            sample[key] = ok

    def test_directional_bound_shifts_selection_and_can_close_window(self):
        timing, pulses, directional = tile()
        for lower, choice in ((3091, 3200), (3192, None), (3221, None)):
            directional["ff"]["min_period_ps"] = lower
            rows = auto.characterize(timing, pulses, directional)
            self.assertEqual((rows["ff"]["point"] or {}).get("period_ps"), choice)
            self.assertEqual(auto.calibrate(rows, self.sensor)["feasible"], choice is not None)

    def test_unsafe_grid_or_guards_reject_whole_table(self):
        for options in (dict(step_ps=1000), dict(jitter_ps=110), dict(drift_ppm=10000)):
            rows = auto.characterize(*tile(), **options)
            self.assertFalse(auto.calibrate(rows, self.sensor, **options)["feasible"])
        for options in (dict(step_ps=9), dict(jitter_ps=-1), dict(drift_ppm=1000000)):
            with self.assertRaises(ValueError):
                auto.characterize(*tile(), **options)

    def test_saved_table_includes_all_decisions(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.json"
            result = auto.calibrate(self.rows, self.sensor)
            path.write_text(json.dumps(result))
            auto.compare(path, result)
            result["entries"][0]["period_ps"] += 100
            with self.assertRaises(ValueError):
                auto.compare(path, result)

    def test_preflight_requires_matching_route_and_strict_threshold(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            timing, pulses, directional = tile()
            (folder / "timing.json").write_text(json.dumps(timing))
            (folder / "routed.v").write_text("fixture")
            hashes = {n: auto.digest(folder / n) for n in ("timing.json", "routed.v")}
            summary = dict(top="fixture", routed=True, sha256=hashes, internal_pins=1,
                           endpoint_rows=1, flops=2, corners={})
            manifest = dict(top="fixture", source_sha256=hashes, sha256=hashes, annotation={})
            for tag, name in auto.CORNERS.items():
                sdf = folder / (tag + ".sdf")
                sdf.write_text(tag)
                manifest["annotation"][tag] = dict(sdf_sha256=auto.digest(sdf), flops=2)
                summary["corners"][name] = dict(slew_or_cap_violations=False,
                                                pulse=dict(min_period_ps=pulses[name], checks=4))
                row = directional[tag]
                row.update(uncertainty_ps=20, threshold_fs=(row["min_period_ps"] - 21) * 1000,
                           sdf_sha256=auto.digest(sdf))
            for filename, data in (("manifest", manifest), ("summary", summary), ("directional", directional)):
                (folder / (filename + ".json")).write_text(json.dumps(data))
            self.assertEqual(auto.measure(folder, folder)[2], directional)
            sdf.write_text("stale")
            with self.assertRaisesRegex(ValueError, "changed since export"):
                auto.measure(folder, folder)
            directional["ss"]["min_period_ps"] -= 1
            (folder / "directional.json").write_text(json.dumps(directional))
            with self.assertRaisesRegex(ValueError, "directional floor"):
                auto.measure(folder, folder)


if __name__ == "__main__":
    unittest.main()
