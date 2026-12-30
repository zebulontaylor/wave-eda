import unittest

from variation.pareto import diagnostics, duty, hybrid
from variation.pareto.sweep import (HERE, STRESS, INPUT, LAUNCH, TAGS, b, bands, check, grid, k_bound,
                                    phase, requirements)
from variation.pvt import mixed


def passes(point, t, k, ppm, free):
    """Direct evaluation at a single period without slab or interval solving."""
    delta = 5 + (t + 999) // 1000
    half = 500*t - 1000*(5 + (t + 1999)//2000)
    shift = (ppm * point["bank_offset_fs"] + b.PPM - 1) // b.PPM
    skew = 20000 if ppm else 0
    room = dict(setup=k*(t-delta)*1000, hold=-(k-1)*(t+delta)*1000,
                first_setup=(t-delta)*1000, rest_setup=(t-delta)*1000,
                first_hold=0, rest_hold=0, internal=(t-delta)*1000,
                directional=(t-delta)*1000, pulse=2*half,
                launch_setup=half-1000*delta, launch_hold=half,
                input_setup=half-1000*delta, input_hold=half)
    lo, hi = (-500*t, 500*t-1) if free else (0, 0)
    for key, rows in point["rows"].items():
        available = room[key] - (0 if key == "pulse" else skew)
        if key in ("launch_setup", "launch_hold", "setup", "hold", "first_setup", "first_hold"):
            available -= shift
        if key in INPUT:
            available -= (ppm * point["input_offset_fs"] + b.PPM - 1) // b.PPM
        for row in rows:
            raw = ((available + row["offset_fs"])*b.PPM
                   - ppm*(row["early_fs"] + row["late_fs"]))
            if key == "directional" and raw <= 0:
                return False
            slack = raw // b.PPM - int(key in LAUNCH + INPUT)
            if key in ("setup", "launch_hold"):
                lo = max(lo, -slack)
            elif key in ("hold", "launch_setup"):
                hi = min(hi, slack)
            elif slack < 0:
                return False
    return lo <= hi


class Sweep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = b.read(HERE / "inputs.json")
        cls.result = check()

    def test_coverage(self):
        for name, layout in self.data.items():
            self.assertEqual(set(layout["corners"]), set(TAGS))
            for tag, p in layout["corners"].items():
                counts = p["checks"]
                leaf = layout["leaf_offsets_fs"][tag]
                delta = leaf["capture0"] - leaf["launch0"]
                self.assertTrue(leaf["min"] <= delta <= leaf["max"])
                for key in (LAUNCH if layout["drive"] == "capture0" else INPUT):
                    self.assertEqual(counts[key], 128)
                self.assertEqual(counts["pulse"], 2*layout["flops"])
                for suffix in ("setup", "hold"):
                    n = sum(v for key, v in counts.items()
                            if key.endswith(suffix) and key not in LAUNCH + INPUT)
                    self.assertEqual(n, 2*(layout["flops"]-64), name)
                if layout["family"] == "wave":
                    self.assertGreater(counts["directional"], counts["internal"])
                    self.assertGreater(counts["internal"], 0)

    def test_independent_grid_and_boundaries(self):
        for r in self.result["rows"]:
            if r["grid_ps"] != 1:
                continue
            point = self.data[r["design"]]["corners"][r["corner"]]
            ppm, free = r["guard_ppm"], r["phase_mode"] == "free"
            k = r["k"] if r["family"] == "wave" else 1
            # Beyond the analytic cut, test the first excluded depth.
            if r["family"] == "wave" and k > k_bound(requirements(point, ppm)) + 1:
                self.assertIsNone(r["period_ps"])
                continue
            intervals = r.get("intervals_ps")
            if intervals is None:
                intervals = [[r["period_ps"], r["max_period_ps"]]] if r["period_ps"] else []
            for t in b.GRID:
                self.assertEqual(passes(point, t, k, ppm, free),
                                 any(a <= t and (z is None or t <= z) for a, z in intervals), (r, t))
            for a, z in intervals:
                for t, expected in [(a, True), (a-1, False)] + ([(z, True), (z+1, False)] if z else []):
                    self.assertEqual(passes(point, t, k, ppm, free), expected, (r, t))

    def test_calibrated_grid(self):
        archive = b.read(HERE.parent / "pvt/registered.json")
        for name in b.CORNERS:
            tag = name[:2]
            for design in ("tile_r3", "tile_cm3100"):
                point = self.data[design]["corners"][tag]
                legal = [t for t in b.GRID if all(r["passed"] for r in
                         mixed.checks(point, t, STRESS, bank=True).values())]
                self.assertEqual(grid(bands(requirements(point, STRESS), 2, False)[0], 100),
                                 [[min(legal), max(legal)]])
            point = self.data["compact_cut15"]["corners"][tag]
            low = grid(bands(requirements(point, STRESS), 1, False)[0], 100)[0][0]
            self.assertEqual(low, archive["corners"][name]["pipe_shifted_ps"])
        archive = b.read(HERE / "diagnostics.json")
        self.assertEqual(diagnostics.r3(), archive["tile_r3_pvt"])
        for case in archive["tile_r3_pvt"].values():
            for limits in case.values():
                for mode in ("fixed", "free"):
                    self.assertEqual(set(limits[mode]), {"2"})

    def test_narrow_window_and_repeatability(self):
        point = self.data["tile_k3d"]["corners"]["tt"]
        need = requirements(point, 0)
        self.assertEqual(bands(need, 3, False)[0], [[1591, 1593]])
        self.assertEqual(phase(need, 3, False, 1591)[1]["directional"], 168)
        self.assertEqual(phase(need, 3, False, 1593)[1]["hold"], 0)
        static = self.result["common"]
        self.assertFalse(any(r["design"] == "tile_k3d" and r["k"] == 3 and r["phase_mode"] == "fixed"
                             for r in static))
        self.assertTrue(any(r["design"] == "tile_k4" and r["k"] == 3 and r["phase_mode"] == "fixed"
                            and r["periods_ps"] == dict(tt=2300, ff=1500, ss=9000) for r in static))

    def test_launch_phase_and_drift_step(self):
        # The previous operand has less setup time when the reference
        # capture edge (and therefore the drive) is delayed.
        need = {"setup": 2400000, "hold": -1900000}
        self.assertGreater(phase(need, 2, True, 1000)[0], 0)
        need["launch_setup"] = 200000
        self.assertFalse(bands(need, 2, True)[0][0][0] <= 1000)
        # At T=2001 both half and full period drift ceilings step up.
        need = {"launch_setup": 987000}
        self.assertEqual(bands(need, 1, False)[0], [[2000, 2000], [2004, None]])

    def test_duty(self):
        data = duty.run(False)["results"]
        self.assertLess(data["pipe6"]["ff"]["50000"]["split_ps"],
                        data["pipe6"]["ff"]["50000"]["fixed_ps"])
        for corner in data["tile_r3"].values():
            self.assertEqual(corner["50000"]["fixed_ps"], corner["50000"]["split_ps"])

    def test_mixed_capture(self):
        data = b.read(HERE / "hybrid.json")
        for design in data.values():
            for point in design["corners"].values():
                self.assertEqual(point["results"], hybrid.evaluate(point))
                for ppm in (0, STRESS):
                    spans = point["results"][str(ppm)]["grid_ps"]
                    rows = point["rows"]
                    shared = {key: v for key, v in rows.items() if not key.startswith("age")}
                    by_age = {k: dict(point, rows=dict(shared, setup=rows[f"age{k}_setup"],
                                                       hold=rows[f"age{k}_hold"]))
                              for k in (1, 2, 3)}
                    for t in b.GRID:
                        legal = all(passes(p, t, k, ppm, False) for k, p in by_age.items())
                        self.assertEqual(legal, any(a <= t <= z for a, z in spans))
