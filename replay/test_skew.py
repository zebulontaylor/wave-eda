"""Bind the held-out stress to both routed clocks and the archived VCS pin traces."""

import json
import unittest

from replay import cases, routed, skew


class SkewChecks(unittest.TestCase):
    def test_reference_phase_and_polarity(self):
        c = routed.Circuit({"a/Q": routed.Source("a", 370, 120, 200, 20, 40)},
                           [routed.Gate("z/D", ("a/Q",), 2, ((40, 20),) * 2)], {"z/D": 100})
        limits = dict(capture="z", uncertainty_ps=0,
                      pins_fs={"a": {"SETUP": [5, 15], "HOLD": [8, 29]}})
        updated = skew.perturb(c, 100, 5, 10)
        self.assertEqual(updated.sources["a/Q"], routed.Source("a", 394, 126, 210, 19, 38))
        self.assertEqual(updated.nodes[0].delays[0], (42, 21))
        self.assertEqual(skew.launch_check(updated, limits, 2),
                         dict(offset_fs=[294, 294], input_setup_fs=1241, input_hold_fs=715))

    @unittest.skipUnless(skew.REPORTS.is_dir(), "needs the calibration measurements from wave-lab")
    def test_holdout_and_closed_loop(self):
        inputs = skew.inputs()
        answers = [[cases._result("tiledcompact_wave", 32, word) for word in stream] for stream in inputs]
        failed = set()
        for layout in skew.LAYOUTS:
            result = json.loads((skew.RESULTS / f"skew_{layout}.json").read_bytes())
            paths = skew.records(layout)
            self.assertTrue(result["cuda_checked"])
            self.assertEqual(result["sources"], {k: skew.digest(p) for k, p in paths.items()})
            self.assertEqual(result["words_sha256"], skew.word_hash(inputs))
            self.assertEqual(result["answers_sha256"], skew.word_hash(answers))
            self.assertEqual((result["streams"], result["words"]), (len(inputs), len(inputs[0])))
            measured = json.loads(paths["measured"].read_bytes())
            replay = json.loads(paths["replay"].read_bytes())
            launch = json.loads(paths["launch"].read_bytes())
            self.assertEqual(result["netlist_sha256"], measured["manifest"]["sha256"]["routed.v"])
            self.assertEqual(set(result["corners"]), set(skew.TAGS))
            for tag, corner in result["corners"].items():
                baseline = replay["cases"][tag]
                log = measured["cases"][tag]
                self.check_nominal(tag, baseline, log, measured["evidence"])
                self.assertEqual(corner["sdf_sha256"], baseline["sdf_sha256"])
                ref = launch[tag]
                anchor = ref["clocks_fs"][ref["capture"]]
                self.assertEqual(anchor, corner["reference_fs"])
                offsets = [ref["clocks_fs"][pin] - anchor for pin in ref["pins_fs"]]
                runs = corner["runs"]
                self.assertEqual(runs["nominal"]["offset_fs"], [min(offsets), max(offsets)])
                profiles = list(skew.scenarios(baseline["period_ps"], max(map(abs, offsets)),
                                               fallback=layout == "tile_r3"))
                self.assertEqual(set(runs), {row[0] for row in profiles})
                for key, percent, period, shift in profiles:
                    row = runs[key]
                    self.assertEqual((row["delta_percent"], row["period_ps"], row["shift_fs"]),
                                     (percent, period, shift))
                    self.assertEqual(row["sample_errors"], 0)
                    self.assertGreater(min(row["input_setup_fs"], row["input_hold_fs"]), 0)
                    self.assertEqual(row["passed"], row["aperture_errors"] == 0)
                    self.assertEqual(row["passed"], min(row["setup_min_fs"], row["hold_min_fs"]) > 0)
                    if not row["passed"]:
                        failed.add((layout, tag, key))
                        self.check_failures(row, baseline, log["pins"], inputs, answers)
        self.assertEqual(failed, {("tile_r3", "ff", "late_extra")})

    def check_nominal(self, tag, replay, log, evidence):
        self.assertTrue(replay["checked_vcs"] and replay["passed"] and log["passed"])
        self.assertEqual(replay["sdf_sha256"], log["sha256"][tag + ".sdf"])
        for name in ("calibration", "q", "stimulus"):
            self.assertEqual(replay[name + "_sha256"], evidence[f"{tag}_{name}.log"])
        for pin, data in log["pins"].items():
            path = f"{tag}_bit{data['bit']}_events.log"
            self.assertEqual(replay["trace_sha256"][pin], evidence[path])
        self.assertEqual(replay["changes"], sum(p["changes"] for p in log["pins"].values()))
        self.assertEqual(replay["captures"], 400000)
        self.assertEqual(replay["launch_clocks_checked"], 64)
        for key in ("period_ps", "first_source_fs", "restart_fs"):
            self.assertEqual(replay[key], log["calibration"][key])
        self.assertEqual(replay["restart_captures"], 40 * log["calibration"]["restart_words"])
        for key in ("transitions", "cancellations", "overflow"):
            self.assertEqual(replay["cpu"][key], replay["cuda"][key])
        for key in ("sample_errors", "trace_errors", "aperture_errors", "q_errors", "restart_errors"):
            self.assertEqual(replay[key], 0)

    def check_failures(self, run, nominal, pins, inputs, answers):
        self.assertEqual(len(run["witnesses"]), run["aperture_errors"])
        self.assertEqual(run["setup_min_fs"], min(w["slack_fs"] for w in run["witnesses"]))
        for w in run["witnesses"]:
            stream, launch, start = w["stream"], w["launch"], w["first_word"]
            self.assertEqual([int(x, 16) for x in w["words"]], inputs[stream][start:launch+3])
            pin = pins[w["pin"]]
            self.assertEqual(w["output_bit"], pin["bit"])
            value = (answers[stream][launch] >> pin["bit"]) & 1
            self.assertEqual(w["expected"], value)
            edge = nominal["first_source_fs"] + pin["insertion_fs"] + (launch+2)*run["period_ps"]*1000
            self.assertEqual(w["capture_fs"], edge)
            self.assertIn([edge+w["distance_fs"], value], w["events_fs"])
            self.assertEqual(w["required_fs"], pin["margins_fs"][str(value)][0])
            self.assertEqual(w["slack_fs"], -w["distance_fs"] - w["required_fs"])
