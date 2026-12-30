import json
import unittest

from balance.four_wave import HERE, load
from balance.mixed import pulse_bound
from timing.window import solve


class ArchiveTests(unittest.TestCase):
    def test_routed_bounds(self):
        plan = json.loads((HERE / "mid21.json").read_text())
        pads = {f"wp_delay_{i}_{j}/X" for i, edit in enumerate(plan["edits"])
                for j in range(edit["count"])}
        self.assertEqual(len(pads), 718)
        for tag, lo, hi, pulse in (("tt", 1456, 1550, 1433), ("ff", 910, 919, 899),
                                   ("ss", 6531, 5522, 6531)):
            with self.subTest(tag=tag):
                graph, clocks, floor = load(tag)
                self.assertEqual(len(clocks), 64 + 84)
                self.assertEqual(len(graph.endpoints), 2 * (84 + 40))
                self.assertEqual({pin for pin in graph.guard if pin.startswith("wp_delay_")}, pads)
                self.assertTrue(all(early > clocks[pin] for (pin, _), (early, _) in graph.launch.items()))
                bound = pulse_bound(graph)["min_period_ps"]
                self.assertEqual(bound, pulse)
                timing = solve(dict(uncertainty_ps=graph.uncertainty, corners=[graph.estimate([])]), 2)
                self.assertEqual(max(timing["min_period_ps"], bound, floor), lo)
                self.assertEqual(timing["max_period_ps"], hi)
