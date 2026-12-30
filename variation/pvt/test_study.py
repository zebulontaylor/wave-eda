"""Exercise strict edge timing and the clock choices made from the archived inputs."""

import unittest

from variation.pvt import study
from variation import bounds as b


class Timing(unittest.TestCase):
    def test_half_cycle_drive(self):
        # T = 3100 ps has 9 ps full-cycle and 7 ps half-cycle error.
        clocks = study.budget(3100)
        self.assertEqual(clocks["launch_setup"], 1514000)
        self.assertEqual(clocks["launch_hold"], 1523000)
        self.assertEqual(clocks["pulse"], 3086000)

    def test_equality_and_rounding(self):
        def limit(kind):
            rows = {kind: [b.constraint("D", 2, late=20)]}
            return study.tolerance(rows, {kind: 0})[0]

        self.assertEqual(limit("setup"), 100000)
        self.assertEqual(limit("directional"), 99999)
        # A 1.00002 fs wire penalty consumes 2 fs after rounding up.
        self.assertEqual(limit("launch_setup"), 50000)

    def test_common_code(self):
        entry = dict(corners=["A", "B"], counts=[1, 1, 2, 2], period_ps=3000)
        grids = {"A": {2900: (59000, "setup", "a"), 3000: (47000, "hold", "b")},
                 "B": {3000: (48000, "setup", "c"), 3100: (61000, "setup", "c")}}
        row = study.group(entry, grids)
        self.assertEqual(row["best_ppm"], 47000)
        self.assertEqual(row["grid_ps"], [])
        del grids["B"][3000]
        self.assertIsNone(study.group(entry, grids)["best_ppm"])


@unittest.skipUnless(study.MONITOR.is_file(), "needs the sibling physical reports")
class Measured(unittest.TestCase):
    def test_registered_stages_and_fastest_table(self):
        from calibration.pvt import mixed as selector
        from variation.pvt import registered as reg

        saved = b.read(study.HERE / "registered.json")
        rows = saved["corners"]
        self.assertEqual([reg.first(rows[n], True) for n in b.CORNERS], [3200, 2000, 13500])
        self.assertEqual(saved["fixed_ps"], 13500)
        for case in rows.values():
            period = case["pipe_shifted_ps"]
            self.assertEqual(reg.margins(case, period, True), case["shifted_slack_fs"])
            self.assertLess(reg.margins(case, period - 100, True)["mid_setup"], 0)
            self.assertGreater(reg.margins(case, period - 100, True)["out_setup"], 0)
        report = selector.build(study.DATAPATH / "tile_r3.json", study.MONITOR.with_name("mixed4r.json"),
                                profile="fastest")
        self.assertEqual(report, b.read(reg.TABLE.with_name("tile_r3_fastest.json")))
        ppm, slacks = reg.verify_fastest(saved["groups"])
        self.assertEqual((ppm, slacks["setup"], slacks["launch_hold"]), (50437, 4827, 191227))
        self.assertEqual(sum(g["r3_shifted_ps"] < g["pipe_shifted_ps"] for g in saved["groups"]), 9)
        with self.assertRaisesRegex(ValueError, "requires mixed4r"):
            selector.build(study.DATAPATH / "tile_cm3100.json", study.MONITOR.with_name("mixed4r.json"),
                           profile="fastest")

    def test_mixed_monitors(self):
        from variation.pvt import mixed

        report = {v: mixed.compare(v) for v in mixed.VARIANTS}
        self.assertEqual(report, b.read(study.HERE / "mixed.json"))
        long, split = (report[v]["layouts"] for v in mixed.VARIANTS)
        self.assertEqual(long["tile_cm3100"]["selected_joint_ppm"], 50356)
        self.assertEqual(long["tile_r3"]["conflicts_5pct"][0]["counts"], [3, 3, 3, 3])
        self.assertEqual(split["tile_r3"]["selected_joint_ppm"], 54115)
        self.assertEqual(split["tile_r3"]["joint_best_ppm"], 56516)

    def test_direct_search_and_bank_shift(self):
        from variation.pvt.mixed import evaluate

        result = evaluate(study.MONITOR, "tile_r3")
        self.assertEqual(result["data_only_ppm"], 34242)
        self.assertEqual(result["joint_best_ppm"], 25841)
        ss = next(c for c in result["choices"] if c["corners"] == ["ss_n40C_1v40"])
        self.assertEqual(ss["standard_grid_ps"], list(range(12400, 13001, 100)))
        self.assertEqual(ss["grid_ps"], [12500, 12600, 12700])
        self.assertEqual((ss["unshifted_period_ps"], ss["period_ps"], ss["joint_best_ps"]),
                         (12800, 12700, 12600))

    def test_saved_sweeps_and_first_failure(self):
        saved = b.read(study.HERE / "results.json")
        for design in study.DESIGNS:
            result = study.evaluate(design)
            self.assertEqual(result, saved[design])
            data = b.read(study.HERE / f"{design}.json")
            for name, item in result["corners"].items():
                best = item["best"]
                rows = data["corners"][name]["rows"]
                clocks = study.budget(best["period_ps"])

                def passes(f):
                    checks = b.margins(rows, clocks, f, f)
                    return all(v["passed"] and (k not in study.LAUNCH or v["slack_fs"] > 0)
                               for k, v in checks.items())

                self.assertTrue(passes(best["ppm"]), name)
                self.assertFalse(passes(best["ppm"] + 1), name)

    def test_two_monitor_choices(self):
        result = study.evaluate(study.TILE)
        self.assertEqual(len(result["ideal_cover_ps"]), 10)
        self.assertEqual(min(e["best_ppm"] for e in result["groups"]), 39116)
        self.assertEqual(min(e["best_ppm"] for e in result["tap4"]["groups"]), 13432)
        self.assertEqual(result["paired_gap_ps"], [-41, -41, -7, -47])
        self.assertEqual(result["corners"]["ss_n40C_1v40"]["best_slack_fs"]["directional"], 12319)
        for e in result["groups"]:
            if not e["grid_ps"]:
                self.assertGreater(e["extra_rise"]["guard_ps"], 0)
                self.assertCountEqual(e["corners"], [n for part in e["extra_rise"]["entries"]
                                                     for n in part["corners"]])
                self.assertTrue(all(part["grid_ps"] for part in e["extra_rise"]["entries"]))
