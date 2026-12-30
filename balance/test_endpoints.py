"""Exercise receiver-chain replacement on a branch with shared fanout."""

import unittest

from balance.endpoints import compact
from balance.graph import Arc, EDGES
from balance.physical import PREFIX
from balance.test_balance import retime, shared, uniform


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.graph = shared()
        for edge in EDGES:
            self.graph.inputs["h/X", edge] = [Arc(("a/Q", edge), "h/A", 0, 0)]
        self.small = PREFIX + "clkdlybuf4s25_1"
        self.large = PREFIX + "dlygate4sd3_1"
        self.plan = dict(edits=[dict(sink=s, count=2, cell=self.small)
                                for s in ("g/A", "h_reg/D")])

    def replace(self, quiet, slow):
        def delay(cell, name):
            return {self.small: uniform(40), self.large: slow}.get(
                PREFIX + cell.removeprefix(PREFIX), uniform(110))

        result = compact({"tt": self.graph}, {"tt": (100, 0)}, self.plan, delay, quiet)
        edits = [(e["sink"], e["count"], delay(e["cell"], "tt")) for e in result["edits"]]
        self.assertTrue(retime(self.graph, edits)["feasible"])
        self.assertEqual(result["edits"][0], self.plan["edits"][0])
        return result["edits"][1]

    def test_preserve_pulse_reserve_and_upstream_chain(self):
        # A 90 ps replacement leaves 10 ps before the next input. The
        # internal guard consumes 5 ps, leaving room for 5 ps of reserve.
        self.assertEqual(self.replace(5, uniform(90)),
                         dict(sink="h_reg/D", count=1, cell=self.large))
        self.assertEqual(self.replace(6, uniform(90)), self.plan["edits"][1])

    def test_both_polarities_must_meet_hold(self):
        self.assertEqual(self.replace(0, dict(rise=90, fall=79)), self.plan["edits"][1])


if __name__ == "__main__":
    unittest.main()
