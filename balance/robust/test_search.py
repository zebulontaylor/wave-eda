"""Receiver replacements under bounded early and late variation."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from balance.graph import Arc, EDGES, Graph
from balance.physical import CORNERS, PREFIX
from balance.robust.search import (
    Arrival, clock_floor, choose, margins, plan_chains, separate, snapshot,
)
from variation.bounds import available


def small_tile(name):
    launches, inputs, guards, endpoints = {}, {}, {}, {}
    for copy in ("d00", "d01", "d10", "d11"):
        source = copy + "_src/Q"
        gate = copy + "_gate/X"
        receiver = copy + "_reg/D"
        guards[gate] = 20
        for e in EDGES:
            launches[source, e] = (1200, 1200) if copy != "d11" else (1040, 1040)
            inputs[gate, e] = [Arc((source, e), copy + "_gate/A", 50, 50)]
            inputs[receiver, e] = [Arc((gate, e), receiver, 0, 0)]
            endpoints[receiver, e] = 100, 10, 10
    return Graph(name, launches, inputs, guards, endpoints, 20)


class SearchTests(unittest.TestCase):
    def test_pending_output_fails_before_receiver(self):
        budget = {k: v / 1000 for k, v in available(1000, 2).items()}
        pair = (Arrival(580, 1220, 0, 0, 0),) * 2
        result = margins(("dlygate4sd3_1",), 0, pair, budget, 20, 20)
        self.assertGreater(result["hold"], 0)
        self.assertGreater(result["setup"], 0)
        self.assertGreater(result["internal"], 0)
        self.assertLess(result["directional"], 0)
        self.assertAlmostEqual(result["directional"], 954 - 1765 * 1.05 + 580 * .95)

    def test_cost_after_reserve(self):
        low = (("buf_1",), [dict(hold=10, directional=10)])
        high = (("dlygate4sd3_1",), [dict(hold=60, directional=30)])
        self.assertEqual(choose([1000], 5, [low, high]), low)
        self.assertEqual(choose([1000], 10, [low, high]), high)

    def test_original_driver_and_shared_branch(self):
        endpoint = "d00_reg/D"
        old = small_tile("tt").edited([(endpoint, 2, dict.fromkeys(EDGES, 60))])
        plan = dict(edits=[dict(sink=endpoint, count=2, cell=PREFIX + "buf_1")])
        keep, removed = separate(plan, {endpoint})
        self.assertEqual(keep, [])
        start = snapshot(old, removed, 95, 15)
        self.assertEqual(start[endpoint, "rise"], Arrival(1170, 1170, 5, 10, 10))
        plan["edits"][0]["also"] = ["d01_reg/D"]
        with self.assertRaisesRegex(ValueError, "private"):
            separate(plan, {endpoint})

    def test_incomplete_clock_report(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "clock.tsv"
            path.write_text("pin min max\nd00_src/CLK 0.1 0.1\n")
            with self.assertRaisesRegex(ValueError, "clock pins"):
                clock_floor(path, small_tile("tt"))

    def test_all_four_copies_constrain_the_solution(self):
        graphs = {n: small_tile(n) for n in CORNERS}
        # An early arrival in d11 forces a delay at every copy of this bit.
        args = dict(seed=dict(edits=[]), graphs=graphs, floors=dict.fromkeys(CORNERS, 99),
                    pulse_floors=dict.fromkeys(CORNERS, 200), periods=[1000, 1000, 1200],
                    shifts=[0] * 3, reserve=0)
        plan, score = plan_chains(**args)
        self.assertEqual({e["sink"] for e in plan["edits"]}, {p for p, _ in graphs[CORNERS[0]].endpoints})
        self.assertTrue(all(min(row.values()) >= 0 for row in score))
        del graphs[CORNERS[1]].endpoints["d11_reg/D", "fall"]
        del graphs[CORNERS[1]].endpoints["d11_reg/D", "rise"]
        with self.assertRaisesRegex(ValueError, "receiver set changed"):
            plan_chains(**args)
