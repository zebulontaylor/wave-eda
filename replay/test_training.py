import json
from pathlib import Path
import unittest

from replay import cases, stress, training


class TrainingTest(unittest.TestCase):
    def test_preset_uses_taps_only(self):
        rows = [dict(lo=1, hi=1, clk_code=2, period_ps=4800),
                dict(lo=0, hi=0, clk_code=3, period_ps=18200)]
        table = dict(feasible=True, step_ps=100, entries=rows)
        self.assertEqual(training.coarse_preset(table), 18200)
        with self.assertRaises(ValueError):
            training.coarse_preset(dict(table, entries=rows[:1]))
        with self.assertRaises(ValueError):
            training.coarse_preset(dict(table, step_ps=50))

    def test_move_inward_on_either_side(self):
        errors = [1] * 7 + [0] * 12 + [1] * 22
        self.assertEqual(training.choose(18200, errors, 1), 17900)
        self.assertEqual(training.choose(18200, errors[::-1], 4), 18800)
        self.assertEqual(training.choose(18200, [1] * 16 + [0] * 9 + [1] * 16, 4), 18200)

    def test_reject_missing_edges_gaps_and_narrow_runs(self):
        for errors in ([1] * 41, [0] * 41, [1] + [0] * 40, [0] * 40 + [1],
                       [1] + [0] * 19 + [1] + [0] * 19 + [1], [1] * 19 + [0] * 2 + [1] * 20):
            self.assertIsNone(training.choose(18200, errors, 1))
        with self.assertRaises(ValueError):
            training.choose(18200, [1, 0, 1], 0)

    def test_disjoint_holdout_and_isolated_lanes(self):
        isolated, *rest = training.holdout()
        words = cases._words("tiledcsa_wave", 64, training.TRAIN_WORDS, 0xd1b54a32d192ed03)
        self.assertTrue(set(words).isdisjoint(w for row in [isolated, *rest] for w in row))
        for i, word in enumerate(isolated):
            answer = cases._result("tiledcsa_wave", 32, word)
            self.assertEqual(answer.bit_length(), 10 * (1 + i // 32))
            self.assertEqual(answer & ~(0x3ff << (10 * (i // 32))), 0)
        self.assertEqual(len(rest), 16)
        self.assertEqual(len({tuple(s) for s in rest}), 16)

    def test_reconstruct_saved_choices(self):
        for trial in ("tile_joint2", "tile_clone1", "tile_clone_robust"):
            path = Path(__file__).parent / f"results/training_{trial}.json"
            saved = json.loads(path.read_text())
            preset = saved["preset_ps"]
            self.assertEqual([(s["mode"], s["percent"]) for s in saved["scenarios"]], training.FIELDS)
            for row in saved["scenarios"]:
                chosen = row["selected_ps_by_guard"]
                expected = {str(g): training.choose(preset, row["training_bit_errors"], g)
                            for g in (0, 1, 4)}
                self.assertEqual(chosen, expected)
                for ps in {preset, *chosen.values()} - {None}:
                    points = stress.operating_points({"ss": ps}, saved["jitter_ps"], saved["drift_ppm"])
                    observed = [s["period_ps"] for s in row["holdout"][str(ps)]]
                    self.assertEqual(observed, [p for _, p in points.values()])
