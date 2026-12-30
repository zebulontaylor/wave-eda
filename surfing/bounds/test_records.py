"""Check the compact records against the graph, characterization and launch fixtures."""

from collections import Counter
import json
from pathlib import Path
import unittest

from surfing.bounds import controls, reduced, windows
from surfing.bounds.archive import TARGET, settings
from surfing.bounds.cases import hashes, inputs, load
from surfing.bounds.intervals import changes, demand
from surfing.bounds.solver import bound
from surfing.bounds.witness import trial


def read(name):
    return json.loads(Path(__file__).with_name(name + ".json").read_bytes())


class RecordTest(unittest.TestCase):
    def test_matrix(self):
        obj = read("results")
        matrix = [(r["name"], r["corner"], r["profile"]) for r in obj["cases"]]
        self.assertEqual(matrix, list(settings()))
        self.assertEqual(TARGET, obj["extension_ppm"])
        targets = set()
        for row in obj["cases"]:
            for plan in row.get("width_targets", []):
                targets.update(map(int, plan["driver_ppm"]))
            for run in row.get("selective", []):
                self.assertTrue(run["bounded"])
            for run in row["bounds"]:
                self.assertEqual("table" in run["inconclusive"], run["outside_table_nodes"] > 0)
        self.assertEqual(sorted(targets), obj["drivers"])
        case = load("tile", "ss", "fanout/1.15/2450")
        n = len(case.graph["inputs"])
        ops = Counter(case.graph["nodes"][i-n]["op"] for i in targets)
        self.assertEqual(ops, {"sbuf": 116, "sxor": 40})
        row, = [r for r in obj["cases"] if r["name"] == "tile"
                and r["profile"] == "fanout/1.15/2450"]
        self.assertEqual(row["sha256"], hashes(case))
        self.assertEqual(row["witness"][-1], trial(case, 50000))
        run = bound(**inputs(case), data_ppm=50000, timing_ppm=5000,
                    extend_ppm=dict.fromkeys(targets, TARGET["ss"]))
        self.assertEqual(run["margins_ps"], row["selective"][1]["margins_ps"])

    def test_ss_witnesses(self):
        obj = read("reduced")
        self.assertEqual(obj["cut"], list(reduced.CUT))
        for row in obj["cases"]:
            case = load("tile", "ss", row["profile"])
            self.assertEqual(row["sha256"], hashes(case))
            for label, test in row["tests"].items():
                pair = test["pair"]
                self.assertEqual(pair, reduced.report(case, label))
                self.assertEqual(pair["passed"], label == "nominal")
                self.assertEqual(pair["outside_table"], 0)
                skew = test["clipped_head_start_ps"]
                self.assertEqual(skew["1649"], test["target_skew_ps"])
                self.assertGreater(skew["1602"], test["skew_limit_ps"])
                if label in ("seven", "strong"):
                    args = reduced.perturb(case, label)
                    for i in obj["cut"]:
                        self.assertEqual((args["scale"][i], args["skew"][i]), (1, 0))
            self.assertEqual(row["tests"]["seven"]["passing_subsets"]["count"], 127)
            self.assertEqual(row["tests"]["three"]["passing_subsets"]["count"], 7)

    def test_matched_controls(self):
        fixture = json.loads((controls.WIDTH / "fixture.json").read_bytes())
        archive = read("reduced")
        row, = [r for r in archive["cases"] if r["period_ps"] == 2450]
        for label in ("nominal", "seven", "strong"):
            pair = fixture[label]
            self.assertEqual(pair["inputs_sha256"], row["sha256"])
            self.assertEqual(pair["words"], archive["stream"])
            self.assertEqual(pair["target"], row["tests"][label]["pair"])

    def test_paired_measurements(self):
        report = controls.generate(controls.WIDTH / "samples.csv")
        self.assertEqual(read("controls"), report)
        for case in report.values():
            self.assertEqual(case["pairs"], 136)
            self.assertTrue(case["passed"])

    def test_sensitivity(self):
        for group in read("sensitivity").values():
            best = max(group["rows"], key=lambda r: r["margins_ps"]["overlap"])
            self.assertIn("overlap", best["with_timing_50000_ppm"]["inconclusive"])

    def test_reset_deadlines(self):
        case = load("tile", "ss", "fanout/1.15/2450")
        entry, = [row for row in read("windows") if row["period_ps"] == 2450]
        self.assertEqual(hashes(case), entry["sha256"])
        targets = demand(read("results"), "ss")
        opts = changes(case, targets, "rise")
        run = bound(**inputs(case), data_ppm=20000, timing_ppm=20000, changes=opts,
                    trace=True, quarter_window=True)
        row, = [r for r in entry["checks"] if r["stress"] == "rise" and r["data_ppm"] == 20000]
        self.assertEqual(run["inconclusive"], ["window_reset"])
        self.assertGreater(run["margins_ps"]["recovery"], 0)
        self.assertEqual(row, dict(stress="rise", data_ppm=20000, timing_ppm=20000,
                                   **windows.report(run)))

    def test_interval_stress(self):
        obj = read("intervals")
        archive = read("results")
        case = load("tile", "ff", "cadence")
        targets = demand(archive, "ff")
        self.assertEqual(obj["selected"], len(targets))
        case_record, = [c for c in obj["cases"] if c["corner"] == "ff" and c["profile"] == "cadence"]
        effects = changes(case, targets, "rise")
        self.assertEqual(len(effects), len(targets) + case_record["neighbors"])
        self.assertTrue(set(reduced.CUT).issubset(effects))
        self.assertEqual(effects[1604].high_lo_ppm, 200000)
        self.assertEqual(effects[1602].high_lo_ppm, -10000)
        row, = [r for r in case_record["bounds"] if r["stress"] == "rise" and r["data_ppm"] == 20000]
        report = bound(**inputs(case), changes=effects, data_ppm=20000, timing_ppm=20000)
        self.assertEqual(report["margins_ps"], row["margins_ps"])
        self.assertTrue(report["bounded"])
        rough = changes(case, targets, "ff_rise_1p5_ps")
        coarse = bound(**inputs(case), changes=rough, data_ppm=20000, timing_ppm=20000)
        self.assertEqual(coarse["inconclusive"], ["overlap"])
