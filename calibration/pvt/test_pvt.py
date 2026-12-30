import json
from pathlib import Path
import tempfile
import unittest

from calibration.pvt import solve, table
from calibration.pvt.probes import minimum_periods, minimum_probes, witness
from monitor.check import evaluate

HERE = Path(__file__).resolve().parent
PHYSICAL = HERE.parents[2] / "wave-physical/pvt"
TILE = PHYSICAL / "datapath/tile_cm3100.json"
TAPS = PHYSICAL / "taps/results.json"
MONITOR = PHYSICAL / "monitor/bounds.json"


class TestSelection(unittest.TestCase):
    def test_discrete_holes_and_ties(self):
        grids = {"a": {10: 20, 20: 9, 30: 8}, "b": {10: 1, 20: 8, 30: 9}}
        self.assertEqual(solve.choose(grids, grids)["period_ps"], 20)
        # Pairwise overlap does not imply a common code on a grid with holes.
        grids = {"a": [1, 2], "b": [2, 3], "c": [1, 3]}
        self.assertEqual(witness(grids, grids), ["a", "b", "c"])
        self.assertEqual(len(minimum_periods(grids)), 2)
        self.assertIsNone(minimum_probes(grids, {}))
        probes = {p: (p, dict(a=0, b=1, c=1)) for p in (2, 3)}
        self.assertEqual(minimum_probes(grids, probes), [3])
        self.assertIsNone(minimum_periods(dict(grids, empty=[])))

    def test_combining_probes_and_blocked_periods(self):
        grids = {n: [n] for n in range(4)}
        probes = {bit: (1, {n: n >> bit & 1 for n in grids}) for bit in range(2)}
        self.assertEqual(minimum_probes(grids, probes), [0, 1])
        self.assertIsNone(minimum_probes(grids | {"bad": []}, probes))
        with self.assertRaises(ValueError):
            minimum_probes(grids, {0: (1, {0: 0})})

    def test_ambiguous_disagreed_and_unsettled(self):
        new, old, unknown = (100, 200), (12000, 12100), (9970, 10020)
        def check(far_up, far_down):
            return solve.controller([new, far_up, new, far_down], 300, table.REF_CLOCK)
        self.assertEqual(check(unknown, unknown)["possible_codes"], [1, 2])
        self.assertEqual(check(unknown, old)["decision"], "unresolved")
        self.assertEqual(check(old, new)["decision"], "fault")
        self.assertEqual(check((51000, 52000), old)["possible_codes"], [])
        self.assertEqual(check(old, old)["clk_code"], 2)
        self.assertIsNone(solve.count([new, old] * 2, 9981, table.REF_CLOCK))
        self.assertIsNone(solve.count([new, old, new, new], 300, table.REF_CLOCK))

    def test_no_partial_table_on_collision_or_negative_control(self):
        grids = {"a": {100: 1}, "b": {200: 2}, "reject": {200: 1}}
        keys = {"a": (1, 1, 2, 3), "b": (1, 1, 2, 4), "reject": (2, 2, 2, 4)}
        lookup = table.lookup(grids, ["a", "b"], keys)
        self.assertTrue(lookup["feasible"])
        self.assertEqual(len(lookup["sufficient_taps"]), 2)
        for name in ("b", "reject"):
            aliased = table.lookup(grids, ["a", "b"], dict(keys, a=keys[name]))
            self.assertFalse(aliased["feasible"])
            self.assertFalse(aliased["entries"])

    def test_mismatch_bound_is_inclusive(self):
        pins = [dict(name=f"sample{i}/D:{edge}", early_ps=9700, late_ps=9701,
                     setup_ps=30, hold_ps=12) for i in range(4) for edge in ("rise", "fall")]
        row = dict(capture_cycles=[1] * 4, endpoints=pins,
                   tap_bounds_ps={p["name"]: [9688, 9731] for p in pins})
        checked = evaluate(pins, 400)
        self.assertEqual(checked["guarded_margin_ps"], 9985 - 9731 - 20)
        ppm = checked["max_shift_ppm"]
        for stress, expected in ((ppm, True), (ppm + 1, False)):
            observed = solve.count(solve.bounds(row, 20, stress, 4), 400, table.REF_CLOCK)
            self.assertEqual(bool(observed), expected)

    def test_clean_wrong_request_respects_the_previous_hold(self):
        pins = [dict(name=f"sample{i}/D:{edge}", early_ps=9700, late_ps=9701,
                     setup_ps=30, hold_ps=12) for i in range(4) for edge in ("rise", "fall")]
        entries = [dict(clk_code=2, counts=[2] * 4, period_ps=500)]
        samples = {"a": dict(endpoints=pins)}
        self.assertIsNone(table.wrong_request({"a": {500}}, samples, entries))
        bad = table.wrong_request({"a": {900}}, samples, entries)
        first = bad["shift_ppm"] + solve.PPM
        self.assertGreaterEqual(9700 * first, (10015 + 12 + 20) * solve.PPM)
        self.assertLess(9700 * (first - 1), (10015 + 12 + 20) * solve.PPM)


