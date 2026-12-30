"""Check the delay envelope and replay the saved clock choices offline."""

from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest

from replay.routed import Circuit, Gate
from timing import window
from variation import bounds

RESULTS = Path(__file__).with_name("results")
JOINT = RESULTS / "tile_joint2_bounds.json"
REGISTERED = RESULTS / "tiled_pipe_bounds.json"
LAB = RESULTS.parents[2] / "wave-lab/reports"


class VariationBounds(unittest.TestCase):
    def test_clock_error_and_skew(self):
        # T=3100, full error 9 ps, half error 7 ps. A late capture helps
        # setup and hurts hold, but cannot improve internal separation.
        self.assertEqual(bounds.available(3100, 2, phase_ps=50),
                         dict(setup=6212000, hold=-3179000, internal=3071000,
                              directional=3071000, pulse=3086000))
        for period in (3000, 4000):
            self.assertEqual(bounds.available(period, 1)["hold"], -20000)

    def test_common_insertion_and_signed_hold(self):
        corner = dict(name="one", endpoints=[dict(name="f/D:rise", early_ps=510,
                      late_ps=950, setup_ps=10, hold_ps=-10)])
        expected = window.solve(dict(uncertainty_ps=20, corners=[corner]), 2, period_ps=500)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "paths.tsv"
            for common in (0, 1000):
                latency = 110 + common
                path.write_text(f"pin\tcapture_latency_ps\nf/D\t{latency}\n")
                rows = bounds.endpoint_rows(path, corner, 100 + common,
                                             {"f/CLK": Decimal(latency)}, 20)
                budget = bounds.available(500, 2, 0, 0, 0)
                nominal = bounds.margins(rows, budget)
                for kind in ("setup", "hold"):
                    self.assertEqual(nominal[kind]["slack_fs"],
                                     1000 * expected["checks"][kind]["slack_ps"])
                # The 10 ps difference between insertion delays belongs to
                # the data coefficient. The shared 1000 ps is absent.
                perturbed = bounds.margins(rows, budget, 10000, 20000)
                self.assertEqual(perturbed["setup"]["slack_fs"], 800)
                self.assertEqual(perturbed["hold"]["slack_fs"], -5200)

    @unittest.skipUnless((bounds.PHYSICAL / "gate/inertial/quiet.py").exists(), "needs wave-physical")
    def test_pending_output_and_opposite_input(self):
        sys.path.insert(0, str(bounds.PHYSICAL))
        self.addCleanup(sys.path.remove, str(bounds.PHYSICAL))
        internal = [dict(name=pin, early_ps=10, late_ps=80, guard_ps=20)
                    for pin in ("src/X", "g/Y")]
        for lut, early, late in ((2, 20200, 75100), (1, 10100, 85200)):
            for shift in (0, 900):
                circuit = Circuit({"ff/Q": None}, [
                    Gate("src/A", ("ff/Q",), 2, ((0, 0),) * 2),
                    Gate("src/X", ("src/A",), 2, ((100, 200),) * 2),
                    Gate("g/A", ("src/X",), 2, ((100, 200),) * 2),
                    Gate("g/Y", ("g/A",), lut, ((5000, 9000),) * 2),
                    Gate("q/D", ("g/Y",), 2, ((0, 0),) * 2),
                ], {"q/D": 0})
                edges = {"src/X": tuple((x + shift) * 1000 for x in (10, 20, 70, 80))}
                rise, fall = bounds.branch_rows(circuit, internal, edges, shift, 20)
                self.assertEqual(rise, bounds.constraint("src/X->g/A:rise",
                                                        early - late - 20000, early, late))
                self.assertEqual(fall["late_fs"] + late, 164300)

    def test_strict_directional_threshold(self):
        budget = dict(internal=100, directional=100)
        row = bounds.constraint("p", 0, 1000, 1000)
        for kind, limit in (("internal", 50000), ("directional", 49999)):
            rows = {kind: [row]}
            self.assertEqual(bounds.tolerance(rows, budget)["ppm"], limit)
            self.assertTrue(bounds.margins(rows, budget, limit, limit)[kind]["passed"])
            self.assertFalse(bounds.margins(rows, budget, limit + 1, limit + 1)[kind]["passed"])

    def test_dominance_retains_switches(self):
        rows = [bounds.constraint("a", 14, 6, 5), bounds.constraint("b", 15, 6, 6),
                bounds.constraint("c", 15, 9, 1), bounds.constraint("d", 16, 4, 8)]
        kept = bounds.envelope(rows)
        self.assertEqual([r["node"] for r in kept], ["a", "c", "d"])
        for e in (0, 400000, 999999):
            for l in (0, 100000, 999999):
                def minimum(group):
                    return bounds.margins({"internal": group}, {"internal": 0}, e, l)
                self.assertEqual(minimum(rows), minimum(kept))


