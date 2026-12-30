"""Check that extracted feedback still produces a plan on the original mapping."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from balance import incremental
from balance.graph import EDGES, distances
from balance.mixed import DEFAULT_CELLS
from balance.physical import CORNERS, PREFIX, digest
from balance.test_balance import shared, uniform

try:
    from ortools.sat.python import cp_model
except ImportError:
    cp_model = None


def edit(sink, count=1, cell="buf_1"):
    return dict(sink=sink, count=count, cell=PREFIX + cell)


class FeedbackTests(unittest.TestCase):
    def test_measured_delays_and_skew(self):
        graph = shared(CORNERS[0])
        plan = dict(edits=[edit("g/A"), edit("h/A")])
        parent = graph.edited([("g/A", 1, uniform(60)), ("h/A", 1, uniform(100))])
        parent.launch = {**parent.launch, ("a/Q", "rise"): (30, 32)}
        parent.endpoints = {**parent.endpoints, ("g_reg/D", "fall"): (16, 2, 4)}
        model, delays = incremental.model_for(graph, [({graph.name: parent}, plan)])
        self.assertEqual(model.guard, graph.guard)
        self.assertEqual(model.launch["a/Q", "rise"], (25, 26))
        self.assertEqual(model.endpoints["g_reg/D", "fall"], (8, 2, 4))
        self.assertEqual(delays["g/A"]["buf_1"], uniform(70))
        self.assertEqual(delays["h/A"]["buf_1"], uniform(90))
        self.assertEqual(delays["g/B"]["buf_1"], uniform(80))
        self.assertEqual(model.inputs["g/X", "rise"][0].source, ("a/Q", "rise"))

    def test_repair_keeps_measured_internal_stages(self):
        graph = shared(CORNERS[0])
        plan = dict(edits=[edit("g/A"), edit("g_reg/D", 2)])
        parent = graph.edited([("g/A", 1, uniform(90)), ("g_reg/D", 2, uniform(47))])
        _, delays = incremental.model_for(graph, [({graph.name: parent}, plan)])
        trimmed = incremental.receiver_model(parent, plan, delays)
        self.assertEqual(set(trimmed.guard), {"g/X", "h/X", "wp_delay_0_0/X"})
        self.assertEqual(trimmed.arrivals([])["g_reg/D", "rise"], (110, 170))
        self.assertEqual(delays["g_reg/D"]["buf_1"], uniform(47))
        self.assertEqual(trimmed.inputs["g/X", "rise"], parent.inputs["g/X", "rise"])
        with self.assertRaisesRegex(ValueError, "private"):
            incremental.receiver_model(parent, dict(edits=[dict(edit("g_reg/D"), also=["h_reg/D"])]),
                                       delays)

    def test_stable_order_keeps_each_chain_in_driver_order(self):
        prior = [edit("g/A"), edit("h/A"), edit("g_reg/D")]
        new = [edit("g_reg/D", cell="dlygate4sd3_1"), edit("g_reg/D", 3), edit("h/A")]
        self.assertEqual(incremental.stable_order(new, prior), [new[0], new[2], new[1]])

    def test_reject_stale_table_and_changed_timing(self):
        summary = dict(sha256={"timing.json": "one"})
        table = dict(sha256={"timing.json": "two"})
        with self.assertRaisesRegex(ValueError, "parent"):
            incremental.clock_inputs(summary, table, None, False, None)
        graph = shared()
        with self.assertRaisesRegex(ValueError, "uncertainty"):
            incremental.trim(graph, replace(graph, uncertainty=1), dict(edits=[]))

    def test_clock_floor_needs_all_launch_and_capture_flops(self):
        graph = shared()
        with tempfile.TemporaryDirectory() as folder:
            route = Path(folder)
            (route / graph.name).mkdir()
            path = route / graph.name / "clock.tsv"
            rows = ["pin rise_min_ns rise_max_ns"]
            rows.extend(f"{pin}/CLK 0.1012 0.1012" for pin in ("a", "b", "g_reg", "h_reg"))
            path.write_text("\n".join(rows).replace(" ", "\t"))
            self.assertEqual(incremental.clock_floors(route, {graph.name: graph}), {graph.name: 100})
            path.write_text("\n".join(rows[:-1]).replace(" ", "\t"))
            with self.assertRaisesRegex(ValueError, "inventory"):
                incremental.clock_floors(route, {graph.name: graph})

    def test_joint_phase_and_root_mismatch(self):
        clock = dict(ocv_ppm=50000, margin_ps=25, step_ps=10)
        rows = {name[:2]: {} for name in CORNERS}
        codes = [dict(code=i, clock=dict(launch_minus_capture_min_ps=130, launch_minus_capture_max_ps=144),
                      phase_error_ps=80, needs_fs=dict(pulse=840001, strobe=210000,
                                                       launch_setup=250001, launch_hold=180000)) for i in range(8)]
        scenarios = {n[:2]: dict(corner=n, codes=codes) for n in CORNERS}
        with tempfile.TemporaryDirectory() as folder:
            route = Path(folder)
            trial = route / "trial.json"
            trial.write_text("{}")
            joint = dict(clock, integrated=True, top="dot_wave", capture_cycles=2, scenarios=scenarios,
                         sha256={"trial.json": digest(trial)})
            incremental.joint_clocks(rows, clock, joint, route, "dot_wave")
            self.assertEqual(rows["tt"]["codes"][0], dict(code=0, phase_ps=-137, phase_error_ps=60,
                                                         phase_min_ps=-224, phase_max_ps=-50,
                                                         launch_setup_ps=251, launch_hold_ps=180,
                                                         pulse_min_period_ps=841, strobe_min_half_ps=210))
            trial.write_text('{"other": true}')
            with self.assertRaisesRegex(ValueError, "parent"):
                incremental.joint_clocks(rows, clock, joint, route, "dot_wave")


@unittest.skipUnless(cp_model, "OR-Tools CP-SAT support required")
class SearchTests(unittest.TestCase):
    def test_pending_stage_blocks_an_otherwise_valid_chain(self):
        graphs = {name: shared(name) for name in CORNERS}
        for graph in graphs.values():
            graph.launch = dict.fromkeys(graph.launch, (20, 20))
            graph.inputs = {v: [replace(a, early=0, late=0) for a in arcs]
                            for v, arcs in graph.inputs.items()}
        delays = {name: {sink: {cell: uniform(880) for cell in DEFAULT_CELLS}
                         for sink in distances(graph)} for name, graph in graphs.items()}
        clocks = {name[:2]: dict(launch_min_period_ps=1000,
                                codes=[dict(code=None, phase_ps=0, pulse_min_period_ps=0)])
                  for name in graphs}
        options = dict(jitter=0, drift=0, margin=25, tt=1000, padding_ppm=0)
        result, _ = incremental.optimize(graphs, delays, clocks, [], 10, 0, 1000, 3, **options)
        self.assertIsNotNone(result)
        # Two stages still fit between capture edges under ±5%. The second
        # output can arrive 1869 ps after launch, while the next edge can
        # reach its input at 1855 ps, cancelling the pending transition.
        failed, _ = incremental.optimize(graphs, delays, clocks, [], 10, 0, 1000, 3,
                                         ocv_ppm=50000, **options)
        self.assertIsNone(failed)

    def test_variation_scales_data_and_pending_transitions_from_clock_floor(self):
        graphs = {name: shared(name) for name in CORNERS}
        for graph in graphs.values():
            graph.launch = {v: (400, 400) if v[0] == "a/Q" else (1000, 1000) for v in graph.launch}
            graph.inputs = {v: [replace(a, early=700, late=700) if a.late else a for a in arcs]
                            for v, arcs in graph.inputs.items()}
        delays = {name: {sink: {cell: uniform(700) for cell in DEFAULT_CELLS}
                         for sink in distances(graph)} for name, graph in graphs.items()}
        clocks = {name[:2]: dict(launch_min_period_ps=1000,
                                codes=[dict(code=None, phase_ps=0, pulse_min_period_ps=0)])
                  for name in graphs}
        options = dict(jitter=0, drift=0, margin=25, tt=1000, clock_floors=dict.fromkeys(CORNERS, 100),
                       padding_ppm=0)
        result, _ = incremental.optimize(graphs, delays, clocks, [], 10, 0, 1000, 3, ocv_ppm=50000, **options)
        edits, points = result
        self.assertEqual(edits, [edit("g/A")])
        clock = dict(jitter_ps=0, drift_ppm=0, margin_ps=25, ocv_ppm=50000)
        for name, graph in graphs.items():
            report = incremental.estimate(graph, delays[name], edits, points[name], clock, floor=100)
            # The 1100..1700 ps arrivals become 1050..1780 ps. The 20 ps
            # skew allowance applies once, in addition to the internal guard.
            self.assertEqual(report["margins_ps"], dict(setup=200, hold=30, internal=245,
                                                        directional=154, clock=500))
        failed, _ = incremental.optimize(graphs, delays, clocks, [], 10, 0, 1000, 3, ocv_ppm=250000, **options)
        self.assertIsNone(failed)

    def test_no_half_period_alias(self):
        for phase, expected in [(50, 110), (-50, 100)]:
            model = cp_model.CpModel()
            row = dict(launch_min_period_ps=100,
                       codes=[dict(code=0, phase_ps=phase, pulse_min_period_ps=0)])
            _, period, *_ = incremental.clock_options(model, row, 10, 200, 0, 0, 0)
            model.minimize(period)
            solver = cp_model.CpSolver()
            self.assertEqual(solver.solve(model), cp_model.OPTIMAL)
            self.assertEqual(solver.value(period), expected)

    def test_shared_plan_across_corners_and_prior_exclusion(self):
        graphs = {name: shared(name) for name in CORNERS}
        delays = {name: {sink: {cell: uniform(92) for cell in DEFAULT_CELLS}
                         for sink in distances(graph)} for name, graph in graphs.items()}
        clocks = {name[:2]: dict(launch_min_period_ps=100,
                                codes=[dict(code=None, phase_ps=0, pulse_min_period_ps=50)])
                  for name in graphs}
        clock = dict(jitter_ps=0, drift_ppm=0, margin_ps=0)
        history = []
        for _ in range(2):
            result, _ = incremental.optimize(graphs, delays, clocks, history, 10, 0, 100, 3,
                                             jitter=0, drift=0)
            edits, points = result
            self.assertEqual(len(edits), 1)
            self.assertEqual(edits[0]["sink"], "g/A")
            self.assertNotIn(dict(edits=edits), history)
            for name, graph in graphs.items():
                report = incremental.estimate(graph, delays[name], edits, points[name], clock)
                self.assertEqual(report["period_ps"], 100)
                self.assertGreater(min(report["margins_ps"].values()), 0)
            history.append(dict(edits=edits))
        failed, _ = incremental.optimize(graphs, delays, clocks, history, 10, 0, 90, 3)
        self.assertIsNone(failed)


if __name__ == "__main__":
    unittest.main()
