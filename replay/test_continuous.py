"""Exercise the queue engine independently of the routed builds and VCS logs."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from replay import cases, continuous, engine, routed

HERE = Path(__file__).resolve().parent


class ClockTests(unittest.TestCase):
    def test_stopped_log_must_match_bench_sample(self):
        row = "Launch 142 output 0 Q=0 expected=1 on edge 144 at 2672969006 fs"
        stamp = "Time: 2689349006 fs"
        manifest = {"captures": ["f"]}
        stop, error = continuous.stopped_at([row, stamp], manifest, 18200, 2)
        self.assertEqual(stop, 2689349006)
        self.assertEqual((error["pin"], error["launch_id"]), ("f/D", 142))
        for lines in ([row], [stamp], [row, stamp, stamp], [row, "Time: 2689349005 fs"],
                      [row.replace("edge 144", "edge 143"), stamp]):
            with self.assertRaises(ValueError):
                continuous.stopped_at(lines, manifest, 18200, 2)

    def test_q_delays_and_four_word_restart(self):
        circuit = routed.Circuit({"a": routed.Source("a", 30, 0, 0)}, [], {"D": 40}, {"D": (11, 23)})
        samples = [(310040 + i*5000, i, i % 2) for i in range(4)]
        launches = [(300030 + i*5000, i % 2) for i in range(4)]
        case = cases.Case({"a": launches.copy()}, {"D": samples}, 329540)
        rows = []
        for first, n in [(300000, 9), (500000, 6)]:
            rows.append(f"REQUEST {first-1000} 1 5")
            rows += [f"CLK {first+2500*i} {1-i%2} 1" for i in range(2*n)]
        clocks = continuous.add_restart(circuit, case, rows, 300000, 5)
        self.assertEqual(case.inputs["a"], launches + [(t+200000, b) for t, b in launches])
        queues = {"D": [(t+7000, b) for t, b in case.inputs["a"]]}
        expected = "".join(f"Q {t+offset+(11 if b else 23)} 0 {b}\n"
                           for offset in (0, 200000) for t, _, b in samples)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "q.log"
            log.write_text(expected)
            report = continuous.compare_q(circuit, case, queues, clocks, log)
            self.assertEqual((report["q_changes"], report["q_errors"]), (8, 0))
            self.assertEqual((report["restart_captures"], report["restart_errors"]), (4, 0))
            log.write_text(expected.replace("515051", "515050"))
            report = continuous.compare_q(circuit, case, queues, clocks, log)
            self.assertEqual(report["first_q_error"]["time_fs"], 515050)
            self.assertEqual(report["q_errors"], 1)
        with self.assertRaises(ValueError):
            continuous.add_restart(circuit, case, rows[:-2], 300000, 5)

    def test_root_burst_and_launch_monitors(self):
        first = 302_402_000
        rows = ["REQUEST 260002000 2 4800", "LOCK 300002000"]
        rows += [f"CLK {first + i * 2_400_000} {1 - i % 2} 1" for i in range(10)]
        rows += ["RETUNE 330000000", "REQUEST 400000000 2 4800"]
        self.assertEqual(continuous.calibrated_clock(rows, 3), (first, 4800))
        for changed in ("CLK 302402000 1 0", "CLK 302402001 1 1", "CLK 302402000 0 1", ""):
            with self.assertRaises(ValueError):
                continuous.calibrated_clock(rows[:2] + [changed] + rows[3:], 3)
        circuit = routed.Circuit({"a/Q": routed.Source("in", 1300, 0, 0)}, [], {})
        manifest = {"words": 3, "launches": ["a"]}
        correct = ["LAUNCH 0 302403300 312003300 3"]
        self.assertEqual(continuous.launch_clocks(correct, circuit, manifest, 4800, first), 1)
        for wrong in ([], correct * 2, ["LAUNCH 0 302403301 312003301 3"]):
            with self.assertRaises(ValueError):
                continuous.launch_clocks(wrong, circuit, manifest, 4800, first)


@unittest.skipUnless(shutil.which("g++") and shutil.which("make"), "needs a C++17 compiler and Make")
class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(build.cleanup)
        subprocess.run(["make", "-s", "cpu", f"OUT={build.name}"], cwd=HERE, check=True)
        directory = patch.object(engine, "BUILD", Path(build.name))
        directory.start()
        cls.addClassCleanup(directory.stop)

    def test_delayed_events_and_crossing_pulse(self):
        expected = {"pulse": [(2000, 0), (70000, 1)],
                    "delay": [(135000, 0), (327000, 1), (391000, 0),
                              (455000, 1), (583000, 0), (647000, 1)]}
        for name, circuit, case in continuous.fixtures():
            with self.subTest(name):
                result = engine.Packed(circuit, [case.inputs], 8).run()
                self.assertEqual(result.traces, [{"D": expected[name]}])
                self.assertEqual(result.stats["cancellations"], int(name == "pulse"))
                self.assertEqual(cases.compare(case, result.traces[0])["sample_errors"], 0)
                if name == "delay":
                    wrong = continuous.alternate_index(case, result.traces[0], 2)
                    self.assertEqual((wrong["words"], wrong["mismatches"]), (4, 3))

    def test_fifteen_event_limit(self):
        self.assertTrue(continuous.overflow("cpu")["overflow_detected"])

    def test_missing_values_and_equal_due_time(self):
        # A controlling zero fixes AND's result while the other side is X.
        # At 11 fs the pending rise matures exactly when the input falls.
        circuit = routed.Circuit({s: routed.Source(s, 0, 0, 0) for s in "ab"},
                                 [routed.Gate("D", ("a", "b"), 8, ((5, 4),) * 8)], {"D": 0})
        inputs = {"a": [(0, 0), (6, 1), (11, 0), (19, 1)],
                  "b": [(5, 1), (17, 3), (29, 1)]}
        result = engine.Packed(circuit, [inputs], 10).run()
        self.assertEqual(result.traces[0]["D"], [(4, 0), (11, 1), (15, 0), (23, 2), (34, 1)])

    def test_dense_and_sparse_streams_with_skew(self):
        circuit = routed.Circuit({"x": routed.Source("x", 0, 1, 2),
                                  "y": routed.Source("y", 3, 1, 2)},
                                 [routed.Gate("D", ("x", "y"), 6, ((1, 1),) * 8)], {"D": 0})
        start = 10**12
        words = [[0, 1, 1, 3], [3, 2, 1, 0], [1, 1, 1, 1]]
        dense = engine.WordStreams(words, ["x", "y"], start, 500)
        sparse = [{pin: [(start + i * 500 + source.clock_fs, (word >> j) & 1)
                         for i, word in enumerate(stream)]
                   for j, (pin, source) in enumerate(circuit.sources.items())} for stream in words]
        packed = engine.Packed(circuit, dense, 8)
        reference = engine.Packed(circuit, sparse, 8).run()
        self.assertEqual(packed.run(threads=2).traces, reference.traces)
        self.assertEqual(packed.run().traces, reference.traces)
        with self.assertRaises(OverflowError):
            engine.Packed(circuit, dense, 1)
        with self.assertRaises(ValueError):
            engine.Packed(circuit, [{"x": [(5, 1), (5, 0)], "y": []}], 8)

    def test_routed_pulse_loss(self):
        row = json.loads((HERE / "results/hdall50.json").read_text())
        error = row["first_sample_error"]
        src, pad, pin = row["input"], row["output"], error["pin"]
        circuit = routed.Circuit(
            {src: routed.Source(src, 0, 0, 0)},
            [routed.Gate(pad, (src,), 2, (tuple(row["rise_fall_fs"]),) * 2),
             routed.Gate(pin, (pad,), 2, (tuple(row["wire_to_D_rise_fall_fs"]),) * 2)],
            {pin: 0})
        samples = [(error["time_fs"], error["launch_id"], error["expected"])]
        case = cases.Case({src: row["input_events"]}, {pin: samples}, 841000000)
        result = engine.Packed(circuit, [case.inputs], 8).run()
        self.assertEqual(result.traces[0][pin], list(map(tuple, row["D_events"])))
        self.assertEqual(result.stats["cancellations"], 1)
        self.assertEqual(cases.compare(case, result.traces[0])["first_sample_error"],
                         {**error, "collision": False})