class OfflineEvidence(unittest.TestCase):
    def test_five_percent_profile(self):
        """Reconstruct all passing codes in twentieths of a fs without the optimizer."""
        path = RESULTS / "tile_cm3100_bounds.json"
        report = bounds.read(path)
        slots = {"tt": [3100, 3200, 3300, 3400], "ff": [2000, 2100], "ss": [12500]}
        archive = LAB / "calibration/tile_cm3100/ocv/table.json"
        if LAB.is_dir():
            table = bounds.read(archive)
            self.assertEqual(table["sha256"]["bounds.json"], bounds.digest(path))
            self.assertEqual((table["ocv_ppm"], table["skew_ps"]), (50000, 20))
            self.assertEqual({e["tag"]: e["period_ps"] for e in table["entries"]},
                             {tag: codes[0] for tag, codes in slots.items()})
        for tag, expected in slots.items():
            rows = report["corners"][tag]["rows"]
            passing = []
            for t in range(100, 25601, 100):
                drift = (t + 999) // 1000
                short = t - 5 - drift
                half = t // 2
                budget = dict(setup=2 * short - 20, hold=-t - 5 - drift - 20,
                              internal=short - 20, directional=short - 20,
                              pulse=2 * (half - 5 - (half + 999) // 1000))
                slack = {kind: min(20 * (1000 * budget[kind] + r["offset_fs"])
                                   - r["early_fs"] - r["late_fs"] for r in group)
                         for kind, group in rows.items()}
                if min(slack.values()) >= 0 and slack["directional"] > 0:
                    passing.append(t)
                    if LAB.is_dir() and t == expected[0]:
                        scenario = table["scenarios"][tag]
                        self.assertEqual(scenario["candidates"], len(expected))
                        checks = scenario["point"]["ocv_checks"]
                        self.assertEqual({k: v["slack_fs"] for k, v in checks.items()},
                                         {k: v // 20 for k, v in slack.items()})
                if tag == "ss" and t in (12400, 12500, 12600):
                    self.assertEqual(slack["directional"] // 20, 1000 * (t - 12500) + 12319)
                    self.assertEqual(slack["hold"] // 20, 1000 * (12500 - t) + 49150)
            self.assertEqual(passing, expected)
            self.assertEqual(report["corners"][tag]["fastest_ps_by_ppm"]["50000"], passing[0])

    @unittest.skipUnless((LAB / "calibration").is_dir(), "needs saved lab inputs")
    def test_five_percent_probe(self):
        table = bounds.read(LAB / "calibration/tile_cm3100/ocv/table.json")
        sensor = bounds.read(bounds.PHYSICAL / "sensor/results.json")
        for entry in table["entries"]:
            probe = sensor["corners"][entry["tag"]]
            slacks = []
            for pin in probe["endpoints"]:
                k = probe["capture_cycles"][int(pin["name"].startswith("sample1/"))]
                slacks.extend([1000 * (9985 * k - 40 - pin["setup_ps"]) - 1050 * pin["late_ps"],
                               950 * pin["early_ps"] - 1000 * (10015 * (k - 1) + 40 + pin["hold_ps"])])
            self.assertGreater(min(slacks), 0)
            self.assertEqual(entry["sensor_margin_fs"], min(slacks))

    @unittest.skipUnless((LAB / "calibration").is_dir(), "needs saved lab calibration inputs")
    def test_nominal_against_routed_inputs(self):
        for path in RESULTS.glob("*_bounds.json"):
            report = bounds.read(path)
            k = report["cycles"]
            if path != REGISTERED:
                folder = LAB / "calibration" / path.name.removesuffix("_bounds.json")
                timing = folder / "timing.json"
                summary = bounds.read(folder / "summary.json")
                if k == 2:
                    directional = bounds.read(folder / "directional.json")
                    presets = {p["tag"]: p["period_ps"] for p in bounds.read(folder / "table.json")["entries"]}
            else:
                timing = LAB / "arithmetic/tiled_pipe.json"
                summary = bounds.read(timing.parent / "results.json")["layouts"]["tiled_pipe"]
            self.assertEqual(report["sha256"]["timing.json"], bounds.digest(timing))
            data = bounds.read(timing)
            for corner in data["corners"]:
                tag = corner["name"][:2]
                calibrated = report["corners"][tag]["calibrated"]
                period = calibrated["period_ps"]
                nominal = calibrated["nominal"]
                checks = window.solve(dict(data, corners=[corner]), k, period_ps=period)["checks"]
                for kind, check in checks.items():
                    self.assertEqual(nominal[kind]["slack_fs"], 1000 * check["slack_ps"])
                pulse = summary["corners"][corner["name"]]["pulse"]
                self.assertEqual(nominal["pulse"]["slack_fs"], 1000 * (period - pulse["min_period_ps"]))
                if k == 2:
                    self.assertEqual(period, presets[tag])
                    self.assertEqual(report["sha256"][tag + ".sdf"], directional[tag]["sdf_sha256"])
                    self.assertEqual(nominal["directional"]["slack_fs"],
                                     1000 * (period - data["uncertainty_ps"]) - directional[tag]["threshold_fs"])

    def test_saved_profiles_and_limiters(self):
        reports = sorted(RESULTS.glob("*_bounds.json"))
        self.assertTrue({JOINT, REGISTERED}.issubset(reports))
        for path in reports:
            data = bounds.read(path)
            self.assertEqual(set(data["corners"]), {"tt", "ff", "ss"})
            for tag, c in data["corners"].items():
                with self.subTest(layout=data["layout"], corner=tag):
                    r, k, clock = c["rows"], data["cycles"], data["clock"]
                    self.assertEqual(set(r), set(c["checks"]))
                    endpoints, flops = (40, 104) if k == 2 else (
                        (128, 192) if path == REGISTERED else (100, 164))
                    self.assertEqual(c["checks"]["setup"], 2 * endpoints)
                    self.assertEqual(c["checks"]["hold"], 2 * endpoints)
                    self.assertEqual(c["checks"]["pulse"], 2 * flops)
                    if k == 2:
                        self.assertGreater(c["checks"]["directional"], c["checks"]["internal"])
                        self.assertEqual(len(data["sha256"][tag + ".sdf"]), 64)
                    p = c["calibrated"]["period_ps"]
                    for key, value in bounds.sweep(r, k, p, clock).items():
                        self.assertEqual(c[key], value)
                    for policy in ("calibrated", "fastest", "best"):
                        choice = c[policy]
                        if not choice:
                            continue
                        budget = bounds.available(choice["period_ps"], k, **clock)
                        if choice["symmetric"] is None:
                            self.assertEqual(policy, "calibrated")
                            self.assertFalse(all(v["passed"] for v in bounds.margins(r, budget).values()))
                            continue
                        f = choice["symmetric"]["ppm"]
                        self.assertTrue(all(v["passed"] for v in bounds.margins(r, budget, f, f).values()))
                        self.assertFalse(all(v["passed"] for v in
                                             bounds.margins(r, budget, f + 1, f + 1).values()))

    def test_zero_perturbation_and_missed_grid(self):
        ss = bounds.read(JOINT)["corners"]["ss"]
        checks = ss["calibrated"]["nominal"]
        self.assertEqual({k: v["slack_fs"] for k, v in checks.items()},
                         dict(setup=1081000, hold=450000, internal=1933000,
                              directional=1112204, pulse=12946000))
        self.assertEqual(ss["best"]["symmetric"]["ppm"], 19878)
        self.assertIsNone(ss["fastest_ps_by_ppm"]["20000"])
        self.assertEqual(ss["calibrated"]["stress"]["20000"]["max_skew_ps"], 13)
        for t, skew, ok in ((18200, 13, True), (18200, 14, False), (18220, 20, True),
                            (18250, 20, False), (18300, 20, False)):
            m = bounds.margins(ss["rows"], bounds.available(t, 2, skew_ps=skew), 20000, 20000)
            self.assertEqual(all(v["passed"] for v in m.values()), ok)
            if t == 18300:
                self.assertEqual(m["hold"]["slack_fs"], -72200)

    def test_registered_grid(self):
        baseline = bounds.read(REGISTERED)
        for tag, expected in zip(("tt", "ff", "ss"), (4200, 2600, 19200)):
            self.assertEqual(baseline["corners"][tag]["fastest_ps_by_ppm"]["50000"], expected)
