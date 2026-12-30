import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay.cases import Case, arithmetic, compare, parity
from replay.routed import Circuit, Source


def bank(names, width, pins):
    sources = {f"{name}{i}/Q": Source(f"{name}[{i}]", 100_000 + i, 6000, 7000)
               for name in names for i in range(width)}
    receivers = {f"{pin}/D": 101_000 + i for i, pin in enumerate(pins)}
    return Circuit(sources, [], receivers)


class LaunchTests(unittest.TestCase):
    def test_parity_leaf_clocks_and_xorshift(self):
        circuit = bank(["data"], 64, ["_126_"])
        case = parity(circuit, 901, 2, words=66)
        self.assertEqual(case.inputs["data0/Q"][:2], [(50_101_000, 0), (51_002_000, 1)])
        self.assertEqual(case.inputs["data1/Q"][1], (51_903_001, 1))
        self.assertEqual(case.captures["_126_/D"][:2],
                         [(51_904_000, 0, 0), (52_805_000, 1, 1)])
        self.assertEqual(case.end_fs, 51_904_000 + 65*901_000 + 675_750)
        word = sum(events[-1][1] << i for i, events in enumerate(case.inputs.values()))
        self.assertEqual(word, 0x3F801FC0)
        seeded = parity(circuit, 901, 1, words=2, seed=(1 << 64) - 1)
        self.assertEqual(seeded.inputs["data0/Q"], [(50_101_000, 1), (51_002_000, 0)])
        self.assertEqual(seeded.captures["_126_/D"][0], (51_003_000, 0, 0))
        with self.assertRaises(ValueError):
            parity(circuit, 901, 1, seed=0)

    def test_reject_drive_reaching_leaf_at_clock(self):
        circuit = bank(["data"], 64, ["_126_"])
        circuit.sources["data0/Q"] = Source("data[0]", 100_000, 0, 0, 449_000, 0)
        with self.assertRaisesRegex(ValueError, "misses launch 1"):
            parity(circuit, 900, 2, words=2)

    def test_stream_parity_tail_and_launch_order(self):
        circuit = bank(["data"], 64, ["_126_"])
        manifest = dict(top="parity_wave", words=80, inputs=["data"], captures=["_126_"],
                        seed="0xffffffffffffffff", launches=[f"data{i}" for i in range(64)])
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text(json.dumps(manifest))
            trial = arithmetic(circuit, path, None, 900, 2)
            control = parity(circuit, 900, 2, words=80)
            self.assertEqual(trial.inputs, control.inputs)
            self.assertEqual(trial.captures, control.captures)
            self.assertEqual(trial.end_fs - control.end_fs, 135_000)
            calibrated = arithmetic(circuit, path, None, 900, 2, first_source_fs=500_000_000)
            self.assertEqual(calibrated.inputs["data0/Q"][0], (500_100_000, 0))
            self.assertEqual(calibrated.captures["_126_/D"][0], (501_901_000, 0, 0))
            manifest["launches"].reverse()
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "launch order"):
                arithmetic(circuit, path, None, 900, 2)

    def stream(self, text, top="small_hd_wave", count=2):
        names, width, outputs = {
            "small_hd_wave": (["a", "b"], 12, 8),
            "tiled_wave": (["rows", "cols"], 32, 40),
            "tiledcsa_wave": (["rows", "cols"], 32, 40),
            "tiledcompact_wave": (["rows", "cols"], 32, 40),
        }.get(top, (["a", "b"], 16, 10))
        pins = [f"out{i}" for i in range(outputs)]
        circuit = bank(names, width, pins)
        manifest = dict(top=top, words=count, inputs=names, captures=pins,
                        seed="0xd1b54a32d192ed03",
                        launches=[name.split("/")[0] for name in circuit.sources])
        with TemporaryDirectory() as tmp:
            path, stim = Path(tmp) / "manifest.json", Path(tmp) / "stimulus.log"
            path.write_text(json.dumps(manifest))
            if text is not None:
                stim.write_text(text)
            return arithmetic(circuit, path, stim if text is not None else None, 901, 2)

    def test_hamming_packing_and_independent_ends(self):
        case = self.stream("W 1000 0 000000 00\nW 50552500 1 000fff ff\n")
        self.assertEqual(case.inputs["a0/Q"][1], (51_002_000, 1))
        self.assertEqual(case.inputs["b0/Q"], [(50_101_000, 0)])
        self.assertEqual(case.inputs["a3/Q"][1], (51_002_003, 1))
        self.assertEqual(case.captures["out0/D"][1], (52_805_000, 1, 1))
        self.assertEqual(case.captures["out2/D"][1], (52_805_002, 1, 1))
        self.assertEqual(case.pin_ends["out0/D"], 53_615_900)
        self.assertEqual(case.end_fs, 53_615_907)

    def test_stream_without_drive_log(self):
        case = self.stream(None, count=82)
        # The two random words after the directed tests use the full 64-bit
        # state between steps, even though only 24 input bits are driven.
        word = sum(events[-1][1] << i for i, events in enumerate(case.inputs.values()))
        self.assertEqual(word, 0x89ff89)
        values = [sum(rows[i][2] << bit for bit, rows in enumerate(case.captures.values()))
                  for i in (16, 39, 40, 63, 64, 80, 81)]
        self.assertEqual(values, [1, 64, 1, 64, 0xf8, 0x67, 0x96])

    def test_stopped_trial_checks_in_flight_drives_and_final_capture(self):
        pins = [f"out{i}" for i in range(10)]
        circuit = bank(["a", "b"], 16, pins)
        manifest = dict(top="dot4compact_wave", words=10000, inputs=["a", "b"], captures=pins,
                        seed="0xd1b54a32d192ed03",
                        launches=[name.split("/")[0] for name in circuit.sources])
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text(json.dumps(manifest))
            stop = 50_102_000 + 5_900_000
            stim = Path(tmp) / "stimulus.log"
            lines = [f"W {50_102_000 + i*1_000_000 - 500_000 if i else 1000} {i} "
                     + ("ffffffff 384\n" if i % 2 else "00000000 000\n") for i in range(7)]
            stim.write_text("".join(lines[:-1]))
            with self.assertRaisesRegex(ValueError, "stimulus length"):
                arithmetic(circuit, path, stim, 1000, 2, stop_fs=stop)
            stim.write_text("".join(lines))
            prefix = arithmetic(circuit, path, stim, 1000, 2, stop_fs=stop)
            self.assertEqual(len(prefix.inputs["a0/Q"]), 6)
            self.assertEqual(len(prefix.captures["out0/D"]), 4)
            self.assertEqual(prefix.end_fs, stop)
            case = Case({}, {"f/D": [(50, 0, 0)]}, 65)
            log = Path(tmp) / "events.log"
            log.write_text("D 10 1\nC 50 0 0\n")
            traces = {"f/D": [(10, 1), (70, 0)]}
            with self.assertRaises(ValueError):
                compare(case, traces, {"f/D": log})
            row = compare(case, traces, {"f/D": log}, stop_fs=65)
            self.assertEqual((row["trace_errors"], row["sample_errors"]), (0, 1))
            log.write_text("D 10 1\n")
            self.assertEqual(compare(case, traces, {"f/D": log}, stop_fs=65)["trace_errors"], 1)

    def test_four_products_keep_bit_nine(self):
        for top in ("dot4_wave", "dot4csa_wave", "dot4compact_wave"):
            case = self.stream("W 1000 0 00000000 000\nW 50552500 1 ffffffff 384", top)
            self.assertEqual(case.captures["out9/D"][1], (52_805_009, 1, 1))

    def test_tile_stimulus_and_row_major_packing(self):
        case = self.stream(None, "tiled_wave", count=161)
        self.assertEqual(case, self.stream(None, "tiledcsa_wave", count=161))
        self.assertEqual(case, self.stream(None, "tiledcompact_wave", count=161))

        def word(i):
            bits = (next(value for t, value in reversed(queue)
                         if t <= 50_101_000 + 901_000*i + bit % 32)
                    for bit, queue in enumerate(case.inputs.values()))
            return sum(value << bit for bit, value in enumerate(bits))

        def sums(i):
            packed = sum(rows[i][2] << bit for bit, rows in enumerate(case.captures.values()))
            return [(packed >> shift) & 1023 for shift in (0, 10, 20, 30)]

        self.assertEqual(sums(1), [900] * 4)
        self.assertEqual(sums(79), [0] * 4)
        self.assertEqual(sums(143), [900, 780, 900, 780])
        self.assertEqual(word(144), 0x55555555aaaaaaaa)
        self.assertEqual(word(145), 0xaaaaaaaa55555555)
        self.assertEqual(sums(144), [200] * 4)
        self.assertEqual(sums(159), [200] * 4)
        # The first random word has four distinct sums, exposing a transposition.
        self.assertEqual(word(160), 0x9443ec755d18e819)
        self.assertEqual(sums(160), [344, 189, 273, 125])

    def test_reject_corrupt_stimulus(self):
        for bad in ("", "W 50552501 1 fff ff", "W 50552500 0 fff ff",
                    "W 50552500 1 fff 00", "W 50552500 1 01 01", "W 50552500 1 xx ff"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.stream("W 1000 0 0 0\n" + bad)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "events.log"
        self.case = Case({}, {"D": [(10, 0, 1), (20, 1, 0)]}, 30, {"D": 27})
        self.queue = {"D": [(2, 3), (3, 2), (4, 1), (11, 0), (28, 1)]}
        self.rows = "D 2 z\nD 3 x\nD 4 1\nC 10 0 1\nD 11 0\nC 20 1 0\nE 27\n"

    def check(self, text):
        self.log.write_text(text)
        return compare(self.case, self.queue, {"D": self.log})

    def test_unknowns_and_tail(self):
        report = self.check(self.rows)
        self.assertEqual((report["changes"], report["captures"]), (4, 2))
        self.assertEqual((report["sample_errors"], report["trace_errors"]), (0, 0))

    def test_strict_record_comparison(self):
        for before, after in (("D 3 x", "D 3 z"), ("D 4 1", "D 5 1"),
                              ("C 10 0 1", "C 10 1 1"), ("C 20 1 0", "C 20 1 1"),
                              ("C 10 0 1", "C 9 0 1"), ("E 27", "E 28"),
                              ("D 11 0\n", ""), ("C 20 1 0\n", "")):
            with self.subTest(before=before, after=after):
                report = self.check(self.rows.replace(before, after))
                self.assertEqual(report["sample_errors"], 0)
                self.assertEqual(report["trace_errors"], 1)
                self.assertEqual(report["first_trace_error"]["record"], before[0])

    def test_matching_trace_can_sample_wrong_word(self):
        self.queue["D"][3] = (21, 0)
        report = self.check(self.rows.replace("D 11 0\nC 20 1 0", "C 20 1 0\nD 21 0"))
        self.assertEqual(report["trace_errors"], 0)
        self.assertEqual(report["sample_errors"], 1)
        self.assertEqual(report["first_sample_error"]["launch_id"], 1)

    def test_collision_and_missing_history(self):
        report = compare(self.case, {"D": [(1, 1), (10, 0)]})
        self.assertEqual(report["sample_errors"], 1)
        self.assertTrue(report["first_sample_error"]["collision"])
        report = compare(self.case, {"D": []})
        self.assertEqual(report["sample_errors"], 2)
        self.assertEqual(report["first_sample_error"]["actual"], 2)

    def test_malformed_logs(self):
        for bad in ("", "E -1", "E 27\nE 27", "D 2 2\nE 27", "D 7 x\nD 2 1\nE 27",
                    "C 10 0 x\nE 27", "D 1 0", "E 27\nD 28 0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.check(bad)
        with self.assertRaises(ValueError):
            compare(self.case, self.queue, {})

    def test_reject_unordered_or_invalid_queues(self):
        for queue in ([(4, 0), (2, 1)], [(-1, 1)], [(5, 4)]):
            with self.assertRaisesRegex(ValueError, "invalid replay event"):
                compare(self.case, {"D": queue})
