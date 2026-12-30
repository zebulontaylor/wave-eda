"""Check the event-model constraints and registered trace semantics."""

import gzip
import json
import unittest
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

AVAILABLE = bool(find_spec("torch") and find_spec("numpy"))
if AVAILABLE:
    import numpy as np

    from ..predict import load
    from ..routed.portable import encode
    from .__main__ import compare_devices
    from .assist import charge, split_models, volts
    from .fit import physical_words
    from .generic import logic_log, transfer
    from .profile import profile, project
    from .replay import launch_margin, margins, overlap, predict, read_log, spacing

HERE = Path(__file__).resolve().parent
GRAPH = HERE.parents[3] / "wave-rv32/surfing/exec/graph.json"


class Evidence(unittest.TestCase):
    def test_profiles_and_frozen_forecasts(self):
        for profile in HERE.glob("*_profile.json"):
            root = profile.name.removesuffix("_profile.json")
            fit = HERE / f"{root}_fit.json"
            if not fit.exists():
                # A cross-graph estimate has no fitted model of this graph.
                metadata = json.loads((HERE / f"{root}_estimate.json").read_bytes())
                self.assertEqual(metadata["qualification"], "unmeasured graph")
                self.assertEqual(
                    metadata["graph_sha256"],
                    json.loads(profile.read_bytes())["graph_sha256"],
                )
            else:
                self.assertEqual(
                    json.loads(profile.read_bytes()),
                    json.loads(fit.read_bytes())["timing"],
                )
        for path in HERE.glob("*_observed.json"):
            row = json.loads(path.read_bytes())
            root = path.name.removesuffix("_observed.json")
            forecast = HERE / f"{root}_forecast.json"
            if forecast.exists() and "forecast_sha256" in row:
                self.assertEqual(
                    sha256(forecast.read_bytes().strip()).hexdigest(),
                    row["forecast_sha256"],
                    path.name,
                )

    def test_routed_pin_table_is_bound_to_the_prediction(self):
        summary = json.loads((HERE / "rc760_pins_observed.json").read_bytes())
        plan = HERE / "rc760_pin_plan.json"
        self.assertEqual(
            summary["pin_plan_sha256"], sha256(plan.read_bytes().strip()).hexdigest()
        )
        self.assertEqual(
            json.loads(plan.read_bytes())["archive_sha256"],
            sha256((HERE / "rc760_forecast.json").read_bytes().strip()).hexdigest(),
        )
        table = gzip.decompress((HERE / "rc760_pins_observed.csv.gz").read_bytes())
        self.assertEqual(summary["csv_sha256"], sha256(table).hexdigest())
        self.assertEqual(len(table.splitlines()), 1 + 2 * (1158 + 1401))


