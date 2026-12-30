"""Validate archived results offline. Tie them to the independent CAE log inventory when present."""

from pathlib import Path
import unittest

from replay import cases
from replay.pareto.workload import COUNT, RESULTS, encode, held_out, load_json


GATE = Path(__file__).resolve().parents[3] / "wave-physical/pareto/gate/results"
TOP = "tiledcompact_wave"


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = {p.stem: load_json(p) for p in RESULTS.glob("tile_*.json")}
        bench = cases._words(TOP, 64, COUNT, 0xd1b54a32d192ed03)
        cls.stimulus = dict(bench=bench, holdout=held_out(bench))

    def test_reference_vectors(self):
        self.assertTrue(self.records)
        self.assertEqual(len(set(self.stimulus["holdout"])), COUNT)
        self.assertFalse(set(self.stimulus["holdout"]) & set(self.stimulus["bench"]))
        expected = {name: [cases._result(TOP, 32, word) for word in row]
                    for name, row in self.stimulus.items()}
        for name, record in self.records.items():
            with self.subTest(name=name):
                self.assertEqual(record["words"], COUNT)
                stimulus, answers = self.stimulus, expected
                if "directed" in record:
                    bench = list(stimulus["bench"])
                    directed = [int(w, 16) for w in record["directed"]]
                    bench[16:16+len(directed)] = directed
                    stimulus = dict(bench=bench, holdout=held_out(bench))
                    answers = {name: [cases._result(TOP, 32, word) for word in row]
                               for name, row in stimulus.items()}
                for label in stimulus:
                    self.assertEqual(encode(stimulus[label]), record["words_sha256"][label])
                    self.assertEqual(encode(answers[label]), record["answers_sha256"][label])
                for value in record["route_sha256"].values():
                    self.assertRegex(value, "^[0-9a-f]{64}$")

    def test_receiver_alignment(self):
        for name, record in self.records.items():
            for row in record.get("cases", []):
                k = row["expected_latency"]
                with self.subTest(source=name, period=row["period_ps"], k=k):
                    self.assertTrue(row["cpu_cuda_verified"])
                    self.assertEqual(row["trace_errors"], 0)
                    self.assertEqual(len(row["trace_sha256"]), 40)
                    self.assertEqual(row["fill"]["changes"], k*64)
                    self.assertGreater(row["fill"]["overlap_fs"], 0)
                    full = row["full_replay"]
                    self.assertEqual(full["overflow"], 0)
                    self.assertGreater(full["cancellations"], 0)
                    if row["stopped_fs"]:
                        error = row["first_sample_error"]
                        self.assertEqual(error["launch_id"], full["first_sample_error"]["launch"])
                        # VCS stops on the earliest leaf. The whole-burst scorer breaks
                        # same-launch ties by packed pin order.
                        if row["sample_errors"] == 1:
                            self.assertEqual(error["pin"], full["first_sample_error"]["pin"])
                            self.assertEqual(error["time_fs"], full["first_sample_error"]["edge_fs"])
                        else:
                            self.assertLessEqual(error["time_fs"], full["first_sample_error"]["edge_fs"])
                        self.assertGreaterEqual(full["sample_errors"], row["sample_errors"])
                    else:
                        self.assertEqual(row["launch_clocks_checked"], 64)
                        self.assertEqual(row["captures"], 40*COUNT)
                        self.assertEqual(full["sample_errors"], 0)
                        self.assertEqual(row["sample_errors"], 0)
                        self.assertEqual(full["wrong_depth"],
                                         dict(words=9999, earlier_k=9921, later_k=9921))
        negative = self.records["tile_k3"]["cases"][-1]
        self.assertEqual(negative["expected_latency"], 2)
        self.assertEqual(negative["sample_errors"], 40)
        self.assertEqual(negative["captures"], 40)

    @unittest.skipUnless(GATE.is_dir(), "No neighboring physical gate archive")
    def test_gate_evidence(self):
        runs = {}
        for path in GATE.glob("*.json"):
            report = load_json(path)
            if report.get("top") == TOP:
                for stem, case in report["cases"].items():
                    runs[(report["log_sha256"]["manifest.json"], stem)] = report, case
        for name, record in self.records.items():
            for row in record.get("cases", []):
                tag = record["corner"]
                stem = f'{tag}_{row["period_ps"]}'
                with self.subTest(source=name, case=stem):
                    evidence, case = runs[row["gate_manifest_sha256"], stem]
                    hashes = evidence["log_sha256"]
                    self.assertEqual(hashes[stem+".log"], row["log_sha256"])
                    self.assertEqual(hashes[stem+"_stimulus.log"], row["stimulus_sha256"])
                    self.assertEqual([hashes[f"{stem}_bit{i}_events.log"] for i in range(40)],
                                     row["trace_sha256"])
                    self.assertEqual(record["route_sha256"]["trial"], evidence["trial_sha256"])
                    self.assertEqual(record["route_sha256"][tag+".sdf"], case["annotation"]["sdf_sha256"])
                    self.assertEqual(record["phase_ps"], evidence["phase_ps"])
                    self.assertEqual(case["expected_latency"], row["expected_latency"])
                    if row["stopped_fs"]:
                        self.assertEqual(case["first_bad_launch"]["index"],
                                         row["first_sample_error"]["launch_id"])
                    else:
                        self.assertEqual(len(case["pins"]), 40)
                        for key in ("changes", "captures"):
                            self.assertEqual(sum(r[key] for r in case["pins"].values()), row[key])
                    if "probes" in row:
                        self.assertEqual(hashes[stem+"_probe.log"], row["probes"]["sha256"])

    def test_trigger_history(self):
        for trigger in load_json(RESULTS / "triggers.json"):
            base = trigger["bench_center"]
            for row in trigger["periods"]:
                pulse = row["pulse"]
                self.assertEqual([int(w, 16) for w in pulse["words"]],
                                 self.stimulus["bench"][base-2:base+3])
                self.assertEqual(row["sample_errors"], int(pulse["margin_fs"] < 0))
                self.assertEqual(row["aperture_errors"], 0)
                self.assertEqual(row["overflow"], 0)
                self.assertEqual(pulse["high_fs"][1] - pulse["high_fs"][0], pulse["width_fs"])
                self.assertEqual(pulse["width_fs"] - pulse["delay_fs"], pulse["margin_fs"])
                found = 0
                for record in self.records.values():
                    for full in record.get("cases", []):
                        if "pulse" in full and row["period_ps"] == full["period_ps"]:
                            for key in ("pin", "width_fs", "delay_fs", "margin_fs", "emitted", "words"):
                                self.assertEqual(pulse[key], full["pulse"][key])
                            found += 1
                self.assertEqual(found, int(row["period_ps"] != 2029))

    def test_empirical_boundaries(self):
        # Lower and upper brackets for simultaneous pass on both 10k streams.
        expected = {"tile_k3_sweep": (2030, 2062), "tile_k3b_sweep": (1785, 1967),
                    "tile_k3b_ff_sweep": (1146, 1221), "tile_k4_sweep": (1689, 1744),
                    "tile_k3d_phase": (1564, 1677), "tile_k3e_phase": (1486, 1526),
                    "tile_k3f_phase": (1483, 1496), "tile_k3h_phase": (1433, 1497),
                    "tile_k3phase_phase": (1345, 1356)}
        for name, bounds in expected.items():
            with self.subTest(record=name):
                data = self.records[name]
                passed = {}
                for key, row in data["periods_ps"].items():
                    if "aperture_ps" in row:
                        passed[int(key)] = any(a <= int(key)*data["k"] <= b for a, b in row["aperture_ps"])
                    else:
                        passed[int(key)] = all(row[tag]["sample_errors"] == row[tag]["aperture_errors"] == 0
                                               for tag in ("bench", "holdout"))
                low, high = bounds
                self.assertFalse(passed[low-1] or passed[high+1])
                self.assertTrue(passed[low] and passed[high])
                self.assertTrue(all(ok == (low <= t <= high) for t, ok in passed.items()))

    def test_ideal_phase_intersection(self):
        for name, record in self.records.items():
            for key, row in record.get("periods_ps", {}).items():
                self.assertEqual(row["overflow"], 0)
                if "sample_ps" not in row:
                    continue
                with self.subTest(source=name, period=key):
                    low, high = record["ideal_capture_latency_ps"]
                    age = int(key)*record["k"]
                    intersection = {}
                    for category in ("sample_ps", "aperture_ps"):
                        def ages(r):
                            return {age for a, b in r[category] for age in range(a, b+1)}
                        common = ages(row["bench"]) & ages(row["holdout"])
                        self.assertEqual(common, ages(row))
                        self.assertTrue(all(low <= a <= high for a in common))
                        intersection[category] = common
                    self.assertTrue(intersection["aperture_ps"] <= intersection["sample_ps"])
                    self.assertEqual(bool(row["sample_ps"]), row["best_sample_errors"] == 0)
                    self.assertEqual(bool(row["aperture_ps"]), row["best_total_errors"] == 0)
                    self.assertGreaterEqual(row["best_total_errors"], row["best_sample_errors"])
                    if low <= age <= high:
                        for stream in ("bench", "holdout"):
                            s, a = row[stream]["unshifted_errors"]
                            for target, passes in (("sample_ps", s == 0), ("aperture_ps", s == a == 0)):
                                self.assertEqual(passes, any(x <= age <= y for x, y in row[stream][target]))

    def test_phase_frontier(self):
        for name, t in (("tile_k3b", 1478), ("tile_k3b_ff", 1025), ("tile_k4", 1520),
                        ("tile_k4_ff", 1078), ("tile_k4b", 1503), ("tile_k3d", 1336),
                        ("tile_k3e", 1403), ("tile_k3f", 1457), ("tile_k3h", 1305),
                        ("tile_k3phase", 1321)):
            rows = self.records[name+"_phase"]["periods_ps"]
            self.assertFalse(rows[str(t-1)]["aperture_ps"])
            self.assertEqual(min(int(k) for k, v in rows.items() if v["aperture_ps"]), t)

    def test_matching_scans(self):
        for name in ("tile_k3phase", "tile_k3b", "tile_k4", "tile_k3b_ff"):
            direct = self.records[name+"_sweep"]
            phase = self.records[name+"_phase"]
            self.assertEqual(direct["route_sha256"], phase["route_sha256"])
            common = direct["periods_ps"].keys() & phase["periods_ps"].keys()
            self.assertTrue(common)
            for t in common:
                for stream in ("bench", "holdout"):
                    row = direct["periods_ps"][t][stream]
                    self.assertEqual([row["sample_errors"], row["aperture_errors"]],
                                     phase["periods_ps"][t][stream]["unshifted_errors"], (name, stream, t))

    def test_two_cycle_controls(self):
        for name, periods in (("tile_k3d", [2500, 1600, 10400]),
                              ("tile_k3phase", [2100, 1300, 8800])):
            for tag, t in zip(("tt", "ff", "ss"), periods):
                record = self.records[f"{name}_at2_{tag}"]
                row, = record["cases"]
                self.assertEqual(row["expected_latency"], 2)
                self.assertEqual(record["corner"], tag)
                self.assertEqual(row["period_ps"], t)
                self.assertEqual(row["full_replay"]["aperture_errors"], 0)
                self.assertEqual(record["route_sha256"]["trial"], self.records[name+"_tt"]["route_sha256"]["trial"])

    def test_measured_totals(self):
        rows = [row for record in self.records.values() for row in record.get("cases", [])]
        self.assertEqual(len(rows), 29)
        self.assertEqual(sum(row["stopped_fs"] is None for row in rows), 24)
        self.assertEqual(sum(row["changes"] for row in rows), 7103663)
        self.assertEqual(sum(row["captures"] for row in rows), 9934080)