class TestArchive(unittest.TestCase):
    def test_three_anchors_still_reproduce_original_requests(self):
        _, grids, _, sensor, _ = solve.inputs(TILE, TAPS, 2, 0)
        anchors = ("ff_n40C_1v95", "tt_025C_1v80", "ss_n40C_1v40")
        result = solve.study({n: grids[n] for n in anchors}, sensor)
        self.assertTrue(result["feasible"])
        self.assertEqual([(e["clk_code"], e["period_ps"]) for e in result["entries"]],
                         [(1, 2100), (2, 3200), (3, 12400)])

    def test_old_controller_and_counter_sweep(self):
        result = solve.solve(TILE, TAPS)
        self.assertEqual(result, json.loads((HERE / "results.json").read_text()))
        self.assertFalse(result["feasible"])
        self.assertEqual(result["unclassified"], ["ff_n40C_1v76"])
        self.assertTrue(all(not r["grid_ps"] for r in result["observations"].values()))
        self.assertEqual(len(result["ideal_cover_ps"]), 8)
        self.assertEqual(len(result["alternatives"]["reference_ps"]), 2)
        self.assertEqual([r["feasible"] for r in result["constrained_reference"]],
                         [True, True, True, False, False])
        self.assertEqual(len(result["all_cases"]["unclassified"]), 3)

    def test_same_decoder_for_all_three_layouts(self):
        signatures = []
        for design, output in (("tile_cm3100", "table"), ("binary_dot", "binary_dot"),
                               ("tile_r3", "tile_r3")):
            report = table.build(PHYSICAL / f"datapath/{design}.json", MONITOR)
            self.assertEqual(report, json.loads((HERE / f"{output}.json").read_bytes()))
            self.assertEqual(report["sufficient_taps"], [0, 2, 3] if design == "tile_r3" else [0, 1, 2, 3])
            self.assertEqual(len(report["entries"]), 9)
            self.assertEqual(len(report["rejected"]), 2)
            self.assertEqual(sum(len(e["corners"]) for e in report["entries"]), 14)
            signatures.append([(e["counts"], e["clk_code"]) for e in report["entries"]])
        self.assertEqual(signatures[0], signatures[1])
        self.assertEqual(signatures[0], signatures[2])

    def test_longer_chain_only_covers_tile(self):
        alternate = MONITOR.with_name("tap4.json")
        tile = table.build(TILE, alternate)
        binary = table.build(TILE.with_name("binary_dot.json"), alternate)
        self.assertEqual(tile, json.loads((HERE / "tap4.json").read_bytes()))
        self.assertEqual(binary, json.loads((HERE / "tap4_binary.json").read_bytes()))
        self.assertTrue(table.build(TILE, alternate, 10000)["feasible"])
        self.assertFalse(binary["entries"])
        self.assertEqual(binary["conflicts"][0]["counts"], [3, 3, 4, 5])

    def test_mismatch_and_wrong_request_boundaries(self):
        report = table.build(TILE, MONITOR)
        limit = report["supported_limit_ppm"]
        self.assertTrue(table.build(TILE, MONITOR, limit)["feasible"])
        self.assertFalse(table.build(TILE, MONITOR, limit + 1)["entries"])
        bad = report["wrong_request"]
        tile = json.loads(TILE.read_bytes())["corners"][bad["corner"]]
        self.assertNotIn(bad["period_ps"], tile["grid_ps"])
        sample = json.loads(MONITOR.read_bytes())["corners"][bad["corner"]]
        # Check the computed witness independently by changing every sensor
        # transit and resampling at both clock extremes.
        def capture(shift):
            factor = solve.PPM + shift
            pins = sample["endpoints"]
            taps = [(p["early_ps"] * factor // solve.PPM - p["hold_ps"] - 20,
                     solve.ceil_div(p["late_ps"] * factor, solve.PPM) + p["setup_ps"] + 20)
                    for p in pins[::2] + pins[1::2]]
            return solve.count(taps, sample["pulse"]["min_period_ps"], table.REF_CLOCK)
        self.assertEqual(capture(bad["shift_ppm"])[0], tuple(bad["counts"]))
        self.assertIsNone(capture(bad["shift_ppm"] + 1))

    def test_different_libraries_stale_period_and_missing_corner(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "datapath.json"
            for field in ("lib_sha256", "margins_fs", None):
                data = json.loads(TILE.read_bytes())
                first = next(iter(data["corners"]))
                if field is None:
                    del data["corners"][first]
                else:
                    data["corners"][first][field] = [] if field == "margins_fs" else "0" * 64
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    solve.solve(path, TAPS)
