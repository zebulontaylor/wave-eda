"""Check the optional variation filter against the saved compact tile."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import autotune
else:
    import autotune
from calibration import ocv


SAVED = Path(__file__).resolve().parents[2] / "wave-lab/reports/calibration"
TILE = SAVED / "tile_cm3100"
SENSOR = autotune.PHYSICAL / "sensor/results.json"


def preset(ppm):
    inputs = autotune.reports(TILE / "timing.json", TILE / "summary.json",
                              TILE / "directional.json", TILE / "manifest.json")
    return autotune.build(inputs, TILE / "summary.json", SENSOR, ocv_ppm=ppm)


class MonitorVariation(unittest.TestCase):
    def test_aperture_at_exact_edge_and_one_ppm_beyond(self):
        pin = dict(name="sample0/D:rise", early_ps=10000, late_ps=10000, setup_ps=0, hold_ps=0)
        monitor = dict(capture_cycles=[1, 1], endpoints=[pin])
        # 10 ns plus 5% plus 20 ps uncertainty and 20 ps skew.
        self.assertEqual(ocv.sensor_margin_fs(monitor, 20, 10540, 10540, 50000), 0)
        self.assertEqual(ocv.sensor_margin_fs(monitor, 20, 10540, 10540, 50001), -10)
        monitor["capture_cycles"][0] = 2
        self.assertEqual(ocv.sensor_margin_fs(monitor, 20, 9460, 9460, 50000), 0)
        self.assertEqual(ocv.sensor_margin_fs(monitor, 20, 9460, 9460, 50001), -10)


@unittest.skipUnless((TILE / "table.json").exists() and SENSOR.exists(), "needs saved lab and sensor inputs")
class GuardedPresets(unittest.TestCase):
    def test_default_unchanged_and_fastest_guarded(self):
        self.assertEqual(preset(0), autotune.read(TILE / "table.json"))
        table = preset(50000)
        self.assertTrue(table["feasible"])
        self.assertEqual(table["skew_ps"], 20)
        self.assertEqual({e["tag"]: e["period_ps"] for e in table["entries"]},
                         dict(tt=3100, ff=2000, ss=12500))
        self.assertTrue(all(e["sensor_margin_fs"] > 0 for e in table["entries"]))
        ss = table["scenarios"]["ss"]
        self.assertEqual(ss["candidates"], 1)
        self.assertEqual(ss["point"]["ocv_checks"]["directional"]["slack_fs"], 12319)

    def test_last_passing_ppm_and_no_fallback(self):
        self.assertTrue(preset(50356)["feasible"])
        rejected = preset(50357)
        self.assertFalse(rejected["feasible"])
        self.assertEqual(rejected["errors"], ["ss: ocv"])
        self.assertEqual(rejected["entries"], [])
        for bad in (True, -1, 1000000):
            with self.assertRaises(ValueError):
                preset(bad)

    def test_missing_stale_or_incomplete_report(self):
        source = ocv.RESULTS / "tile_cm3100_bounds.json"
        with tempfile.TemporaryDirectory() as tmp, patch.object(ocv, "RESULTS", Path(tmp)):
            dest = Path(tmp) / source.name
            with self.assertRaises(ValueError):
                preset(50000)
            data = autotune.read(source)
            data["sha256"]["tt.sdf"] = "different"
            dest.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                preset(50000)
            data = autotune.read(source)
            del data["corners"]["ss"]["rows"]["directional"]
            dest.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                preset(50000)
            data = autotune.read(source)
            data["corners"]["ss"]["rows"]["directional"][0]["early_fs"] = 1
            dest.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                preset(50000)


    def test_fresh_bounds_take_priority_and_fail_closed(self):
        inputs = autotune.reports(TILE / "timing.json", TILE / "summary.json",
                                  TILE / "directional.json", TILE / "manifest.json")
        source = ocv.RESULTS / "tile_cm3100_bounds.json"
        with tempfile.TemporaryDirectory() as tmp, patch.object(autotune, "measure", return_value=inputs):
            gate = Path(tmp)
            # Change the exact SPEF digest as in a fresh extraction. Retain the
            # saved timing and SDF digests to test their independent binding.
            spef = gate / "routed.spef"
            spef.write_text("fresh SPEF fixture")
            summary = autotune.read(TILE / "summary.json")
            summary["sha256"]["routed.spef"] = autotune.digest(spef)
            (gate / "summary.json").write_text(json.dumps(summary))
            bounds = autotune.read(source)
            bounds["sha256"]["routed.spef"] = autotune.digest(spef)
            (gate / "bounds.json").write_text(json.dumps(bounds))
            result = autotune.generate(gate, gate, SENSOR, ocv_ppm=50000)
            self.assertTrue(result["feasible"])
            self.assertEqual(result["sha256"]["bounds.json"], autotune.digest(gate / "bounds.json"))
            with self.assertRaises(ValueError):
                autotune.generate(gate, gate, SENSOR, ocv_ppm=50000, ocv_bounds=source)
            spef.write_text("changed again")
            with self.assertRaisesRegex(ValueError, "routed.spef changed"):
                autotune.generate(gate, gate, SENSOR, ocv_ppm=50000)


if __name__ == "__main__":
    unittest.main()
