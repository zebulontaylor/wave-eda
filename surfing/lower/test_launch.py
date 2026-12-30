"""Check the launch pass against settled truth tables and exact physical invariants."""

from collections import Counter
from copy import deepcopy
from random import Random
import unittest

from . import Netlist, Rail
from .launch import candidates, check_duplication, duplicate, sites
from .schedule import scheduler
from .test_schedule import partial_products, ports


def evaluate(g, word):
    bits = [(word >> i) & 1 for i in g.get("input_bits", g["inputs"])]

    def values(pins, masks):
        return [bits[i] ^ swap for i, swap in zip(pins, masks, strict=True)]

    for n in g["nodes"]:
        a = values(n["args"], n["invert"])
        bits.append({"sand": all(a), "sxor": sum(a) % 2, "sxor3": sum(a) % 2,
                     "smaj": sum(a) >= 2, "sbuf": a[0]}[n["op"]])
    return values(g["outputs"], g["output_invert"])


class Launch(unittest.TestCase):
    def test_inactive_capture_lead_is_one_physical_candidate(self):
        graph = scheduler(*partial_products(5))
        strict = duplicate(graph)
        self.assertEqual(strict["depth"], 1)
        for lead in (1, 2):
            self.assertEqual(duplicate(graph, capture_lead=lead), strict)

    def test_single_and_double_transmitters(self):
        for width in range(2, 9):
            g = scheduler(*partial_products(width))
            snapshot = deepcopy(g)
            after = duplicate(g)
            check_duplication(g, after)
            self.assertEqual(g, snapshot)
            self.assertEqual(duplicate(g), after)
            self.assertEqual(after["depth"], 1)
            self.assertEqual(len(after["nodes"]), width**2)
            count = (width+1)//2
            self.assertEqual(Counter(after.get("input_bits", after["inputs"])),
                             dict.fromkeys(g["inputs"], count))
            self.assertLessEqual(sites(after), sites(g))

    def test_inverted_relay_and_private_tails(self):
        region = ports(2, 3)
        gates = {2: ("sand", [Rail(0), Rail(1)]), 3: ("sxor", [Rail(0), Rail(2)]),
                 4: ("sxor", [Rail(3), Rail(2)])}
        graph = scheduler(region, Netlist(gates, [Rail(4), Rail(3), Rail(0)]))
        tail = graph["outputs"][2]-2
        self.assertEqual(graph["nodes"][tail]["op"], "sbuf")
        graph["nodes"][tail]["invert"][0] = True
        for lead in (0, 1, 2):
            after = duplicate(graph, capture_lead=lead)
            check_duplication(graph, after)
            for word in range(4):
                self.assertEqual(evaluate(graph, word), evaluate(after, word))
            self.assertEqual(after.get("capture_lead", 0), lead)
            levels = {n["id"]: n["level"] for n in after["nodes"]}
            self.assertLessEqual(after["depth"]-min(levels[i] for i in after["outputs"]), lead)

    def test_random_reconvergence_and_signs(self):
        rng = Random(143)
        for _ in range(20):
            gates = {}
            for i in range(3, 15):
                op = rng.choice(["sxor", "sxor3", "sand", "smaj"])
                ids = [i-1, rng.randrange(3)] + ([rng.randrange(i)] if op in ("sxor3", "smaj") else [])
                gates[i] = op, [Rail(j, bool(rng.getrandbits(1))) for j in ids]
            net = Netlist(gates, [Rail(14), Rail(4), Rail(0), ~Rail(1)])
            graph = scheduler(ports(3, 4), net)
            for g in [*candidates(graph), duplicate(graph, capture_lead=2)]:
                check_duplication(graph, g)
                for word in range(8):
                    self.assertEqual(evaluate(graph, word), evaluate(g, word))

    def test_invalid_variants(self):
        g = scheduler(*partial_products(5))
        for limit in (-1, 3, True, 1.0):
            with self.assertRaises(ValueError):
                duplicate(g, capture_lead=limit)
        a = duplicate(g)
        with self.assertRaises(ValueError):
            duplicate(a)
        for invalid in (a["input_bits"][1:], list(reversed(a["input_bits"])),
                        [0]+a["input_bits"][:-1], [False]+a["input_bits"][1:]):
            with self.assertRaises(ValueError):
                check_duplication(g, dict(a, input_bits=invalid))
        for key in ("launch", "capture", "outputs"):
            with self.assertRaises(ValueError):
                check_duplication(g, dict(a, **{key: list(reversed(a[key]))}))
        for key in ("op", "invert"):
            changed = deepcopy(a)
            changed["nodes"][0][key] = "sxor" if key == "op" else [True, False]
            with self.assertRaisesRegex(ValueError, "Boolean graph"):
                check_duplication(g, changed)

    def test_capture_only_fanout_and_scale(self):
        g = scheduler(ports(1, 513), Netlist({}, [Rail(0, bool(i%2)) for i in range(513)]))
        a = duplicate(g, capture_lead=2)
        check_duplication(g, a)
        self.assertEqual(evaluate(g, 0), evaluate(a, 0))
        g = scheduler(*partial_products(32))
        a = duplicate(g)
        check_duplication(g, a)
        self.assertEqual(len(a["inputs"]), 4*len(g["inputs"]))
        self.assertEqual(a["depth"], g["depth"]-2)
        self.assertLess(sites(a), sites(g))
        self.assertIs(duplicate(g, score=lambda c: len(c["inputs"])), g)


if __name__ == "__main__":
    unittest.main()
