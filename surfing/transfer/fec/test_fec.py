"""Check launch history, wrong capture indices, aliases and archived evidence."""

import unittest
from unittest.mock import patch

import numpy as np
import torch

from ..backannotate.generic import transfer
from ..compiled.samples import emit, graph_hash
from ..predict import load
from . import HERE, PHYSICAL, REFERENCE, fingerprint
from .coupled import forecast
from .plan import screen
from .stream import compare, replay


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.threads = torch.get_num_threads()
        torch.set_num_threads(1)
        case = PHYSICAL / "fec4_wave"
        cls.graph = load(case / "graph.json")
        cls.train = emit.vectors(case / "train.hex")
        cls.held = emit.vectors(case / "holdout.hex")
        cls.fit = load(HERE / "estimated4/fit.json")

    @classmethod
    def tearDownClass(cls):
        torch.set_num_threads(cls.threads)

    def test_carry_across_chunks(self):
        # End a chunk with an invalid slot and a repeated word. Use a
        # single-word tail chunk to exercise both interlaunch comparisons.
        rows = self.train + [self.train[-1]] + self.held + [self.held[1]] * 4
        stream = [(x, y, i not in (7, 8)) for i, (x, y) in enumerate(rows)]
        single, _ = replay(self.graph, self.fit, stream)
        tiled, _ = replay(self.graph, self.fit, stream, chunk=4)
        self.assertEqual(single, tiled)
        self.assertEqual(tiled["payload_slots"], 19)
        self.assertEqual(tiled["driver_pulses"], 132 * 21)
        overlap = tiled["stress"]["0"]["occupancy"]
        self.assertEqual(overlap["all"]["windows_2"], 20)
        self.assertEqual(overlap["payload"]["windows_2"], 17)
        self.assertEqual(overlap["payload"]["windows_3"], 15)

    def test_identical_slots_are_real_pulses(self):
        report, _ = replay(self.graph, self.fit, [(0, 0, True)] * 5, chunk=3)
        self.assertEqual(report["identical_neighbors"], 4)
        self.assertEqual(report["driver_pulses"], 132 * 5)
        self.assertEqual(report["stress"]["0"]["d_transitions"], 0)
        self.assertNotIn("capture", report["stress"]["0"])

    def test_guard_decisions(self):
        g = self.graph
        ref = load(REFERENCE)
        stream = [(x, y, True) for x, y in self.train + self.held]
        planned = screen(g, stream, ref, 720)
        report, _ = replay(g, transfer(g, ref, 720), stream, chunk=4)
        for stress, result in report["stress"].items():
            for k, test in result["capture"].items():
                self.assertEqual(
                    test["setup_ps"],
                    planned["stress"][stress]["capture"][k]["setup_ps"],
                )
                self.assertEqual(
                    test["hold_ps"], planned["stress"][stress]["capture"][k]["hold_ps"]
                )
        self.assertLess(report["stress"]["0"]["capture"]["1"]["setup_ps"], 0)
        self.assertLess(report["stress"]["0"]["capture"]["3"]["hold_ps"], 0)

    def test_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "overlapping"):
            forecast(self.graph, self.fit, self.train, self.train, 3)
        with self.assertRaisesRegex(ValueError, "drain"):
            forecast(self.graph, self.fit, self.train, self.held, 1)
        with self.assertRaisesRegex(ValueError, "wrong kernel"):
            replay(self.graph, self.fit, [(0, 1, True)] * 3)
        with patch("torch.cuda.is_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                replay(self.graph, self.fit, [(0, 0, True)] * 3, cuda=True)

    def test_gpu_disagreement(self):
        bits = np.zeros((1, 2), dtype=int)
        x = np.array([[[120.1, 215.6], [136.3, 258.2]]])
        with self.assertRaisesRegex(ValueError, "polarity"):
            compare(bits, 1 - bits, x, x)
        with self.assertRaisesRegex(ValueError, "CUDA mismatch"):
            compare(bits, bits, x, x + 1e-5)

    def test_disjoint_forecast(self):
        prediction = forecast(self.graph, self.fit, self.train, self.held, 3)
        frozen = load(HERE / "estimated4/forecast.json")
        self.assertEqual(prediction, frozen["forecast"])
        self.assertEqual(frozen["holdout_sha256"], fingerprint(self.held))
        self.assertEqual(self.fit["settings"]["graph_sha256"], graph_hash(self.graph))

    def test_frozen_models(self):
        plan = load(HERE / "plan.json")
        self.assertEqual(plan["reference_sha256"], fingerprint(load(REFERENCE)))
        self.assertEqual(plan["k2_test_ps"], 950)
        self.assertIsNone(load(HERE / "event720.json")["event_model"])
        for file in ("event950", "chien950", "tail950"):
            data = load(HERE / f"{file}.json")
            used = data.get("probe_plan", plan)
            self.assertEqual(data["plan_sha256"], fingerprint(used))
            self.assertEqual(data["event_model"]["graph_sha256"], used["graph_sha256"])
            if "probe_plan" in data:
                self.assertEqual(used["syndrome_plan_sha256"], fingerprint(plan))

    def test_archived_streams(self):
        for name in (
            "full",
            "full4",
            "full8",
            "annex720",
            "annex750",
            "annex850",
            "annex950",
            "annex1506",
        ):
            row = load(HERE / f"{name}.json")
            self.assertLess(row["cuda_max_error_ps"], 1e-7)
            self.assertEqual(
                row["edges_fs_sha256"]["cpu"], row["edges_fs_sha256"]["cuda"]
            )
            self.assertEqual(row["slots"], 272 if name.startswith("annex") else 12438)
            self.assertEqual(
                row["payload_slots"], 272 if name.startswith("annex") else 1700
            )
        row = load(HERE / "full.json")
        self.assertEqual(row["driver_pulses"], (7031 + 132) * 12438)
        self.assertEqual(row["output_bit_checks"], 300 * 12438)
        self.assertFalse(any(row["stress"]["0.05"]["nonpositive"].values()))
        self.assertLess(
            load(HERE / "annex720.json")["stress"]["0"]["capture"]["2"]["setup_ps"], 0
        )
        self.assertLess(
            load(HERE / "annex1506.json")["stress"]["0"]["capture"]["2"]["hold_ps"], 0
        )
