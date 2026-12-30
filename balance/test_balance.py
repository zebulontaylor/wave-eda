"""Small electrical and timing counterexamples for branch repair."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balance.__main__ import check_plan, compare
from balance.graph import Arc, EDGES, Graph, distances, optimize
from balance.physical import PREFIX, check_annotation, check_arcs
from timing.window import solve

try:
    from scipy.optimize import milp
except ImportError:
    milp = None


def shared(name="tt"):
    # The same A/Q feeds both gates. The short g/A path reconverges with a
    # long path through g/B. Padding g's output violates setup on g/B.
    starts, arcs, ends = {}, {}, {}
    for e in EDGES:
        starts["a/Q", e] = 20, 20
        starts["b/Q", e] = 80, 80
        arcs["g/X", e] = [Arc(("a/Q", e), "g/A", 0, 0), Arc(("b/Q", e), "g/B", 90, 90)]
        arcs["h/X", e] = [Arc(("a/Q", e), "h/A", 90, 90)]
        for gate in ("g", "h"):
            pin = gate + "_reg/D"
            arcs[pin, e] = [Arc((gate + "/X", e), pin, 0, 0)]
            ends[pin, e] = 0, 0, 0
    return Graph(name, starts, arcs, {"g/X": 5, "h/X": 5}, ends, 0)


def uniform(dt):
    return dict(rise=dt, fall=dt)


def retime(g, edits):
    return solve(dict(corners=[g.estimate(edits)], uncertainty_ps=0), 2, period_ps=100)


class RepairTests(unittest.TestCase):
    def test_shared_fanout_and_reconvergence(self):
        g = shared()
        self.assertEqual(distances(g), {"g_reg/D": 0, "h_reg/D": 0, "g/A": 1, "g/B": 1, "h/A": 1})
        self.assertEqual(retime(g, [])["checks"]["internal"]["slack_ps"], -55)
        pad = [("g_reg/D", 2, uniform(40))]
        checks = retime(g, pad)["checks"]
        self.assertEqual(checks["hold"]["slack_ps"], 0)
        self.assertEqual(checks["setup"]["slack_ps"], -50)
        self.assertLess(checks["internal"]["slack_ps"], 0)
        edits = [("g/A", 2, uniform(40))]
        self.assertTrue(retime(g, edits)["feasible"])
        self.assertEqual(len(g.estimate(edits)["internal"]), 4)
        for e in EDGES:
            self.assertEqual(g.arrivals(edits)["h/X", e], (110, 110))
            self.assertEqual(g.arrivals(edits)["g/X", e], (100, 170))
        # After enough delay the limiting early and late paths swap.
        self.assertEqual(g.arrivals([("g/A", 4, uniform(40))])["g/X", "rise"], (170, 180))

    def test_cross_polarity_collision_inside_new_chain(self):
        g = shared()
        result = retime(g, [("g/A", 2, dict(rise=40, fall=90))])
        self.assertGreaterEqual(result["checks"]["setup"]["slack_ps"], 0)
        self.assertGreaterEqual(result["checks"]["hold"]["slack_ps"], 0)
        self.assertEqual(result["checks"]["internal"]["slack_ps"], -5)

    def test_invalid_edits(self):
        plan = dict(top="g_wave", mapped_sha256="f",
                    edits=[dict(cell=PREFIX+"dlygate4sd3_1", count=2, sink="g/A")])
        summary = dict(top="g_wave", sha256={"mapped.v": "f"})
        check_plan(plan, summary, shared())
        for field, value in (("count", 0), ("count", True), ("sink", "r/CLK"), ("cell", "inv")):
            bad = deepcopy(plan)
            bad["edits"][0][field] = value
            with self.assertRaises(ValueError):
                check_plan(bad, summary, shared())
        for bad in [dict(plan, edits=plan["edits"] * 2), dict(plan, mapped_sha256="stale")]:
            with self.assertRaises(ValueError):
                check_plan(bad, summary, shared())

    def test_noncritical_xor_arc_cannot_disappear(self):
        expected = [f"g/{p}\tg/X\tcombinational\t{i}\t{o}" for p in "AB" for i in "^v" for o in "^v"]
        rows = [line + "\t0\t1e-11\t1e-11" for line in expected]
        check_arcs(rows, expected)
        for changed in [rows[1:], rows + rows[:1], [expected[0] + "\t1\t0\t0", *rows[1:]]]:
            with self.assertRaises(ValueError):
                check_arcs(changed, expected)

    def test_reanalysis_overrides_estimate_and_checks_new_guards(self):
        g = shared()
        plan = dict(top="g_wave", edits=[dict(cell=PREFIX + "buf_1", count=2, sink="g/A")])
        targets = {"tt": (100, 0)}
        summary = dict(corners={"tt": dict(pulse=dict(min_period_ps=99))})
        data = dict(uncertainty_ps=0, corners=[g.estimate([])])
        actual = g.estimate([("g/A", 2, uniform(40))])
        revised = deepcopy(g)
        revised.guard = {p["name"]: 5 for p in actual["internal"]}
        trial = ({"tt": revised}, dict(data, corners=[actual]), summary)
        with patch("balance.__main__.delay", return_value=uniform(40)):
            def evaluate():
                return compare(data, {"tt": g}, summary, targets, plan, trial)
            self.assertTrue(evaluate()["targets_met"])
            # A load change can break a previously unedited fanout.
            actual["endpoints"][-1]["late_ps"] = 205
            result = evaluate()
            self.assertFalse(result["targets_met"])
            self.assertTrue(result["corners"]["tt"]["estimate"]["feasible"])
            self.assertEqual(result["corners"]["tt"]["routed"]["checks"]["setup"]["slack_ps"], -5)
            actual["endpoints"][-1]["late_ps"] = 110
            summary["corners"]["tt"]["pulse"]["min_period_ps"] = 101
            self.assertFalse(evaluate()["targets_met"])
            revised.guard.pop("wp_delay_0_1/X")
            with self.assertRaisesRegex(ValueError, "internal output"):
                evaluate()

    def test_missing_annotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "parasitics.rpt"
            path.write_text("Found 1 unannotated drivers.\n clkload2/X\nFound 0 partially unannotated drivers.")
            check_annotation(path)
            path.write_text(path.read_text().replace("clkload2", "g"))
            with self.assertRaises(ValueError):
                check_annotation(path)


@unittest.skipUnless(milp, "SciPy MILP support required")
class PlannerTests(unittest.TestCase):
    def test_single_and_joint_plan(self):
        a, b = shared(), shared("ss")
        solution = optimize({"tt": a}, {"tt": (100, 0)}, {"tt": uniform(40)})
        self.assertEqual(solution, {"g/A": 2})
        graphs = {"tt": a, "ss": b}
        targets = {"tt": (100, 0), "ss": (105, 1)}
        common = optimize(graphs, targets, {"tt": uniform(40), "ss": uniform(35)})
        self.assertEqual(common, {"g/A": 3})
        # Three stages of 65 ps would miss the TT setup bound.
        with self.assertRaises(ValueError):
            optimize(graphs, targets, {"tt": uniform(65), "ss": uniform(35)})

    def test_reject_padding_and_false_incumbent(self):
        args = ({"tt": shared()}, {"tt": (100, 0)}, {"tt": uniform(40)})
        with self.assertRaises(ValueError):
            optimize(*args, depth=0)
        with patch("scipy.optimize.milp") as backend:
            backend.return_value.x = [0] * 5
            with self.assertRaisesRegex(ValueError, "retiming"):
                optimize(*args)


if __name__ == "__main__":
    unittest.main()
