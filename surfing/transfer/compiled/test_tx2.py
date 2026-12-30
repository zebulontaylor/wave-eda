"""Exercise the logical launch boundary and shared timing pins on CPU."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from surfing.transfer.compiled import HERE, LIBRARY, clock_rows, degrees, launch_groups
from surfing.transfer.compiled.samples import check, emit, physical_words
from surfing.transfer.compiled.screen import Screen
from surfing.compile_tx2.test_tx2 import bus
from surfing.lower.examples import dot


EDA = HERE.parents[2]


def read(path):
    return json.loads(path.read_bytes())


class Launch(unittest.TestCase):
    def assert_clocks(self, g, rows):
        deck = emit.design(g, rows)
        branches = emit.connectivity(deck["deck"])["branches"]
        groups = launch_groups(g)
        self.assertEqual(groups, deck["groups"])
        shared = {i: ids[0] for ids in groups for i in ids}
        seen = set()
        for i, k, level, branch, leaf, _ in clock_rows(g):
            pin = f"f{shared.get(i, i)}"
            self.assertEqual(branches[pin][0], f"p{k}_{level}_l{leaf}")
            self.assertEqual(branches[f"p{k}_{level}_l{leaf}i"][0], f"p{k}_{level}_b{branch}")
            seen.add(i)
        self.assertEqual(seen, set(range(len(g["inputs"]) + len(g["nodes"]))))

    def test_mixed_transmitters_and_raw_replay(self):
        g = bus([1, 2, 3, 4])
        rows = [(x, (x&1) | (x&2)*3 | (x&4)*14 | (x&8)*120) for x in range(16)]
        self.assert_clocks(g, rows)
        self.assertEqual(list(degrees(g).values()), [1]*20)
        model = Screen(g)
        report, data = model.evaluate(rows)
        self.assertEqual(report["topology"]["dual_transmitters"], 4)
        self.assertEqual(report["topology"]["transmitters"], 6)
        expected = [y for _, y in rows]
        packed = physical_words(g, list(range(16)))
        self.assertEqual(packed, expected)
        _, replay, *_ = model.replay(packed, "cpu")
        np.testing.assert_array_equal(data, replay)
        raw, *_ = model.replay([0, 2], "cpu")
        self.assertEqual(tuple(raw[1:3, 1]), (1, 0))
        with self.assertRaisesRegex(ValueError, "input width"):
            check(g, [(0, 0), (16, 0)])
        with self.assertRaisesRegex(ValueError, "reference"):
            model.evaluate([(0, 0), (2, 2)])
        with self.assertRaisesRegex(ValueError, "consecutive"):
            Screen(dict(g, input_bits=[0, 1, 0, *g["input_bits"][3:]]))

    def test_shared_clock_boundaries(self):
        for width in (31, 32, 33, 64, 65):
            g = bus([2]*width)
            self.assert_clocks(g, [(0, 0), (1, 3)])
            self.assertEqual(len({k for _, k, *_ in clock_rows(g)}), (width+31)//32)

    def test_shared_clock_retains_distinct_rail_loads(self):
        g = bus([2])
        rc = {f"{pin}{i}": {"cap_ff": 1 if i < 2 else 3}
              for pin in "nt" for i in range(4)}
        rc["n1"]["cap_ff"] = 7
        rc["p0_0_l0"] = {"cap_ff": 30}
        with TemporaryDirectory() as tmp, patch("surfing.compile_rc.predict", return_value={"rc": rc}):
            route = Path(tmp)
            (route/"graph.json").write_text(json.dumps(
                dict(lower_sha256="demo", topology="compiled", profile="folded")))
            m = Screen(g, route=route, lower_sha256="demo", estimated=True)
        np.testing.assert_array_equal(m.change, [[0, 0], [6, 0], [0, 0], [0, 0]])
        np.testing.assert_array_equal(m.clock[0], m.clock[1])
        _, pulses = m.evaluate([(0, 0), (1, 3), (0, 0)])
        self.assertGreater(pulses[1, 0, 0], pulses[0, 0, 0])
        self.assertEqual(pulses[1, 1, 0], pulses[0, 1, 0])

    def test_early_capture_fanout(self):
        g = bus([2])
        g["nodes"].extend([
            dict(id=4, op="sbuf", args=[3], level=2, invert=[False]),
            dict(id=5, op="sbuf", args=[4], level=3, invert=[False]),
        ])
        g.update(depth=3, outputs=[2, 3, 4, 5], output_invert=[False, True, True, True],
                 capture_lead=2, capture=list("abcd"))
        r, _ = Screen(g).evaluate([(0, 0), (1, 15), (0, 0)])
        self.assertEqual(r["topology"]["capture_levels"], [1, 1, 2, 3])
        self.assertEqual([degrees(g)[i] for i in range(6)], [1, 1, 1, 2, 2, 1])
        with self.assertRaises(ValueError):
            Screen(dict(g, capture_lead=1))


class Evidence(unittest.TestCase):
    def setUp(self):
        self.result = read(HERE / "tx2.json")
        base = EDA.parent/"wave-physical/surfing/compile_tx2/evidence"
        self.measured = read(base/"tt720_holdout.json")
        self.training = read(base/"tt720.json")

    def test_archived_bursts(self):
        self.assertEqual(sha256(LIBRARY.read_bytes()).hexdigest(), self.result["library_sha256"])
        for key, value in self.result["measured"].items():
            self.assertEqual(value, self.measured[key])
        self.assertTrue(set(self.training["source"]["words"]).isdisjoint(self.measured["source"]["words"]))
        self.assertEqual(self.result["local"]["forecast"]["training_sha256"], self.training["samples_sha256"])
        for bank, n in (("launch", 384), ("receiver", 60)):
            first, second = [self.result[key]["errors_ps"][bank] for key in ("pooled", "local")]
            for edge in ("rise", "fall"):
                self.assertEqual(first[edge][0], n)
                self.assertLess(second[edge][1], first[edge][1])

    @unittest.skipUnless(shutil.which("yosys"), "Yosys needed to regenerate graphs")
    def test_generated_dot_and_tile(self):
        with TemporaryDirectory() as tmp:
            for top in ("dot4", "tiled"):
                rtl = ["../wave-array/rtl/dot4.sv"]
                if top == "tiled":
                    rtl.append("../wave-array/rtl/tiled.sv")
                subprocess.run([sys.executable, "-B", "-m", "surfing.lower", f"frontend/{top}.json",
                                *rtl, "--mapper", "auto", "--scheduler", "auto", "--duplicate",
                                "--capture-lead", "2", "--out", tmp], cwd=EDA, check=True, stdout=subprocess.PIPE)
                g = read(Path(tmp)/f"{top}_wave.json")
                if top == "dot4":
                    m = self.measured
                    rows = list(zip(m["source"]["words"], m["expected"], strict=True))
                    r, _ = Screen(g).evaluate(rows, m["read_ps"])
                    self.assertEqual(r, self.result["pooled"]["forecast"])
                    continue
                words = [0, 2**64-1, 0x123456789abcdef0, 0x8421736512fe99ee]
                rows = []
                for w in words:
                    lane = lambda i: (w >> (16*i)) & 65535
                    total = sum(dot(lane(i) | lane(2+j)<<16) << (10*(2*i+j))
                                for i in range(2) for j in range(2))
                    rows.append((w, total))
                report, data = Screen(g).evaluate(rows)
                self.assertEqual(data.shape, (1224, len(words), 2))
                self.assertEqual(report["topology"]["logical_bits"], 64)
                self.assertEqual(report["topology"]["dual_transmitters"], 128)
                self.assertEqual(set(report["topology"]["capture_levels"]), {9, 10, 11})
