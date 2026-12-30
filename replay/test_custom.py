"""Pack custom banks and check the raw-clock bridge independently of CAE."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from replay import cases, continuous, raw
from replay.routed import Circuit, Source


class CustomTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.path = root / "manifest.json"
        self.words = root / "vectors.hex"
        self.stimulus = root / "stimulus.log"
        self.manifest = dict(
            top="custom_wave", inputs=["a", "b"], launches=["p", "q", "r"], captures=["x", "y", "z"],
            seed=None, words=2, custom=dict(launch=[["a", 2], ["b", 1]], capture=[["u", 1], ["v", 2]],
                                          manifest_sha256="a"*64, vectors_sha256="b"*64))
        self.circuit = Circuit({name + "/Q": Source(port, 10, 0, 0)
                                for name, port in zip("pqr", ("a[0]", "a[1]", "b"))},
                               [], {name + "/D": 20 for name in "xyz"})
        self.write(b"15\n2a\n")

    def write(self, data):
        self.words.write_bytes(data)
        self.manifest["sha256"] = {"vectors.hex": sha256(data).hexdigest()}
        self.path.write_text(json.dumps(self.manifest))

    def test_mixed_width_banks(self):
        self.stimulus.write_text("W 1000 0 5 2\nW 50501020 1 2 5\n")
        trial = cases.arithmetic(self.circuit, self.path, self.stimulus, 1000, 2)
        self.assertEqual(trial.inputs["r/Q"], [(50001010, 1), (51001010, 0)])
        self.assertEqual(trial.inputs["q/Q"], [(50001010, 0), (51001010, 1)])
        self.assertEqual(trial.captures["z/D"], [(52001020, 0, 0), (53001020, 1, 1)])
        self.assertEqual(cases.arithmetic(self.circuit, self.path, None, 1000, 2), trial)
        self.stimulus.write_text("W 1000 0 5 2\nW 50501020 1 2 4\n")
        with self.assertRaisesRegex(ValueError, "result at launch 1"):
            cases.arithmetic(self.circuit, self.path, self.stimulus, 1000, 2)

    def test_packed_file_is_canonical_and_hashed(self):
        self.words.write_bytes(b"15\n29\n")
        with self.assertRaisesRegex(ValueError, "hash"):
            cases.arithmetic(self.circuit, self.path, None, 1000, 2)
        for data in (b"15\n", b"15\n2a", b"15\n6a\n", b"15\n2A\n", b"15\nxx\n"):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "vectors.hex"):
                self.write(data)
                cases.arithmetic(self.circuit, self.path, None, 1000, 2)

    def test_custom_limits_and_order(self):
        design = self.manifest["custom"]
        for launch in ([], [["a", True]], [["a", 0]], [["a", 64], ["b", 1]],
                       [["a", 1], ["a", 1]], [["a", 1], ["b", 2]]):
            with self.subTest(bank=launch), self.assertRaises(ValueError):
                cases.interface(self.circuit, dict(self.manifest, custom=dict(design, launch=launch)))
        data = b"0123456789abcdeffedcba9876543210\n"
        self.manifest["words"] = 1
        self.write(data)
        self.assertEqual(cases._custom_stream(self.path, self.manifest, 64, 64),
                         ([0xfedcba9876543210], [0x0123456789abcdef]))


class RawClockTests(unittest.TestCase):
    def decode(self, reload=True, replace=None):
        # Launch insertion exceeds the half period. An immediate word-zero
        # drive at unlock would reach the final pre-idle edge.
        circuit = Circuit({"a": Source("a", 2600, 0, 0)}, [], {"D": 2600})
        samples = [(312600 + i*5000, i, i % 2) for i in range(4)]
        launches = [(302600 + i*5000, i % 2) for i in range(4)]
        case = cases.Case({"a": launches.copy()}, {"D": samples}, 332100)
        rows = ["RAW 5000 1 1 x x x", "RAW 7500 0 1 0 1 0"]
        for epoch, start in enumerate((300000, 500000), 1):
            rows.append(f"REQUEST {start-15000} 1 5")
            for i in range(-2, 7):
                rise = start + i*5000
                enable, valid = int(0 <= i < 4), int(i >= 3)
                for level, t in ((1, rise), (0, rise+2500)):
                    rows.append(f"RAW {t} {level} 0 {enable} {int(i < 0)} {valid}")
                    if i >= 0:
                        rows.append(f"CLK {t} {level} {enable}")
                if valid:
                    rows.append(f"READ {rise+2600} {epoch} {i-3} {(i-3)%2:x}")
            if epoch == 1:
                rows.append("UNLOCK 332500")
                if reload:
                    rows.append("RELOAD 350000")
        if replace:
            rows[rows.index(replace[0])] = replace[1]
        clocks = continuous.add_restart(circuit, case, rows, 300000, 5)
        return raw.decode(circuit, case, rows, 5, clocks), case

    def test_clock_reaches_leaf_after_unlock(self):
        immediate, case = self.decode(False)
        self.assertEqual(case.inputs["a"][0], (7600, 0))
        self.assertEqual(case.inputs["a"][4], (332600, 0))
        self.assertEqual(immediate.in_flight, [dict(pin="a", arrival_fs=332500, launch_fs=332600)])
        delayed, case = self.decode()
        self.assertEqual(case.inputs["a"][4], (492600, 0))
        self.assertFalse(delayed.in_flight)

    def test_reads_on_local_clock(self):
        raw_run, case = self.decode()
        output = [(start+2600+i*5000, i % 2) for start in (310000, 510000) for i in range(4)]
        report = raw_run.compare(case, [output])
        self.assertEqual((report["read_errors"], report["read_words"]), (0, 8))
        output[2] = (output[2][0], 1)
        self.assertEqual(raw_run.compare(case, [output])["first_read_error"]["read"], 2)
        for row, new in (("READ 317600 1 0 0", "READ 317601 1 0 0"),
                         ("RAW 315000 1 0 1 0 1", "RAW 315000 1 0 1 0 0"),
                         ("RELOAD 350000", "RELOAD 332600")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.decode(replace=(row, new))
