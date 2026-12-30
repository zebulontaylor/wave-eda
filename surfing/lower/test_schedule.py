"""Independent small scheduling oracle, structural stress and RTL miters."""

from collections import Counter, defaultdict
from itertools import product
from pathlib import Path
from random import Random
import shutil
from types import SimpleNamespace
import unittest

from . import Netlist, Rail, Region, map_region
from .pipeline import build
from .examples import BURSTS
from .prove import validate
from .schedule import scheduler


def ports(n, m):
    return SimpleNamespace(manifest={"top": "network"}, launch=[f"a{i}" for i in range(n)],
                           capture=[f"y{i}" for i in range(m)])


def oracle(n, net):
    """Enumerate increasing levels and count actual pairs per level, without weights."""
    stop = n + len(net.gates)
    users = defaultdict(list)
    for i, (_, refs) in net.gates.items():
        for ref in refs:
            users[ref.wire].append(i)
    for ref in net.outputs:
        users[ref.wire].append(stop)
    for depth in range(1, 10):
        best = None
        for allocation in product(range(1, depth+1), repeat=len(net.gates)):
            levels = [0]*n + list(allocation) + [depth+1]
            total = 0
            for i, sinks in users.items():
                if any(levels[j] <= levels[i] for j in sinks):
                    break
                demand = Counter(levels[j] for j in sinks)
                for l in range(depth+1, levels[i]+1, -1):
                    repeat = (demand[l]+1)//2
                    total += repeat
                    demand[l-1] += repeat
                if demand[levels[i]+1] > 2:
                    break
            else:
                best = total if best is None else min(best, total)
        if best is not None:
            return depth, best
    raise AssertionError("small fixture unexpectedly exceeds nine stages")


def ripple(width):
    """Generate a chain with many differently delayed taps sharing one control."""
    control = Rail(width)
    value = Rail(0)
    gates = {}
    for i in range(1, width):
        wire = width + i
        gates[wire] = "smaj", [value, Rail(i), control]
        value = Rail(wire)
    return ports(width+1, 1), Netlist(gates, [value])


def partial_products(width):
    """An unsigned product before the reduction tree, one capture per bit pair."""
    gates = {2*width + i*width + j: ("sand", [Rail(i), Rail(width+j)])
             for i in range(width) for j in range(width)}
    return ports(2*width, len(gates)), Netlist(gates, [Rail(i) for i in gates])


class Schedule(unittest.TestCase):
    def test_oracle(self):
        random = Random(211)
        for _ in range(24):
            gates = {}
            for i in range(2, 6):
                second = 0 if i == 2 else random.randrange(i)
                gates[i] = "sand", [Rail(i-1), Rail(second)]
            taps = [Rail(5)] + [Rail(random.randrange(6)) for _ in range(3)]
            net = Netlist(gates, taps)
            r = ports(2, len(taps))
            g = scheduler(r, net)
            validate(g, r)
            self.assertEqual((g["depth"], len(g["nodes"])-len(gates)), oracle(2, net))

    def test_alias_polarity_and_dead_logic(self):
        net = Netlist({2: ("sbuf", [~Rail(0)]),
                       3: ("smaj", [Rail(0), Rail(1), Rail(2)]),
                       4: ("sxor", [Rail(2), ~Rail(1)]),
                       5: ("sbuf", [~Rail(4)])}, [Rail(5), ~Rail(5), Rail(5), Rail(5)])
        r = ports(2, 4)
        g = scheduler(r, net)
        validate(g, r)
        self.assertEqual([n["op"] for n in g["nodes"]], ["sxor", "sbuf", "sbuf"])
        self.assertEqual(g["nodes"][0]["invert"], [True, True])
        self.assertEqual(g["output_invert"], [True, False, True, True])
        self.assertEqual(g, scheduler(r, net))
        with self.assertRaisesRegex(ValueError, "no load"):
            scheduler(ports(2, 1), Netlist({}, [Rail(1)]))

    def test_fanout_to_many_outputs(self):
        for n in (1, 2, 3, 4, 5, 7, 8, 513, 4097):
            r = ports(1, n)
            g = scheduler(r, Netlist({}, [Rail(0, bool(i & 1)) for i in range(n)]))
            validate(g, r)
            self.assertEqual(g["depth"], max(1, (n-1).bit_length()-1))
            self.assertEqual(len(g["nodes"]), sum((n-1)//(1<<i)+1
                                                  for i in range(1, g["depth"]+1)))

    def test_paired_consumers(self):
        shared = [Rail(0), Rail(1), Rail(2)]
        gates = {3: ("sand", shared[:2]), 4: ("smaj", shared), 5: ("sxor3", shared),
                 6: ("sxor", shared[:2])}
        r = ports(3, 4)
        g = scheduler(r, Netlist(gates, [Rail(i) for i in gates]))
        validate(g, r)
        pair = [n for n in g["nodes"] if n["op"] in ("smaj", "sxor3")]
        self.assertEqual(pair[0]["args"], pair[1]["args"])

    def test_long_chain(self):
        # Keep the launch bank small. A deep chain with fresh inputs at
        # each level would require a quadratic number of real delay cells.
        n = 2048
        gates = {i: ("sand", [Rail(i-1), Rail(0)]) for i in range(2, n+2)}
        r = ports(2, 1)
        g = scheduler(r, Netlist(gates, [Rail(n+1)]))
        validate(g, r)
        self.assertLess(len(g["nodes"]), 3*n)

    def test_shared_control(self):
        r, net = ripple(48)
        g = scheduler(r, net)
        validate(g, r)
        self.assertLessEqual(len(g["nodes"]), len(map_region(r, mapper=lambda _: net)["nodes"]))

    def test_dense_partial_products(self):
        for width in (8, 64):
            r, net = partial_products(width)
            g = scheduler(r, net)
            validate(g, r)
            # All input trees are full. Every input requires width-2
            # relays, and no AND output needs a delay cell.
            self.assertEqual(g["depth"], width.bit_length()-1)
            self.assertEqual(len(g["nodes"]), width**2 + 2*width*(width-2))

    @unittest.skipUnless(shutil.which("yosys"), "Yosys required for settled-rail proof")
    def test_rtl(self):
        here = Path(__file__).resolve().parent
        eda = here.parents[1]
        for top in BURSTS:
            stem = top.removesuffix("_wave")
            folder = here if stem == "add8" else eda/"frontend"
            rtl = here if stem == "add8" else eda.parent/"wave-array/rtl"
            r = Region.read(folder/f"{stem}.json", [rtl/f"{stem}.sv"])
            for opt in (False, True):
                with self.subTest(top=top, optimize=opt):
                    control = map_region(r, optimize=opt)
                    g, method = build(r, scheduler="relay", optimize=opt)
                    self.assertEqual(method, "RTL SAT")
                    self.assertLessEqual(g["depth"], control["depth"])
                    self.assertLessEqual(len(g["nodes"]), len(control["nodes"]))


if __name__ == "__main__":
    unittest.main()
