"""Test capture order, ancestry, and the intersection of per-age constraints."""

import unittest

from balance.hybrid.estimate import evaluate, select
from balance.hybrid.measure import classify, limits
from balance.hybrid.plan import BASE, PREFIX, TOP, feedback
from balance.hybrid.route import insert


def mapping():
    def ff(d, q):
        return dict(type=PREFIX + "dfxtp_1",
                    port_directions=dict(CLK="input", D="input", Q="output"),
                    connections=dict(CLK=[1], D=[d], Q=[q]))

    ports = dict(clk=dict(bits=[1]), rows=dict(bits=list(range(2, 34))),
                 cols=dict(bits=list(range(34, 66))), sums=dict(bits=list(range(130, 170))))
    cells = {f"in{i}": ff(2 + i, 66 + i) for i in range(64)}
    cells.update({f"out{i}": ff(66 + i, 130 + i) for i in range(40)})
    tile = dict(ports=ports, netnames=ports.copy(), cells=cells)
    design = dict(modules={BASE.name: tile})
    widths, paths = insert(design, [1, 2, 2, 2, 2, 3, 3, 3, 3, 3] * 4)
    return design["modules"][TOP], dict(stage_widths=widths, hybrid_paths=paths,
                                      midpoint_bits=24, pipeline_cycles=3)


class AlignmentTests(unittest.TestCase):
    def test_per_bit_first_age_and_following_one_cycle_links(self):
        tile, spec = mapping()
        ages, sources = classify(tile, spec)
        self.assertEqual(spec["stage_widths"], [64, 4, 20, 40])
        self.assertEqual([ages[k] for k in ("m1_0/D", "m2_0/D", "m2_1/D", "out1/D", "out5/D")],
                         [1, 1, 2, 1, 3])
        self.assertEqual(sources["m2_1/D"], {"in1/Q"})
        self.assertEqual(sources["out1/D"], {"m2_1/Q"})
        self.assertEqual(len(ages), 64)

    def test_wrong_middle_bit(self):
        tile, spec = mapping()
        tile["cells"]["out0"]["connections"]["D"] = tile["cells"]["out1"]["connections"]["D"]
        with self.assertRaisesRegex(ValueError, "direct alignment"):
            classify(tile, spec)

    def test_wrong_first_age(self):
        tile, spec = mapping()
        spec["hybrid_paths"][1]["first_age"] = 3
        with self.assertRaisesRegex(ValueError, "incorrect alignment"):
            classify(tile, spec)

    def test_mixed_origin(self):
        tile, spec = mapping()
        tile["cells"]["out5"]["connections"]["D"] = tile["cells"]["m1_0"]["connections"]["Q"]
        with self.assertRaisesRegex(ValueError, "mixed launch ages"):
            classify(tile, spec)

    def test_duplicate_launch(self):
        tile, spec = mapping()
        tile["cells"]["in1"]["connections"]["D"] = tile["cells"]["in0"]["connections"]["D"]
        with self.assertRaisesRegex(ValueError, "incomplete launch"):
            classify(tile, spec)


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.ages = dict(first=1, second=2, third=3)
        self.timing = dict(uncertainty_ps=20)
        rows = [dict(name=f"{pin}:{edge}", early_ps=early, late_ps=late, setup_ps=0, hold_ps=0)
                for pin, early, late in (("first", 25, 70), ("second", 140, 180), ("third", 240, 265))
                for edge in ("rise", "fall")]
        self.corner = dict(name="test", endpoints=rows)

    def test_window(self):
        # The hold limit on the three-cycle receiver is (240 - 20) / 2.
        got = limits(self.timing, self.corner, 97, self.ages)
        self.assertEqual((got["min_period_ps"], got["max_period_ps"]), (100, 110))
        self.assertTrue(got["feasible"])
        self.assertFalse(limits(self.timing, self.corner, 111, self.ages)["feasible"])

    def test_unfixable_single_cycle_hold(self):
        self.corner["endpoints"][0]["early_ps"] = 19
        self.assertFalse(limits(self.timing, self.corner, 97, self.ages)["feasible"])

    def test_missing_edge(self):
        self.corner["endpoints"][0]["name"] = self.corner["endpoints"][1]["name"]
        with self.assertRaisesRegex(ValueError, "both receiver edges"):
            limits(self.timing, self.corner, 97, self.ages)

    def test_receiver_search(self):
        arrivals = [999, 999, 1470, 1500, 0, 0, 0, 0]
        chain = select(arrivals, 800, 2, 995, 1005)
        self.assertTrue(chain)
        self.assertGreater(evaluate(chain, arrivals, 800, 2, 995, 1005), 0)
        with self.assertRaisesRegex(ValueError, "no chain"):
            select(arrivals, 1000, 2, 995, 1005)

    def test_last_revision_changes_only_three_counts(self):
        pins = [f"out{i}/D" for i in range(40)]
        plan = dict(edits=[dict(sink=pin, count=1, cell=PREFIX + "buf_1") for pin in pins])
        before, after = (feedback(plan, pins, widen)["edits"] for widen in (False, True))
        self.assertTrue(all(e["count"] == 1 for e in plan["edits"]))
        self.assertEqual([(a["sink"], b["count"] - a["count"])
                          for a, b in zip(before, after, strict=True) if a != b],
                         [("out26/D", 1), ("out27/D", 1), ("out37/D", 1)])


if __name__ == "__main__":
    unittest.main()
