"""Deterministic pulse model fixtures, independent of the SPICE export."""

from itertools import product
import unittest

from surfing.native import replay, words
from surfing.native.binding import ARITY, LIB, reference


def fixture(op="sxor", n=4):
    a = ARITY[op]
    graph = dict(name="fixture", inputs=list(range(a)), outputs=[a], depth=1,
                 nodes=[dict(id=a, op=op, args=list(range(a)), level=1)])
    rows = [dict(op=op, pattern="".join(bits), fanout=1, phase_ps=[-50, 0, 50],
                 delay_ps=[70, 50, 60], width_ps=[90, 80, 100], unassisted_ps=70,
                 unassisted_width_ps=100, recovery_ps=150, min_overlap_ps=25)
            for bits in product("01", repeat=a)]
    cells = dict(corner="tt", cells=rows)
    timing = dict(corner="tt", period_ps=300,
                  pulses=[dict(rise_ps=[100], width_ps=[180])])
    inputs = []
    for i in range(n):
        word = i % (1 << a)
        truth = dict(sbuf=word, sand=int(word == 3), sxor=word.bit_count() % 2,
                     smaj=int(word.bit_count() >= 2), sxor3=word.bit_count() % 2)
        inputs.append(dict(word=word, rise_ps=100+300*i, width_ps=80, expected=truth[op]))
    return graph, cells, timing, inputs


class PackingTests(unittest.TestCase):
    def test_seed_and_arithmetic(self):
        graph = {"inputs": range(64)}
        stream = words(graph)
        self.assertEqual(stream[160], 0x9443ec755d18e819)
        result = reference("tile", stream[160])
        self.assertEqual([(result >> (10*i)) & 1023 for i in range(4)], [344, 189, 273, 125])
        self.assertEqual(reference("dot4", (1 << 32) - 1), 900)
        with self.assertRaises(ValueError):
            words(graph, seed=0)

    def test_load_and_order(self):
        g, cells, timing, row = fixture()
        cells["cells"].pop()
        with self.assertRaises(ValueError):
            replay(g, cells, timing, row)
        g, cells, timing, row = fixture()
        g["nodes"][0]["args"][0] = 2
        with self.assertRaises(ValueError):
            replay(g, cells, timing, row)

    def test_prepacked_source_shape_and_identity(self):
        from surfing.native.binding import D, prepare, waveforms
        graph, cells, timing, rows = fixture("sand", n=2)
        _, _, source, _ = waveforms(graph, timing, rows)
        run, _ = prepare(graph, cells, timing, rows, _src=source)
        self.assertEqual(run.src[:len(source)], list(source))
        with self.assertRaises(ValueError):
            prepare(graph, cells, timing, rows, _src=(D * (len(source)-1))())


