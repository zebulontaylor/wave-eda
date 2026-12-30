"""Exercise aperture checks, next-wave overwrite and both data polarities."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay.routed import Circuit, Gate, GPURTL, LIB, Source
from replay.test_routed import example
from width import stress


def pipeline(delay):
    return Circuit({"launch/Q": Source("a", 4000, 10000, 10000)},
                   [Gate("buf/X", ("launch/Q",), 2, ((delay // 2, delay // 2),) * 2),
                    Gate("sink/D", ("buf/X",), 2, ((delay // 2, delay // 2),) * 2)],
                   {"sink/D": 4000})


def exercise(circuit, skew=0):
    words = [0, 1, 0, 1]
    inputs = stress._inputs(circuit, ["a"], words, 100000)
    return stress._replay(circuit, inputs, words, words, {"sink/D": [(2000, 1000)] * 2},
                          100, 2, skew)


class StressTests(unittest.TestCase):
    def test_opposite_strobe_shifts(self):
        point = dict(period_ps=100, short_ps=98, long_ps=102)
        roots = dict(launch=80000, capture=120000)
        profiles = dict(stress._profiles(point, 50000, 2, 0, 1, roots))
        self.assertNotIn("strobe_setup", dict(stress._profiles(point, 50000, 2, 0, 1, None)))
        setup, hold = profiles["strobe_setup"], profiles["strobe_hold"]
        self.assertEqual((setup.launch_shift_fs, setup.capture_shift_fs), (4000, -6000))
        self.assertEqual((hold.launch_shift_fs, hold.capture_shift_fs), (-4000, 6000))
        self.assertEqual((setup.capture_skew_ps, hold.capture_skew_ps), (-2, 2))
        circuit = pipeline(140000)
        shifted = stress._shift_clocks(circuit, hold.launch_shift_fs, hold.capture_shift_fs)
        self.assertEqual(exercise(shifted, hold.capture_skew_ps)["hold_min_fs"], 37000)

    def test_both_sides_of_capture(self):
        circuit = pipeline(140000)
        nominal = exercise(circuit)
        self.assertTrue(nominal["passed"])
        self.assertEqual((nominal["setup_min_fs"], nominal["hold_min_fs"]), (48000, 49000))
        setup = exercise(circuit, -49)
        self.assertEqual(setup["sample_errors"], 0)
        self.assertEqual(setup["setup_min_fs"], -1000)
        self.assertEqual(setup["first_aperture_error"]["launch"], 0)
        overwrite = exercise(circuit, 51)
        self.assertEqual(overwrite["sample_errors"], 3)
        wrong = overwrite["first_sample_error"]
        self.assertEqual((wrong["launch"], wrong["actual"], wrong["expected"]), (0, 1, 0))
        self.assertTrue(exercise(circuit, 50)["first_sample_error"]["collision"])

    def test_polarities_and_clock_insertion(self):
        circuit = pipeline(180000)
        slow = stress._derate(circuit, 50000, -50000)
        self.assertEqual(slow.sources["launch/Q"], Source("a", 4000, 10500, 9500))
        self.assertEqual(slow.nodes[0].delays, ((94500, 85500),) * 2)
        self.assertEqual(slow.receivers, circuit.receivers)
        self.assertTrue(exercise(circuit)["passed"])
        row = exercise(slow)
        self.assertEqual(row["setup_min_fs"], -1500)
        # The 90 ps high pulse at buf/X is shorter than the new 94.5 ps
        # propagation delay. Only the final rise reaches the sink.
        self.assertEqual(row["first_aperture_error"]["launch"], 3)
        self.assertEqual(row["cancellations"], 1)
        self.assertEqual(row["first_sample_error"]["launch"], 1)

    def test_mixed_fields(self):
        circuit = pipeline(100000)
        a = stress._derate(circuit, 50000, 50000, 7)
        self.assertEqual(a, stress._derate(circuit, 50000, 50000, 7))
        self.assertEqual(a.sources["launch/Q"].rise_fs, 9500)
        self.assertEqual(a.nodes[0].delays, ((52500, 52500),) * 2)

    @unittest.skipUnless((GPURTL / "sdf/sdf.py").is_file() and LIB.is_file(),
                         "requires GPURTL and SKY130HD")
    def test_gate_stream_and_aperture_digest(self):
        with TemporaryDirectory() as tmp:
            gate = Path(tmp)
            endpoints = [dict(name="capture/D:" + edge, setup_ps=1, hold_ps=-1)
                         for edge in ("rise", "fall")]
            timing = dict(uncertainty_ps=1, corners=[dict(name="tt_test", endpoints=endpoints)])
            vectors = b"0\n9\n3\n"
            hashes = {}
            for name, data in (("vectors.hex", vectors), ("tt.sdf", example().encode()),
                               ("timing.json", json.dumps(timing).encode())):
                (gate / name).write_bytes(data)
                hashes[name] = sha256(data).hexdigest()
            manifest = dict(top="xor_wave", words=3, seed=None, inputs=["a"],
                            launches=[f"launch{i}" for i in range(3)], captures=["capture"],
                            custom=dict(launch=[["a", 3]], capture=[["out", 1]],
                                        manifest_sha256="0" * 64, vectors_sha256=hashes["vectors.hex"]),
                            annotation=dict(tt=dict(sdf_sha256=hashes["tt.sdf"])), sha256=hashes)
            (gate / "manifest.json").write_text(json.dumps(manifest))
            point = dict(code=None, phase_ps=0, period_ps=36, short_ps=35, long_ps=37)
            table = dict(sha256=hashes, capture_cycles=2, scenarios=dict(tt=dict(point=point)))
            path = gate / "fixed.json"
            path.write_text(json.dumps(table))
            result = stress.screen(gate, path, skew_ps=0, samples=2)
            runs = result["corners"]["tt"]["runs"]
            self.assertEqual(runs["nominal"]["captures"], 3)
            self.assertEqual(runs["sample_1"]["field_seed"], 2)
            self.assertEqual(runs["setup"]["period_ps"], 35)
            self.assertEqual(runs["hold"]["period_ps"], 37)
            (gate / "timing.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "timing hash"):
                stress.screen(gate, path, skew_ps=0)