@unittest.skipUnless(AVAILABLE, "requires NumPy and PyTorch")
class Backannotation(unittest.TestCase):
    @unittest.skipUnless(GRAPH.is_file(), "requires sibling execution graph")
    def test_forecast_replays_from_portable_files(self):
        calibration = load(HERE / "pre530_fit.json")
        stream = load(HERE / "pre530_stream.json")
        context = load(HERE / "hold530_context.json")
        path = HERE / "hold530.hex"
        words = [
            (int(w, 16), int(y, 16), True)
            for w, y in (line.split() for line in path.read_text().splitlines())
        ]
        words += [(*words[-1][:2], False)] * context["drain_repeats"]
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), context["hex_sha256"])
        forecast, _ = predict(load(GRAPH), calibration, words)
        self.assertEqual(forecast, load(HERE / "hold530_forecast.json"))
        self.assertEqual(
            sha256(encode(forecast)).hexdigest(), context["forecast_sha256"]
        )
        self.assertEqual(
            forecast["d_capture"]["hold_ps"], stream["d_capture"]["hold_ps"]
        )
        self.assertEqual(forecast["warnings"]["capture"], 1)
        self.assertTrue(all(group[3] >= 4 for group in calibration["pool_shift_ps"]))

    @unittest.skipUnless(GRAPH.is_file(), "requires sibling execution graph")
    def test_phase_shift_does_not_move_gates(self):
        calibration = load(HERE / "pre760_fit.json")
        rows = [(0, 0, True), (1, 1, True), (0, 0, True)]
        before, _ = predict(load(GRAPH), calibration, rows)
        after, _ = predict(load(GRAPH), calibration, rows, phase=-255)
        self.assertEqual(before["edges_fs_sha256"], after["edges_fs_sha256"])
        self.assertEqual(before["worst_reset"], after["worst_reset"])
        self.assertEqual(before["warnings"]["launch"], 1)
        self.assertEqual(after["warnings"]["launch"], 0)

    def test_device_rounding_tie_preserves_both_hashes(self):
        cpu = np.array([[[534.7345, 700.0]]])
        gpu = np.nextafter(cpu, np.inf)
        a, b = ({"edges_fs_sha256": key} for key in ("cpu", "cuda"))
        compare_devices(a, b, cpu, gpu)
        self.assertEqual(a["rounding_ties_fs"][0][:3], [0, 0, 0])
        self.assertEqual(a["cuda_edges_fs_sha256"], b["edges_fs_sha256"])
        with self.assertRaises(ValueError):
            compare_devices({"edges_fs_sha256": "cpu"}, b, cpu, gpu + 1e-4)

    def test_assist_projection_preserves_edges(self):
        self.assertEqual(project([50, 95], [90, 130], [80, 127], 100), [79, 126])
        self.assertEqual(project([50, 95], [55, 100], [80, 127], 100), [55, 100])
        with self.assertRaises(ValueError):
            project([50, 95], [55, 100], [98, 117], 100)

    def test_tx_replication(self):
        graph = {"inputs": [0, 1, 2], "input_bits": [0, 1, 1]}
        self.assertEqual(physical_words(graph, [0, 1, 2, 3]), [0, 1, 6, 7])
        with self.assertRaises(ValueError):
            physical_words(graph, [4])

    def test_early_capture_pools_the_same_receiver_delay(self):
        graph = {
            "inputs": [0, 1, 2],
            "input_bits": [0, 0, 1],
            "nodes": [
                {"id": 3, "level": 1},
                {"id": 4, "level": 1},
                {"id": 5, "level": 2},
            ],
            "outputs": [3, 5],
            "depth": 2,
        }
        row = {
            "graph": graph,
            "meta": {
                "source": {"period_ps": 200},
                "cycles": 1,
                "annotation": {"mode": "estimated"},
                "graph_sha256": "test",
            },
            "inputs": [25],
            "capture": [20],
            "rx": [(0, 1, 0, 115, 140), (1, 1, 0, 145, 170)],
            "data": np.array([[50, 95]] * 3 + [[80, 125]] * 2 + [[110, 155]])[
                :, None, :
            ],
            "clock": np.array([[20, 70]] * 3 + [[55, 90]] * 2 + [[80, 120]])[
                :, None, :
            ],
        }
        timing, _ = profile(row, source="test")
        self.assertEqual(timing["receiver_ps_by_bit"], [140, 170])
        self.assertEqual(timing["receiver_ps"], 170)

    def test_hold_a_whole_branch_out(self):
        fit, guess = split_models(
            [[1.0], [1.0], [1.0]], [[0.0], [10.0], [50.0]], ["a", "a", "b"]
        )
        self.assertEqual(guess[:, 0].tolist(), [50.0, 50.0, 5.0])
        self.assertAlmostEqual(fit["weights"][0, 0], 20.0)
        np.testing.assert_allclose(
            volts(charge(np.array([1.19, 1.62, 1.78]))), [1.19, 1.62, 1.78]
        )

    def test_spacing_moves_only_the_trailing_guard(self):
        old = load(HERE / "slow8000_fit.json")
        faster = spacing(old, 4600)
        self.assertEqual(faster["settings"]["period_ps"], 4600)
        self.assertEqual(old["settings"]["period_ps"], 8000)
        for before, after in zip(old["min_tx_ps"], faster["min_tx_ps"], strict=True):
            self.assertEqual(before[0], after[0])
            self.assertAlmostEqual(before[1] - after[1], 3400)
        with self.assertRaises(ValueError):
            spacing(load(HERE / "phase760_fit.json"), 850)

    @unittest.skipUnless(GRAPH.is_file(), "requires sibling execution graph")
    def test_cross_graph_has_no_stage_residuals(self):
        cfg = transfer(load(GRAPH), load(HERE / "slow8000_fit.json"), 6200)
        self.assertFalse(np.any(cfg["gate_shift_ps"]))
        self.assertNotIn("pool_shift_ps", cfg)
        self.assertEqual(cfg["verdict"], "different graph")
        np.testing.assert_array_equal(
            cfg["clock_shift_ps"][0], cfg["clock_shift_ps"][-1]
        )

    def test_logic_launch_pack_and_bubbles(self):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "logic.log"
            log.write_text("1 1 06 1 2 3 4\n2 0 0 0 0 0 0\n")
            self.assertEqual(
                logic_log(log), [(2 << 37 | 1 << 5 | 6, 3, True), (0, 0, False)]
            )
            log.write_text("1 0 00 f 0 0 0\n")
            with self.assertRaises(ValueError):
                logic_log(log)

    def test_physical_bubbles_are_zero(self):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "launch.log"
            log.write_text("1 1 0 1 ffffffff 1 4 rf rf\n2 0 0 0 0 0 0 - -\n")
            self.assertEqual(
                read_log(log),
                [((1 << 64) + (1 << 32), 0xFFFFFFFF, True), (0, 0, False)],
            )
            log.write_text("1 0 1 1 2 0 0 - -\n")
            with self.assertRaises(ValueError):
                read_log(log)

    def test_nominal_capture_can_coexist_with_launch_failure(self):
        calibration = {
            "settings": {"period_ps": 100, "cycles": 3},
            "launch": {"budget_ps": {"tx_pre": 20, "tx_post": 26}},
            "min_tx_ps": [[19, 40], [23, 27]],
            "budget_ps": {"setup": 12, "hold": 8},
            "observed": {"capture_clock_ps": [10, 15, 20]},
        }
        self.assertEqual(
            launch_margin(np.array([[1, 0, 0, 1]]), calibration)["0"],
            {"count": 1, "slack_ps": [-1, 14]},
        )
        actual = margins([(0, 1, 2, 236, 287)], calibration)
        self.assertEqual((actual["setup_ps"], actual["hold_ps"]), (11, 8))

    def test_three_active_waves_need_a_middle_pulse(self):
        g = {"inputs": [0], "outputs": [2]}
        x = np.array([[[25, 55]], [[120, 160]], [[210, 255]]]).repeat(4, axis=1)
        self.assertEqual(
            overlap(g, x, 100, [True] * 4)["2"]["simultaneously_active"], 2
        )
        x[1] += 25
        self.assertEqual(
            overlap(g, x, 100, [True] * 4)["2"]["simultaneously_active"], 0
        )
        self.assertNotIn("2", overlap(g, x, 100, [True, True, False, True]))