@unittest.skipUnless(LIB.exists(), "build make -C surfing/native for pulse tests")
class PulseTests(unittest.TestCase):
    def test_complete_truth_tables(self):
        for op in ARITY:
            with self.subTest(op=op):
                row = replay(*fixture(op, 16), trace=True)
                self.assertTrue(row["passed"], row["first_error"])
                self.assertEqual(row["observed"], row["expected"])
                self.assertEqual(row["fired"], 16)
                self.assertEqual(row["latency_ps"], [50, 50])

    def test_curves_and_off(self):
        g, cells, timing, row = fixture()
        row[0]["rise_ps"] = 75
        result = replay(g, cells, timing, row, trace=True)
        self.assertEqual(result["rails"][0]["rails"][0][0], [135, 220])
        self.assertEqual(result["latency_ps"], [50, 60])
        self.assertEqual(replay(g, cells, timing, row, assist=False)["latency_ps"], [70, 70])

    def test_missing_and_wrong(self):
        g, cells, timing, row = fixture()
        row[2]["expected"] ^= 1
        result = replay(g, cells, timing, row)
        self.assertEqual((result["errors"]["wrong"], result["first_error"]["launch"]), (1, 2))
        row[1]["rise_ps"] = [400, 460]
        result = replay(g, cells, timing, row)
        self.assertEqual(result["first_error"]["kind"], "overlap")

    def test_recovery(self):
        g, cells, timing, row = fixture()
        for curve in cells["cells"]:
            curve["recovery_ps"] = 305
        result = replay(g, cells, timing, row)
        self.assertFalse(result["passed"])
        self.assertEqual(result["first_error"]["kind"], "recovery")

    def test_slot_slip_with_receiver(self):
        g, cells, timing, row = fixture()
        limits = dict(capture_ps=250, min_width_ps=30, min_gap_ps=40, max_settle_ps=20,
                      min_contamination_ps=5)
        self.assertTrue(replay(g, cells, timing, row, receiver=limits)["passed"])
        row[1]["rise_ps"] += 120
        result = replay(g, cells, timing, row, receiver=limits)
        self.assertEqual(result["errors"]["missing"], 1)
        self.assertEqual(result["errors"]["extra"], 1)
        self.assertEqual(result["errors"]["mixed"], 1)
        self.assertFalse(result["passed"])

    def test_control_freezes_response_but_keeps_phase_check(self):
        from surfing.native import freeze
        g, cells, timing, source = fixture()
        frozen = freeze(g, cells, timing, source)
        shifted = replay(g, cells, timing, source, skew=25)
        control = replay(g, cells, timing, source, skew=25, frozen=frozen)
        self.assertEqual(shifted["latency_ps"], [60, 60])
        self.assertEqual(control["latency_ps"], [50, 50])
        self.assertEqual(control["phase_ps"], shifted["phase_ps"])
        self.assertFalse(replay(g, cells, timing, source, skew=150, frozen=frozen)["passed"])
        with self.assertRaises(ValueError):
            replay(g, cells, timing, source[:-1], frozen=frozen)

    def test_scaled_transfer_and_width_band(self):
        g, cells, timing, source = fixture(n=1)
        for curve in cells["cells"]:
            curve.update(skew_limit_ps=10, delay_per_ps=[-0.5, 0.0], width_per_ps=[1.0, 0],
                         width_test_ps=[15, 40, 110], width_pass=[False, True, True])
        source[0].update(rise_ps=[80, 100])
        run = replay(g, cells, timing, source, scale=2, trace=True)
        self.assertEqual(run["outputs"][0]["rise_ps"], [190])
        self.assertEqual(run["outputs"][0]["width_ps"], [180])
        self.assertEqual(run["margins_ps"]["input_width"], 0)
        source[0].update(width_ps=[79, 80])
        run = replay(g, cells, timing, source, scale=2, assist=False, trace=True)
        self.assertEqual(run["outputs"][0]["rise_ps"], [230])
        self.assertEqual(run["first_failure"]["check"], "input_width")
        cells["cells"][0]["width_pass"] = [True, False, True]
        with self.assertRaises(ValueError):
            replay(g, cells, timing, source)

    def test_majority_uses_first_agreeing_pair(self):
        g, cells, timing, source = fixture("smaj", n=1)
        source[0].update(rise_ps=[120, 100, 90], width_ps=[1, 50, 50])
        result = replay(g, cells, timing, source, trace=True)
        self.assertTrue(result["passed"])
        self.assertEqual(result["margins_ps"]["overlap"], 15)
        self.assertEqual(result["outputs"][0]["rise_ps"], [150])

    def test_index_does_not_depend_on_bit_changes(self):
        from surfing import model
        g, cells, timing, source = fixture(n=3)
        for item in source:
            item.update(word=0, expected=0)
        rx = dict(capture_ps=470, min_width_ps=0, min_gap_ps=0, max_settle_ps=20,
                  min_contamination_ps=5)
        result = replay(g, cells, timing, source, receiver=rx, trace=True)
        reference = model.replay(g, cells, timing, source, receiver=rx)
        self.assertEqual(result["sampled_ids"], [[1], [2], [2]])
        self.assertEqual(result["sampled_ids"], reference["sampled_ids"])
        self.assertEqual(result["errors"]["wrong"], 0)
        self.assertEqual(result["errors"]["mixed"], 2)
        self.assertFalse(result["passed"])
        rx["capture_ps"] = 170
        result = replay(g, cells, timing, source, receiver=rx)
        self.assertTrue(result["passed"])
        self.assertEqual(result["margins_ps"]["setup"], 0)

    def test_aliased_transmitters_and_per_node_leaves(self):
        from surfing import model
        g, cells, timing, source = fixture("sxor3", n=2)
        g.update(input_bits=[0, 0, 0])
        source[1].update(rise_ps=[380, 390, 400])
        timing.update(per_node=True, pulses=[dict(rise_ps=[20, 30, 40, 125], width_ps=[120]*4)])
        result = replay(g, cells, timing, source, trace=True)
        python = model.replay(g, cells, timing, source)
        self.assertTrue(result["passed"])
        self.assertEqual(result["outputs"], python["outputs"])
        self.assertEqual(result["margins_ps"], python["margins_ps"])
        self.assertEqual(result["outputs"][1]["word"], 1)
        self.assertEqual(result["outputs"][1]["rise_ps"], [460])
        self.assertEqual(result["depth"], 1)
        source[1]["word"] = 2
        with self.assertRaises(ValueError):
            replay(g, cells, timing, source)

    def test_measured_input_and_tap_replays(self):
        import json
        from surfing import compare, model
        for path in compare.archived() + compare.connected():
            record = json.loads(path.read_bytes())
            if "failure" in record or record.get("variation") or record.get("sized"):
                continue
            data = compare.unpack(record)
            timing = data["timing"]
            name, corner = data["name"], timing["corner"]
            depth = len(timing["pulses"][0]["rise_ps"])
            graph = (compare.graph_with_links(depth-3) if name == "add2"
                     else model.arithmetic().build(name))
            cells = json.loads((model.PHYSICAL / "cells" / f"{corner}.json").read_bytes())
            args = (graph, cells, timing, data["inputs"])
            with self.subTest(path=path.name):
                run = replay(*args, trace=True)
                ref = model.replay(*args)
                self.assertEqual(run["outputs"], ref["outputs"])
                self.assertEqual(run["margins_ps"], ref["margins_ps"])
                self.assertEqual(run["observed"], [p["word"] for p in data["outputs"]])

    def test_period_matched_tile_against_python(self):
        from surfing.native.archive import CORNERS, crosscheck
        from surfing.native.flight import configurations
        for corner in CORNERS:
            label = "ss2450" if corner == "ss" else "accelerated"
            case = dict(configurations("tile", corner, True))[label]
            with self.subTest(corner=corner):
                self.assertEqual(crosscheck(case)["bit_checks"], 16 * 40)

    def test_early_arrival_endangers_previous_sample(self):
        rx = dict(capture_ps=460, min_width_ps=30, min_gap_ps=30, max_settle_ps=20,
                  min_contamination_ps=5)
        result = replay(*fixture("sbuf", 2), receiver=rx)
        first = result["first_error"]
        self.assertEqual(first["check"], "hold")
        self.assertEqual((first["launch"], first["affected_capture"]), (1, 0))
        self.assertEqual(first["margin_ps"], -5)

    def test_failure_on_measured_ff_dot_stimulus(self):
        import json
        from surfing import model, operating
        record = json.loads((model.PHYSICAL / "tile/dot4_ff.json").read_bytes())
        failure = record["failure"]
        lost = [i for i, (x, y) in enumerate(zip(failure["expected_words"],
                                                 failure["stored_words"], strict=True)) if x != y]
        self.assertEqual(lost, [1, 3])
        graph = model.arithmetic().build("dot4")
        fast, inputs, rx = operating.nominal(graph, "ff", record["source"]["words"])
        def project(table):
            cells = json.loads((model.PHYSICAL / table / "ff.json").read_bytes())
            return replay(graph, cells, fast, inputs, receiver=rx)
        self.assertTrue(project("cells")["passed"])
        fitted = project("fitted")
        self.assertFalse(fitted["passed"])
        self.assertEqual(fitted["limiting"]["rx_width"], dict(node=474, launch=1))
        self.assertEqual(fitted["limiting"]["overlap"], dict(node=474, launch=3))
        self.assertLess(fitted["margins_ps"]["overlap"], 0)
