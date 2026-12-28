import argparse
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from replay.aperture import inspect_wave, parse_ps


def fixture(period=64000, names=b"unused\0D\0"):
    # Two nets, two cycles. D rises at bin 63, falls at the boundary,
    # then rises at bin 2 of cycle 1. The first net never toggles.
    header = struct.pack("<8sIIIIQQ16sI", b"GPURTLQ\x01", 2, 2, 64, 3,
                         period, 2000, bytes(range(16)), len(names))
    return header + names + struct.pack("<4Q", 0, 1 << 63, 0, (1 << 64) - 4)


class ApertureTests(unittest.TestCase):
    def test_boundary_and_glitch(self):
        report = inspect_wave(fixture(), "D", 66000, 1000, 2000, "0")
        self.assertEqual(report["trace"], 3)
        sample, = report["samples"]
        self.assertFalse(sample["mismatch"])
        self.assertEqual([(e["cycle"], e["bin"], e["to"]) for e in sample["edges"]],
                         [(0, 63, 1), (1, 0, 0), (1, 2, 1)])
        self.assertTrue(all(e["in_window"] for e in sample["edges"]))

    def test_wrong_stable_bit(self):
        first, second = inspect_wave(fixture(), "D", 10000, 1000, 1000, "00")["samples"]
        self.assertFalse(first["mismatch"])
        self.assertTrue(second["mismatch"])
        self.assertEqual(second["edges"], [])
        self.assertEqual(second["at_ps"], 74)

    def test_half_bin_guard(self):
        # At 64.5 ps the nominal 65 ps transition is a possible hit.
        a, b = inspect_wave(fixture(), "D", 64499, 0, 0, "00", step=1)["samples"]
        self.assertEqual(a["edges"], [])
        self.assertEqual(b["edges"], [{"cycle": 0, "bin": 63, "to": 1, "in_window": False}])

    def test_fractional_bin_width(self):
        # The edge is at 65,000.984375 fs on the recorded grid.
        sample, = inspect_wave(fixture(64001), "D", 65000, 0, 0)["samples"]
        self.assertEqual(sample["value"], 0)
        self.assertFalse(sample["edges"][0]["in_window"])

    def test_reject_missing_history_or_tail(self):
        for at in [2000, 2500, 129500, 130000]:
            with self.subTest(at=at), self.assertRaises(ValueError):
                inspect_wave(fixture(), "D", at, 0, 0)

    def test_reject_malformed_or_ambiguous_input(self):
        data = fixture()
        for bad in [data[:8], data[:-1], data + b"x", b"a" + data[1:],
                    fixture(names=b"D\0D\0"), fixture(names=b"A\0D")]:
            with self.assertRaises(ValueError):
                inspect_wave(bad, "D", 10000, 0, 0)
        with self.assertRaises(ValueError):
            inspect_wave(data, "missing", 10000, 0, 0)
        with self.assertRaises(ValueError):
            inspect_wave(data, "D", 10000, 0, 0, "x")

    def test_exit_codes(self):
        script = Path(__file__).with_name("aperture.py")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "two.qwav"
            path.write_bytes(fixture())
            for at, expected, code in [(10, "0", 0), (10, "1", 1), (66, "0", 1), (2, "0", 2)]:
                result = subprocess.run(
                    [sys.executable, str(script), str(path), "--net", "D", "--expect", expected,
                     "--at-ps", str(at), "--setup-ps", "1", "--hold-ps", "1"],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                if code != 2:
                    self.assertTrue(json.loads(result.stdout)["diagnostic_only"])

    def test_ps_to_fs(self):
        self.assertEqual(parse_ps("15.001"), 15001)
        for value in ["-1", "1.0001", "NaN"]:
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_ps(value)


if __name__ == "__main__":
    unittest.main()
