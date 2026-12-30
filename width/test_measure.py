"""Check wave widths and capture alignment with small independent delay graphs."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay.routed import Circuit, Gate, GPURTL, LIB, Source
from replay.test_routed import example
from width import measure, screen


def xor(delay=5):
    return Circuit({"a": Source("a", 0, 10, 20), "b": Source("b", 5, 40, 30)},
                   [Gate("x", ("a", "b"), 6, ((delay, 3),) * 8),
                    Gate("D", ("x",), 2, ((2, 2),) * 2)], {"D": 8})


class WidthTests(unittest.TestCase):
    def test_glitches_and_distinct_pairs(self):
        result = measure(xor(), ["a", "b"], [0, 3, 0, 3, 3], expected=[0] * 5)
        self.assertEqual([r["width_fs"] for r in result["launches"]], [33, 13, 33, 0])
        self.assertEqual(result["glitches"], 6)
        self.assertEqual(result["quiet_launches"], 1)
        self.assertEqual([r["launch"] for r in result["witnesses"]], [1, 2])
        self.assertEqual(result["earliest"]["first_fs"], 17)
        self.assertEqual(result["latest"]["last_fs"], 50)
        self.assertEqual(result["internal"][0]["pin"], "x")
        self.assertEqual(result["bound_width_fs"], 37)

    def test_filtered_pulse_and_quiet_results(self):
        result = measure(xor(36), ["a", "b"], [0, 3, 0])
        self.assertEqual(result["transitions"], 0)
        self.assertEqual(result["witnesses"], [])
        self.assertIsNone(result["earliest"])
        self.assertIsNone(result["latest"])
        self.assertEqual(result["pooled_width_fs"], 0)

    def test_pooled_extremes_and_capture_edges(self):
        result = measure(xor(), ["a", "b"], [0, 1, 3], period_fs=20)
        self.assertEqual(result["observed_width_fs"], 0)
        self.assertEqual(result["pooled_width_fs"], 33)
        self.assertEqual(result["earliest"]["launch"], 1)
        self.assertEqual(result["latest"]["launch"], 2)
        gaps = result["isolated_gaps"]
        self.assertEqual(gaps["before_capture"], dict(gap_fs=-2, pin="D", launch=2))
        self.assertEqual(gaps["after_prior_capture"], dict(gap_fs=-11, pin="D", launch=1))
        self.assertEqual(gaps["internal_gap_fs"], -13)
        self.assertGreater(result["continuous"]["sample_errors"], 0)

    def test_previous_state_and_equal_time_collision(self):
        circuit = Circuit({"Q": Source("a", 0, 20, 10)},
                          [Gate("D", ("Q",), 2, ((2, 2),) * 2)], {"D": 4})
        result = measure(circuit, ["a"], [0], previous=1, capture_cycles=1, period_fs=8)
        self.assertEqual(result["witnesses"][0]["launch"], 0)
        error = result["continuous"]["first_sample_error"]
        self.assertEqual((error["time_fs"], error["actual"], error["collision"]), (12, 1, True))
        result = measure(circuit, ["a"], [0], previous=1, capture_cycles=1, period_fs=9)
        self.assertEqual(result["continuous"]["sample_errors"], 0)

    def test_many_edges_in_one_wave(self):
        # A single launch reaches nine XOR inputs through different delays.
        nodes = [Gate(f"p{i}", ("a",), 2, ((2 * i, 2 * i),) * 2) for i in range(9)]
        prev = "p0"
        for i in range(1, 9):
            nodes.append(Gate(f"x{i}", (prev, f"p{i}"), 6, ((0, 0),) * 8))
            prev = f"x{i}"
        circuit = Circuit({"a": Source("a", 0, 0, 0)}, nodes, {prev: 0})
        result = measure(circuit, ["a"], [0, 1], expected=[0, 1])
        self.assertEqual(result["transitions"], 9)
        self.assertEqual(result["glitches"], 8)
        self.assertEqual(result["observed_width_fs"], 16)

    def test_invalid_stimulus_and_reference(self):
        for words in ([0], [0, 4], [0, -1]):
            with self.assertRaises(ValueError):
                measure(xor(), ["a", "b"], words)
        with self.assertRaisesRegex(ValueError, "Incorrect settled output at launch 0"):
            measure(xor(), ["a", "b"], [0, 3], expected=[1, 0])

    @unittest.skipUnless((GPURTL / "sdf/sdf.py").is_file() and LIB.is_file(),
                         "requires GPURTL and SKY130HD")
    def test_gate_export_and_hash(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            sdf = example().encode()
            vectors = b"0\n9\n3\n"
            manifest = dict(top="xor_wave", words=3, seed=None, inputs=["a"],
                            launches=[f"launch{i}" for i in range(3)], captures=["capture"],
                            custom=dict(launch=[["a", 3]], capture=[["out", 1]],
                                        manifest_sha256="0" * 64, vectors_sha256="0" * 64),
                            annotation=dict(tt=dict(sdf_sha256=sha256(sdf).hexdigest())),
                            sha256={"vectors.hex": sha256(vectors).hexdigest()})
            (path / "manifest.json").write_text(json.dumps(manifest))
            (path / "vectors.hex").write_bytes(vectors)
            (path / "tt.sdf").write_bytes(sdf)
            result = screen(path, explore=1)["corners"]["tt"]
            self.assertEqual(result["transitions"], 2)
            self.assertTrue(result["search"]["exhaustive"])
            (path / "tt.sdf").write_bytes(sdf + b"\n")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                screen(path)
