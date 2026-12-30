"""Exercise launch-pin filtering and the selected clock's input margin."""

from hashlib import sha256
import unittest

if __package__:
    from .test_autotune import auto, sensor, tile
else:
    from test_autotune import auto, sensor, tile
from calibration import aperture


def sample():
    inputs, hashes, annotations = {}, {}, {}
    for tag in auto.CORNERS:
        checks = {"SETUP": [0, 0], "HOLD": [0, 0], "wire": [0, 0]}
        hashes[tag + ".sdf"] = sha256(tag.encode()).hexdigest()
        raw = sha256((tag + "-checks").encode()).hexdigest()
        annotations[tag] = dict(raw_sdf_sha256=raw, sdf_sha256=hashes[tag + ".sdf"], flops=2)
        inputs[tag] = dict(pins_fs={"a": checks}, clocks_fs={"q": 0, "a": 0}, capture="q",
                           uncertainty_ps=20, sdf_sha256=hashes[tag + ".sdf"], raw_sdf_sha256=raw)
    return inputs, dict(launches=["a"], captures=["q"], annotation=annotations), hashes


class LaunchSelectionTests(unittest.TestCase):
    def test_combined_search_skips_unsafe_first_data_code(self):
        def variation(tag, period):
            return {"hold": dict(passed=True, slack_fs=9000)}

        data_only = auto.characterize(*tile(), variation=variation)
        self.assertEqual(data_only["ff"]["point"]["period_ps"], 3100)
        for kind in ("setup", "hold"):
            with self.subTest(kind=kind):
                inputs, manifest, hashes = sample()
                pins = inputs["ff"]["pins_fs"]["a"]
                # The longest wire is on the opposite polarity from worst hold.
                # 5% of 1001 fs rounds up to 51 fs on both input edges.
                pins["wire"][1] = 1001
                if kind == "hold":
                    inputs["ff"]["clocks_fs"]["a"] = 1502949
                else:
                    pins["SETUP"][1] = 1492948
                measure = aperture.bind(inputs, manifest, 20, hashes, ocv_ppm=50000)
                row = auto.characterize(*tile(), variation=variation, launch=measure)["ff"]
                rejected = row["first_rejected_launch"]
                self.assertEqual(rejected["period_ps"], 3100)
                self.assertEqual(rejected["extra_fs"], 20051)
                self.assertEqual(rejected[kind + "_fs"], 0)
                self.assertEqual(row["point"]["period_ps"], 3200)
                self.assertEqual(row["point"]["launch"]["ocv"][kind + "_fs"], 50000)
                self.assertEqual(row["point"]["combined_margin_fs"], 9000)

    def test_combined_search_drops_table_if_no_code_survives(self):
        inputs, manifest, hashes = sample()
        inputs["ff"]["clocks_fs"]["a"] = 1553000
        measure = aperture.bind(inputs, manifest, 20, hashes, ocv_ppm=50000)
        rows = auto.characterize(*tile(), variation=lambda *_: {"setup": dict(passed=True, slack_fs=1)},
                                 launch=measure)
        self.assertEqual(rows["ff"]["rejected_by"], "launch_aperture")
        self.assertEqual(rows["ff"]["candidates"], 0)
        self.assertEqual(auto.calibrate(rows, sensor())["entries"], [])

    def test_combined_search_rejects_incomplete_coverage_or_digest(self):
        for key, value in (("flops", 3), ("sdf_sha256", "0" * 64), ("raw_sdf_sha256", "")):
            inputs, manifest, hashes = sample()
            manifest["annotation"]["ss"][key] = value
            if key == "raw_sdf_sha256":
                inputs["ss"][key] = value
            with self.assertRaises(ValueError):
                aperture.bind(inputs, manifest, 20, hashes, ocv_ppm=50000)

    def test_rank_joint_reserve_not_just_pass_fail(self):
        # At 3100 ps, the earlier next drive leaves 1 ps of input hold.
        inputs, manifest, hashes = sample()
        inputs["ff"]["clocks_fs"]["a"] = 1522000
        rows = auto.characterize(*tile(), launch=aperture.bind(inputs, manifest, 20, hashes))
        point = rows["ff"]["point"]
        self.assertEqual(rows["ff"]["candidates"], 2)
        self.assertEqual(point["period_ps"], 3200)
        self.assertEqual(point["combined_margin_fs"], 11000)
        self.assertEqual(point["launch"]["worst"]["hold"]["hold_slack_fs"], 51000)
        default = auto.characterize(*tile())["ff"]["point"]
        self.assertEqual(default["period_ps"], 3100)
        self.assertNotIn("launch", default)

    def test_setup_and_hold_both_require_positive_slack(self):
        for kind, cost in (("SETUP", 1564000), ("HOLD", 1573000)):
            with self.subTest(kind=kind):
                inputs, manifest, hashes = sample()
                inputs["ff"]["pins_fs"]["a"][kind][1] = cost
                measure = aperture.bind(inputs, manifest, 20, hashes)
                rows = auto.characterize(*tile(), launch=measure)
                self.assertEqual(rows["ff"]["rejected_by"], "launch_aperture")
                self.assertEqual(auto.calibrate(rows, sensor())["entries"], [])
                fine = auto.characterize(*tile(), step_ps=10, launch=measure)
                self.assertEqual(fine["ff"]["point"]["period_ps"], 3210)

    def test_missing_edge_clock_or_mismatched_raw_sdf(self):
        for change in (lambda x: x["pins_fs"]["a"]["HOLD"].pop(),
                       lambda x: x["clocks_fs"].pop("a"),
                       lambda x: x.update(raw_sdf_sha256="stale"),
                       lambda x: x.update(uncertainty_ps=0)):
            inputs, manifest, hashes = sample()
            change(inputs["ss"])
            with self.assertRaises(ValueError):
                aperture.bind(inputs, manifest, 20, hashes)


if __name__ == "__main__":
    unittest.main()
