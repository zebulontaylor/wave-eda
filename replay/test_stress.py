from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay.routed import Circuit, Gate, Source
from replay.stress import batch_limit, check, margins, operating_points, stream, trial_periods


class StressTest(unittest.TestCase):
    def test_tile_patterns_reach_both_buses(self):
        a, b, c, d = stream(12, 6, 4, 64)
        self.assertEqual((a ^ b, c ^ d), ((1 << 64) - 1,) * 2)
        mask = 0xeeeeeeeeeeeeeeee
        for i, word in enumerate(stream(12, 7, 8, 64)):
            self.assertEqual(word & mask, mask * (i % 2))

    def test_adverse_intervals_round_outward(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text('[["tt", 4520, 2], ["tt", 8000, 1], ["ss", 17300, 2]]')
            periods = trial_periods(path.parent)
            self.assertEqual(periods, {"tt": 4520, "ss": 17300})
            points = operating_points(periods, 5, 1000)
            self.assertEqual(points["tt_short"], ("tt", 4510))
            self.assertEqual(points["ss_long"], ("ss", 17323))
            path.write_text('[["tt", 4520, 2], ["tt", 8000, 2]]')
            with self.assertRaises(ValueError):
                trial_periods(path.parent)
        with self.assertRaises(ValueError):
            operating_points(periods, 4600, 0)

    def test_combined_bench_uses_hashed_presets(self):
        with TemporaryDirectory() as tmp:
            trial = Path(tmp)
            periods = {"ss": 12400, "tt": 3200, "ff": 2100}
            entries = [{"tag": tag, "period_ps": period} for tag, period in periods.items()]
            raw = json.dumps({"feasible": True, "entries": entries}).encode()
            manifest = {"sha256": {"table.json": sha256(raw).hexdigest()}}
            (trial / "manifest.json").write_text(json.dumps(manifest))
            (trial / "table.json").write_bytes(raw)
            self.assertEqual(trial_periods(trial), periods)
            (trial / "table.json").write_bytes(raw.replace(b"12400", b"12500"))
            with self.assertRaisesRegex(ValueError, "table hash"):
                trial_periods(trial)

    def test_tile_batch_limit(self):
        circuit = Circuit({str(i): Source(str(i), 0, 0, 0) for i in range(64)},
                          [Gate("D", ("0",), 2, ((0, 0),) * 2)] * 5000,
                          {f"D{i}": 0 for i in range(40)})
        count = batch_limit(circuit, 1040, 2048)
        self.assertGreater(count, 0)
        self.assertLess(count, 128)
        self.assertLess(8 * 1040 * count * (5000 + 3 * 64), 2048 << 20)
        with self.assertRaises(ValueError):
            batch_limit(circuit, 1040, 1)

    def test_stimulus(self):
        self.assertEqual(stream(12, 0, 4), stream(12, 0, 5)[:4])
        self.assertNotEqual(stream(12, 0, 4), stream(12, 1, 4))
        a, b, c, d = stream(12, 6, 4)
        self.assertEqual((a ^ b, c ^ d), (0xffffffff, 0xffffffff))
        for i, word in enumerate(stream(12, 7, 8)):
            self.assertEqual(word & 0xeeeeeeee, 0xeeeeeeee * (i % 2))

    def test_polarity_and_clamping(self):
        rows = [dict(name="D:rise", setup_ps=39, hold_ps=-16),
                dict(name="D:fall", setup_ps=87, hold_ps=-30)]
        data = dict(uncertainty_ps=20, corners=[dict(name="tt_025C", endpoints=rows)])
        self.assertEqual(margins(data, "tt", ["D"]), {"D": [(107000, 0), (59000, 4000)]})

    def inspect(self, queue, answers):
        report = dict(sample_errors=0, aperture_errors=0, setup_min_fs=None, hold_min_fs=None)
        check(report, 7, [0]*len(answers), queue, "D", 1, 100, 50, [(12, 0), (5, 4)], answers)
        return report

    def test_slack_and_capture_index(self):
        trace = [(88, 0), (104, 1)]
        report = self.inspect(trace, [0, 2])
        self.assertEqual((report["setup_min_fs"], report["hold_min_fs"]), (0, 0))
        self.assertEqual(report["aperture_errors"] + report["sample_errors"], 0)
        bad = self.inspect(trace, [2, 0])
        self.assertEqual(bad["sample_errors"], 2)
        self.assertEqual(bad["first_sample_error"]["launch"], 0)
        report = self.inspect(trace, [0, 0])
        self.assertEqual(report["first_sample_error"]["launch"], 1)
        check(report, 7, [0, 0], trace, "D2", 1, 100, 50, [(12, 0), (5, 4)], [2, 2])
        self.assertEqual(report["first_sample_error"]["launch"], 0)
        self.assertEqual(report["first_sample_error"]["pin"], "D2")

    def test_non_nearest_transition(self):
        report = self.inspect([(89, 0), (94, 1)], [2])
        self.assertEqual(report["sample_errors"], 0)
        self.assertEqual(report["aperture_errors"], 1)
        self.assertEqual(report["first_aperture_error"]["slack_fs"], -1)

    def test_exact_capture_and_unknown(self):
        report = self.inspect([(80, 1), (100, 0)], [2])
        self.assertEqual(report["sample_errors"], 1)
        self.assertTrue(report["first_sample_error"]["collision"])
        self.assertEqual(report["aperture_errors"], 1)
        self.assertEqual(self.inspect([(80, 2)], [0])["sample_errors"], 1)

    def test_hold_after_last_edge(self):
        report = self.inspect([(80, 0), (153, 1)], [0, 0])
        self.assertEqual(report["first_aperture_error"]["launch"], 1)
        self.assertEqual(report["hold_min_fs"], -1)
