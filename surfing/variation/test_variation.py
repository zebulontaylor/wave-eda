"""Exercise the stress fields, shared timing segments and exact register cut."""

import json
from pathlib import Path
import unittest

from replay import routed
from surfing.model import arithmetic
from surfing.variation import controls, fields, network, study


HERE = Path(__file__).resolve().parent


def wire(src, sink, delay):
    return routed.Gate(sink, (src,), 2, ((delay, delay),) * 2)


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(launches=["a"], middles=["b"], captures=["c"])
        gates = [
            wire("data", "a/D", 0), wire("a/Q", "b/D", 4), wire("b/Q", "c/D", 5),
            wire("clk", "clkbuf_0/A", 3), wire("clkbuf_0/A", "clkbuf_0/X", 10),
            *(wire("clkbuf_0/X", name + "/CLK", k) for k, name in enumerate("abc")),
        ]
        self.gates = {g.name: g for g in gates}
        self.flops = {name: (20, 30) for name in "abc"}

    def test_shared_clock_and_clock_to_q(self):
        ratios = {"clkbuf_0": (3, 2), "a": (1, 1), "b": (3, 4), "c": (1, 1)}
        g, f = controls.scale(self.gates, self.flops, ratios)
        left, right = controls.stages(g, f, ["data"], self.manifest)
        self.assertEqual(left.sources["a/Q"].clock_fs, 18)
        self.assertEqual(left.receivers["b/D"], 19)
        self.assertEqual(right.sources["b/Q"].clock_fs, 19)
        self.assertEqual(right.receivers["c/D"], 20)
        self.assertEqual(right.sources["b/Q"].rise_fs, 15)
        self.assertEqual(right.sources["b/Q"].fall_fs, 23)
        self.assertEqual(g["b/D"], self.gates["b/D"])

    def test_midpoint_bypass(self):
        self.gates["c/D"] = wire("a/Q", "c/D", 5)
        with self.assertRaisesRegex(ValueError, "unexpected source"):
            controls.stages(self.gates, self.flops, ["data"], self.manifest)

    def test_sample_at_edge_is_too_late(self):
        queue = [(10, 1), (25, 0), (26, 1), (38, 0)]
        self.assertEqual(list(controls.sample(queue, 10, 10, 4)), [(20, 1), (40, 0)])


class VariationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tile = arithmetic().build("tile")

    def test_signs_and_seed(self):
        sites = dict(data=fields.Site(.25, .25), timing=fields.Site(.75, .75, True))
        self.assertEqual(fields.factors(sites, "split", -5), dict(data=1.05, timing=.95))
        self.assertEqual(fields.factors(sites, "differential", 5), dict(data=1.05, timing=.95))
        self.assertEqual(fields.factors(sites, "x", 10), dict(data=.95, timing=1.05))
        a = fields.factors(sites, "independent", 5, 1)
        self.assertEqual(a, fields.factors(dict(reversed(list(sites.items()))), "independent", 5, 1))
        self.assertNotEqual(a, fields.factors(sites, "independent", 5, 2))

    def test_holdout(self):
        from surfing.variation import sizing
        sample = fields.holdout()
        self.assertEqual(len(set(sample)), fields.SHORT)
        self.assertFalse(set(sample).intersection(fields.words(10_240)))
        self.assertFalse(set(sample).intersection(sizing.pairs()))
        fixed = fields.holdout(fields.FIXED_SEED)
        self.assertEqual(len(set(fixed)), fields.SHORT)
        self.assertFalse(set(fixed).intersection(fields.words(10_240) + sizing.pairs() + sample))

    def test_vectorized_tx(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("NumPy is only needed for CUDA batches")
        from surfing.variation import cadence
        model = cadence.model("ff")
        args = fields.words(8), "independent", 5, 7
        scalar, _ = model.prepare(*args)
        array, _ = model.prepare(*args, numpy=True)
        for left, right in zip(scalar["inputs"], array["inputs"], strict=True):
            self.assertTrue(numpy.array_equal(left["rise_ps"], right["rise_ps"]))
            self.assertEqual(left["width_ps"], right["width_ps"])

    def test_spine_affects_only_downstream_gates(self):
        paths, sites = network.topology(self.tile)
        gains = fields.factors(sites, "common", 0)
        gains["hop_2_3"] = 1.25
        branch = dict(tx=(6, 4), fast=(5, 5))
        offsets, widths = network.offsets(paths, gains, list(range(10, 171, 10)), branch)
        for i, path in paths.items():
            self.assertEqual(offsets[i], 2.5 if path.spine == 2 and path.level >= 3 else 0.)
            self.assertEqual(widths[i] > 1, path.spine == 2 and path.level in (1, 2))

    def test_leaf_sharing(self):
        paths, sites = network.topology(self.tile)
        gains = fields.factors(sites, "common", 0)
        gains["branch_0_2_0"] = gains["leaf_0_2_0"] = 1.25
        skew, _ = network.offsets(paths, gains, list(range(17)), dict(tx=(8, 4), fast=(8, 4)))
        self.assertEqual(skew.count(3), 8)
        self.assertEqual(skew.count(2), 24)

    def test_grouping_removes_cross_spine_gate_edges(self):
        def crossing(group):
            pins, _ = network.topology(self.tile, group)
            return sum(pins[pin].spine != pins[n["id"]].spine for n in self.tile["nodes"]
                       for pin in n["args"] if n["level"] > 1)
        self.assertGreater(crossing(False), 0)
        self.assertEqual(crossing(True), 0)

    def test_multi_output_tx(self):
        from surfing.native.fanout import optimized
        graph = optimized("tile")
        paths, sites = network.topology(graph, True)
        self.assertEqual(len(paths), len(graph["nodes"]) + 4*64)
        self.assertEqual(sum(k.startswith("data_") for k in sites), len(graph["nodes"]) + 64)
        for i in range(64):
            self.assertEqual({paths[4*i + j] for j in range(4)},
                             {network.TimingPath(i//16, 0, 0, i%16//4)})

    def test_capture_cannot_repair_overlap(self):
        margins = dict(overlap=1., setup=-20., hold=150.)
        self.assertEqual(network.capture_interval(margins, 0, 40), [60., 110.])
        self.assertIsNone(network.capture_interval(dict(margins, phase=0.), 0))
        self.assertIsNone(network.capture_interval(dict(margins, output_gap=0.), 0))
        margins["overlap"] = -1.
        self.assertIsNone(network.capture_interval(margins, 0))
        self.assertIsNone(study.interval([[20, 60], None], 1000))
        self.assertEqual(study.interval([[-10, 80], [15, 100]], 1000),
                         dict(phase_ps=[15, 80], codes_ps=[]))
        self.assertEqual(study.interval([[-220, 150]], 550)["codes_ps"], [-200, -100, 0, 100])


class SavedTest(unittest.TestCase):
    def check_inputs(self, report):
        self.assertEqual(report["seed"], fields.SEED)
        self.assertEqual(report["long"], fields.stimulus(fields.LONG))
        self.assertEqual(report["short"], fields.stimulus(fields.SHORT))
        self.assertEqual(report["sigma_pct"], study.SIGMA_PCT)

    def check_sweep(self, report):
        self.assertEqual(set(report), {*fields.FIELDS, "independent"})
        self.assertEqual(len(report["independent"]), fields.DIES)
        for key in fields.FIELDS:
            points = report[key]
            self.assertEqual(set(map(int, points)), {s*p for p in fields.STEPS for s in (-1, 1)})
            self.assertTrue(all(n is None or 0 <= n < fields.SHORT for n in points.values()))

    def test_control_provenance(self):
        report = json.loads((HERE / "controls.json").read_bytes())
        self.check_inputs(report)
        for name, presets in controls.PRESETS.items():
            path = controls.EDA / f"variation/results/{name}_bounds.json"
            reference = json.loads(path.read_bytes())
            for tag, period in presets.items():
                row = report["layouts"][name][tag]
                self.assertEqual(row["preset_ps"], period)
                self.assertEqual(period, reference["corners"][tag]["calibrated"]["period_ps"])
                self.check_sweep(row["short"])
                if name in controls.GUARDED:
                    self.assertEqual(row["guarded_ps"], reference["corners"][tag]["fastest_ps_by_ppm"]["50000"])
                for key in ("timing.json", "routed.v", f"{tag}.sdf"):
                    if key in reference["sha256"]:
                        self.assertEqual(row["sha256"][key], reference["sha256"][key])
                for kind in ("long", "guarded") if name in controls.GUARDED else ("long",):
                    self.assertEqual(set(row[kind]), {label for label, _, _ in study.tests(5)})
                    for run in row[kind].values():
                        self.assertEqual(run["launches"], fields.LONG)
                        self.assertEqual(run["passed"], not (run["aperture_errors"] or run["sample_errors"]))
                        self.assertEqual(run["passed"], run["first_bad_launch"] is None)
                    self.assertTrue(row[kind]["nominal"]["passed"])
        verified = json.loads((HERE / "verify.json").read_bytes())
        for name, checks in verified.items():
            for tag, record in checks.items():
                cae = record.pop("cae")
                self.assertEqual(cae["captures"], 40*fields.LONG)
                self.assertGreater(cae["changes"], 0)
                self.assertEqual(cae["trace_errors"], 0)
                key = "split-5" if name == "tile_cm3100" else "nominal"
                self.assertEqual(record, report["layouts"][name][tag]["long"][key])

    def test_pulse_inputs_and_results(self):
        report = json.loads((HERE / "results.json").read_bytes())
        io = json.loads(study.BOUNDARY.read_bytes())["envelope"]
        chain = study.profiles()
        self.check_inputs(report)
        self.assertEqual(set(report["corners"]), set(study.CORNERS))
        for corner, row in report["corners"].items():
            cells = json.loads((study.PHYSICAL / f"cells/{corner}.json").read_bytes())
            sources = dict(graph=arithmetic().build("tile"), cells=cells, io=io[corner],
                           short=chain["short"][corner], faster=chain["faster"][corner])
            self.assertEqual(row["sha256"], {k: study.digest(v) for k, v in sources.items()})
            self.assertEqual(set(row["variants"]), set(study.VARIANTS))
            for name, run in row["variants"].items():
                key, grouped = study.VARIANTS[name]
                self.assertEqual(run["chain"], key)
                self.assertEqual(run["by_output"], grouped)
                self.assertEqual(run["period_ps"], sources[key]["period_ps"])
                self.check_sweep(run["short"])
                self.assertEqual(set(run["long"]), {label for label, _, _ in study.tests(5)})
                for label, mode, p in study.tests(5):
                    detail = run["long"][label]
                    self.assertEqual(detail["passed"], not detail["errors"])
                    self.assertEqual(detail["passed"], detail["good"] == fields.LONG)
                    self.assertGreater(detail["fast_gap_ps"], 0)
                    failure = detail["first_error"]
                    self.assertEqual(failure is None, detail["passed"])
                    if p:
                        launch = failure["launch"] if failure and failure["launch"] < fields.SHORT else None
                        self.assertEqual(run["short"][mode][str(p)], launch)
                    self.assertEqual(detail["capture_phase_ps"],
                                     network.capture_interval(detail["margins_ps"], 0))
            for kind, profile in (("correction", "grouped_faster"), ("correction_standard", "grouped")):
                details = row[kind]
                for method in ("off", "frozen"):
                    self.check_sweep(details[method]["short"])
                active = details["active"]["at_5pct"]
                self.assertEqual(active["nominal"], details["frozen"]["at_5pct"]["nominal"])
                self.assertFalse(details["off"]["long"]["passed"])
                for label, mode, p in study.tests(5):
                    if p:
                        failure = active[label]["first_error"]
                        prefix = row["variants"][profile]["short"][mode][str(p)]
                        self.assertEqual(prefix, failure and failure["launch"])
            self.assertEqual(row["same_rate"]["period_ps"], controls.GUARDED["compact_cut15"][corner])
            period = row["variants"]["grouped_faster"]["period_ps"]
            for sweep in row["calibration"].values():
                windows = [v["phase_ps"] if v else None for v in sweep["by_field"].values()]
                self.assertEqual(sweep["joint"], study.interval(windows, period))

    def test_fitted_transfer(self):
        primary = json.loads((HERE / "results.json").read_bytes())
        fitted = json.loads((HERE / "fitted.json").read_bytes())
        for key in ("seed", "short", "sigma_pct", "dies"):
            self.assertEqual(primary[key], fitted[key])
        self.assertEqual(set(fitted["corners"]), set(study.CORNERS))
        for corner, row in fitted["corners"].items():
            baseline = primary["corners"][corner]
            cells = json.loads((study.PHYSICAL / f"fitted/{corner}.json").read_bytes())
            self.assertEqual(row["sha256"], dict(baseline["sha256"], cells=study.digest(cells)))
            self.assertEqual(set(row["variants"]), {"grouped", "grouped_faster"})
            for name, variant in row["variants"].items():
                self.assertEqual(variant["period_ps"], baseline["variants"][name]["period_ps"])
                self.assertEqual(len(variant["independent"]), fields.DIES)
                self.assertEqual(set(variant["runs"]), {k for p in (2, 5) for k, _, _ in study.tests(p)})
                for run in variant["runs"].values():
                    self.assertEqual(run["passed"], not run["errors"])
                    self.assertEqual(run["passed"], run["good"] == fields.SHORT)
                    self.assertEqual(run["first_error"] is None, run["passed"])

    def test_ss_pulse_widths(self):
        primary = json.loads((HERE / "results.json").read_bytes())
        record = json.loads((HERE / "receiver.json").read_bytes())
        for k in ("seed", "sigma_pct", "short"):
            self.assertEqual(primary[k], record[k])
        tested = primary["corners"]["ss"]["variants"][record["variant"]]
        self.assertEqual(record["period_ps"], tested["period_ps"])
        rx = json.loads(study.BOUNDARY.read_bytes())["envelope"]["ss"]
        for row, event in zip(record["draws"], tested["short"]["independent"], strict=True):
            self.assertEqual(event is None, not row["errors"])
            self.assertLessEqual(set(row["errors"]), {"rx_width"})
            self.assertEqual(row["min_width"]["limit_ps"] >= rx["min_width_ps"], event is None)
            self.assertGreater(row["min_gap"]["limit_ps"], rx["min_gap_ps"])
            self.assertGreater(row["settle_budget"]["limit_ps"], rx["max_settle_ps"])
            self.assertGreater(row["hold_before_contamination"]["limit_ps"], 0)
