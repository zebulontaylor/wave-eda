import json
from hashlib import sha256
from itertools import product
from pathlib import Path
import unittest

from surfing import advance, compare, model, operating, proxy


def fixture(op="sxor", words=(1, 1, 1)):
    arity = model.ARITY[op]
    graph = dict(name="gate", inputs=list(range(arity)), outputs=[arity], depth=1,
                 nodes=[dict(id=arity, op=op, level=1, args=list(range(arity)))])
    rows = [dict(op=op, pattern="".join(bits), fanout=1, phase_ps=[-40, 0, 60],
                 delay_ps=[100, 80, 90], width_ps=[120, 100, 80],
                 unassisted_ps=110, unassisted_width_ps=130,
                 recovery_ps=260, min_overlap_ps=30,
                 width_test_ps=[30, 60, 160], width_pass=[False, True, True])
            for bits in product("01", repeat=arity)]
    cells = dict(corner="tt", cells=rows)
    timing = dict(corner="tt", period_ps=400,
                  pulses=[dict(rise_ps=[100], width_ps=[200])])
    launches = [dict(word=word, expected=1, rise_ps=100+i*400, width_ps=120)
                for i, word in enumerate(words)]
    return graph, cells, timing, launches


class PulseModelTests(unittest.TestCase):
    def test_interpolation_fall_and_unassisted_tail(self):
        graph, cells, timing, inputs = fixture()
        inputs[0]["rise_ps"] = 80
        inputs[1]["rise_ps"] = 570
        result = model.replay(graph, cells, timing, inputs, trace=True)
        self.assertTrue(result["passed"])
        self.assertEqual([x["rise_ps"] for x in result["outputs"]], [[170], [680], [980]])
        self.assertEqual([x["width_ps"] for x in result["outputs"]], [[110], [130], [100]])
        self.assertEqual(result["outside_table"], 1)
        self.assertEqual(result["margins_ps"]["recovery"], 70)
        self.assertEqual(result["trace"][1][2]["rise_ps"], 680)
        off = model.replay(graph, cells, timing, inputs, assist=False)
        self.assertEqual(off["outputs"][0]["rise_ps"], [190])

    def test_earliest_majority_pair_and_clipped_pin_skew(self):
        graph, cells, timing, inputs = fixture("smaj", [7, 5])
        for row in cells["cells"]:
            row.update(skew_limit_ps=10, delay_per_ps=[.2, .4, .5], width_per_ps=[0, 0, .2])
        inputs[0]["rise_ps"] = [100, 220, 70]
        inputs[1]["rise_ps"] = [480, 450, 500]
        result = model.replay(graph, cells, timing, inputs, scale=[1, 1, 1, 1.1])
        self.assertTrue(result["passed"])
        # A and C enable both launches. B arrives too late, then disagrees.
        self.assertEqual(result["outputs"][0]["rise_ps"], [193.5])
        self.assertAlmostEqual(result["outputs"][0]["width_ps"][0], 112.2)
        self.assertAlmostEqual(result["outputs"][1]["rise_ps"][0], 590.2)
        self.assertEqual(result["margins_ps"]["overlap"], 57)

    def test_physical_tx_copies_have_distinct_arrivals(self):
        graph, cells, timing, inputs = fixture("sxor3", [3])
        graph["input_bits"] = [0, 0, 1]
        inputs[0]["rise_ps"] = [80, 95, 90]
        run = model.replay(graph, cells, timing, inputs)
        self.assertTrue(run["passed"])
        self.assertEqual(run["outputs"][0]["word"], 1)
        self.assertEqual(run["outputs"][0]["rise_ps"], [177.5])
        with self.assertRaisesRegex(ValueError, "2-bit input"):
            model.replay(graph, cells, timing, [dict(inputs[0], word=4)])
        with self.assertRaisesRegex(ValueError, "input_bits"):
            model.replay(dict(graph, input_bits=[2, 2, 0]), cells, timing, inputs)

    def test_width_overlap_recovery_and_slip(self):
        graph, cells, timing, inputs = fixture()
        for key, value, check in [
                ("width_ps", 50, "input_width"),
                ("rise_ps", [410, 505], "overlap"),
                ("rise_ps", 350, "recovery"),
                ("rise_ps", 700, "phase")]:
            with self.subTest(check=check):
                trial = [inputs[0], dict(inputs[1], **{key: value}), inputs[2]]
                result = model.replay(graph, cells, timing, trial)
                self.assertFalse(result["passed"])
                self.assertEqual(result["first_failure"]["check"], check)
                self.assertEqual(result["first_failure"]["launch"], 1)
        result = model.replay(graph, cells, timing, inputs, skew=[0, 0, -212])
        self.assertEqual(result["errors"]["phase"], 3)
        self.assertEqual(result["margins_ps"]["phase"], -12)

    def test_receiver_checks_ids_even_for_repeated_words(self):
        args = fixture()
        rx = dict(min_gap_ps=80, min_width_ps=[70], max_settle_ps=60,
                  min_contamination_ps=30, capture_ps=310)
        result = model.replay(*args, receiver=rx)
        self.assertTrue(result["passed"])
        self.assertEqual(result["sampled_ids"], [[0], [1], [2]])
        self.assertEqual(result["margins_ps"]["setup"], 70)
        self.assertEqual(result["margins_ps"]["hold"], 300)
        for when, ids, check in [(180, [[None], [0], [1]], "setup"),
                                 (710, [[1], [2], [2]], "hold")]:
            shifted = model.replay(*args, receiver=dict(rx, capture_ps=when))
            self.assertFalse(shifted["passed"])
            self.assertEqual(shifted["sampled_ids"], ids)
            self.assertLess(shifted["margins_ps"][check], 0)
            self.assertIn("launch_index", shifted["errors"])
            self.assertNotIn("launch_index", shifted["margins_ps"])

    def test_bad_graph_missing_characterization_and_missing_fast_reset(self):
        graph, cells, timing, inputs = fixture()
        with self.assertRaisesRegex(ValueError, "missing cell"):
            model.replay(graph, dict(cells, cells=cells["cells"][:-1]), timing, inputs)
        with self.assertRaisesRegex(ValueError, "matching corners"):
            model.replay(graph, cells, dict(timing, corner="ss"), inputs)
        with self.assertRaisesRegex(ValueError, "timing low"):
            model.replay(graph, cells, dict(timing, period_ps=180), inputs)
        with self.assertRaisesRegex(ValueError, "topology"):
            gate = dict(graph["nodes"][0], level=2)
            model.replay(dict(graph, nodes=[gate]), cells, timing, inputs)
        with self.assertRaisesRegex(ValueError, "failed characterization"):
            row = dict(cells["cells"][0], failures=[{"issue": "runt"}])
            model.replay(graph, dict(cells, cells=[row]), timing, inputs)
        cells["cells"][0]["width_pass"] = [True, False, True]
        with self.assertRaisesRegex(ValueError, "disjoint"):
            model.replay(graph, cells, timing, inputs)

    def test_distinct_launch_and_logic_taps(self):
        chain = dict(corner="tt", period_ps=400, root_ps=[100, 500],
                     pulses=[dict(rise_ps=[x+10, x+45], width_ps=[40, 50]) for x in [100, 500]],
                     leaves=[dict(rise_ps=[130, 180], width_ps=[44, 60]),
                             dict(rise_ps=[531, 582], width_ps=[42, 59])])
        io = dict(tx_delay_ps=40, tx_width_ps=70, min_width_ps=60, min_gap_ps=40,
                  max_settle_ps=55, min_contamination_ps=20)
        t, inputs, rx = operating.schedule(dict(depth=1), chain, io, [0, 1, 2, 3], period_ps=450)
        self.assertEqual(rx["capture_ps"], 1000)
        self.assertEqual([x["rise_ps"] for x in inputs], [170, 621, 1071, 1521])
        self.assertEqual(model.pulse_train(t, 4, 1), [[180], [632], [1082], [1532]])
        with self.assertRaisesRegex(ValueError, "timing taps"):
            operating.schedule(dict(depth=2), chain, io, [0])
        with self.assertRaisesRegex(ValueError, "invalid timing source"):
            operating.schedule(dict(depth=1), dict(chain, rejected="runt"), io, [0])
        with self.assertRaisesRegex(ValueError, "invalid timing pulse at leaf 0"):
            chain["leaves"][0]["width_ps"][0] = 400
            operating.schedule(dict(depth=1), chain, io, [0])

    def test_long_adder_arithmetic(self):
        graph = compare.graph_with_links(7)
        self.assertEqual(graph["depth"], 10)
        self.assertEqual(len(graph["nodes"]), 39)
        cells = json.loads((model.PHYSICAL / "cells/tt.json").read_bytes())
        timing = dict(corner="tt", period_ps=550,
                      pulses=[dict(rise_ps=[170+68*k for k in range(10)], width_ps=[195]*10)])
        inputs = [dict(word=i, rise_ps=150+550*i, width_ps=180) for i in range(16)]
        report = model.replay(graph, cells, timing, inputs)
        self.assertTrue(report["passed"])
        self.assertEqual([o["word"] for o in report["outputs"]],
                         [(i >> 2)+(i & 3) for i in range(16)])

    def test_proxy_uses_individual_times_and_rejects_lost_pulses(self):
        graph, cells, _, inputs = fixture(words=[1, 1])
        edges = {f"f{i}": dict(rise_ps=[80+i*20, 480+i*20], fall_ps=[180+i*20, 580+i*20],
                               peak_v=[1.8, 1.8]) for i in range(3)}
        record = dict(period_ps=400, roots_ps=[30, 430], corner="tt", edges=edges,
                      supply_v=1.8, bad_pins=[])
        _, timing = proxy.audit(graph, record)
        result = model.replay(graph, cells, timing, inputs)
        self.assertEqual(result["phase_ps"], [-20, -20])
        tx = dict(tx_width_ps=95, tx_delay_ps=25)
        launch = proxy.launch(graph, timing, tx, [1, 0, 1])
        self.assertEqual([x["rise_ps"] for x in launch], [[105, 125], [505, 525], [905, 925]])
        edges["f1"]["peak_v"][0] = 1.3
        edges["f2"] = dict(rise_ps=[520], fall_ps=[620], peak_v=[1.8])
        diagnosis, timing = proxy.audit(graph, dict(record, bad_pins=["f1", "f2"]))
        self.assertIsNone(timing)
        self.assertEqual(diagnosis["bad_pins"], {"f1": ["runt"], "f2": ["missing"]})
        self.assertEqual(edges["f2"]["rise_ps"], [520])

    def test_measured_short_and_long_adders(self):
        results = compare.compare_paths(compare.archived(), ["cells"])
        self.assertEqual({r["corner"] for r in results}, {"tt", "ff", "ss"})
        self.assertEqual({r["depth"] for r in results}, {3, 10})
        self.assertEqual(sum(r["bit_checks"] for r in results), 288)
        self.assertTrue(all(r["models"]["cells"]["passed"] for r in results))
        trace = json.loads(compare.archived()[0].read_bytes())
        first = trace["pins"]["inputs"][0]
        trace["edges"][first[0]]["fall_ps"].pop()
        with self.assertRaises(ValueError):
            compare.unpack(trace)

    def test_raw_connected_dot_product_and_reject_record(self):
        path = model.PHYSICAL / "tile/dot4.json"
        table = (model.PHYSICAL / "cells/tt.json").read_bytes()
        raw = path.read_bytes()
        validation = compare.compare(raw, {"cells": table}, project=True)
        base = validation["models"]["cells"]
        self.assertEqual(validation["bit_checks"], 40)
        self.assertTrue(base["passed"] and base["projected"]["passed"])
        self.assertEqual(base["projected"]["id_errors"], 0)
        self.assertEqual(len(base["stages"]), validation["depth"])
        self.assertEqual(base["stages"][0]["enable_minus_fast_ps"],
                         validation["stages"][0]["enable_minus_fast_ps"])
        trace = json.loads(raw)
        trace["inputs"][0]["rise_ps"][1] += 10
        with self.assertRaisesRegex(ValueError, "raw edges"):
            compare.unpack(trace)
        for k in ("q", "inputs", "outputs"):
            del trace[k]
        trace.update(failure={"reason": "test"}, spine_wn_um=.95)
        reject = compare.compare(json.dumps(trace).encode(), {"cells": table}, project=True)
        self.assertFalse(reject["measured_pass"])
        self.assertEqual(reject["bit_checks"], 0)
        self.assertIn("projection_rejected", reject)
        self.assertIsNone(reject["models"]["cells"]["passed"])

    def test_missing_bit_and_matching_fitted_guards(self):
        path = model.PHYSICAL / "tile/dot4_ff.json"
        raw = path.read_bytes()
        tables = {k: (model.PHYSICAL / k / "ff.json").read_bytes() for k in ("cells", "fitted")}
        trial = compare.compare(raw, tables, project=True)
        self.assertFalse(trial["measured_pass"])
        self.assertEqual([(row["launch"], row["bit"], row["rises"]) for row in trial["read_issues"]],
                         [(1, 8, []), (3, 8, [])])
        self.assertTrue(trial["models"]["cells"]["projected"]["passed"])
        fitted = trial["models"]["fitted"]["projected"]
        self.assertFalse(fitted["passed"])
        self.assertEqual(fitted["limiting"]["rx_width"], dict(launch=1, node=474))
        self.assertEqual(fitted["limiting"]["overlap"], dict(launch=3, node=474))
        trace = json.loads(raw)
        trace["failure"]["stored_words"][1] = 900
        with self.assertRaisesRegex(ValueError, "raw stored edges"):
            compare.compare(json.dumps(trace).encode(), tables)

    def test_repair_uses_same_ff_words_and_period(self):
        source = model.PHYSICAL / "tile/dot4_ff.json"
        repair = model.PHYSICAL / "tile/repair/dot4_ff.json"
        before, after = [json.loads(path.read_bytes()) for path in (source, repair)]
        self.assertEqual(after["source"], before["source"])
        trial = compare.compare_paths([repair], ["cells", "fitted"], project=True)[0]
        self.assertTrue(trial["measured_pass"])
        self.assertEqual(trial["measured_reads"]["words"], before["failure"]["expected_words"])
        self.assertEqual(trial["profile"], "repair")
        self.assertEqual(trial["measured_period_ps"], 700)
        for model_output in trial["models"].values():
            for run in (model_output, model_output["projected"]):
                self.assertTrue(run["passed"])
                self.assertEqual(run["id_errors"], 0)


class SavedModelTests(unittest.TestCase):
    folder = Path(__file__).with_name("results")

    def test_patterns_and_launch_ids(self):
        report = json.loads((self.folder / "directed.json").read_bytes())
        for path, expected in report["sha256"].items():
            self.assertEqual(sha256((model.ROOT / path).read_bytes()).hexdigest(), expected, path)
        for name, coverage in (("dot4", 1596), ("tile", 6640)):
            graph = model.arithmetic().build(name)
            cases = report["cases"][name]
            for corner in ("tt", "ff", "ss"):
                for label, table in cases[corner].items():
                    assisted = table["assisted"]
                    self.assertEqual(assisted["cell_patterns"], coverage)
                    self.assertEqual(assisted["sampled_bits"], len(graph["outputs"]) * len(cases["words"]))
                    self.assertEqual(assisted["wrong_indices"], assisted["errors"].get("launch_index", 0))
                    if label == "cells":
                        self.assertTrue(assisted["passed"])
                        self.assertLess(table["off"]["margins_ps"]["overlap"], 0)
                self.assertEqual(set(cases[corner]), {"cells", "cells_tapered", "fitted", "fitted_tapered"})
                tapered = cases[corner]["fitted_tapered"]["assisted"]
                self.assertTrue(tapered["passed"])
                self.assertEqual(tapered["outside_table"], 0)

    def test_comparison_provenance(self):
        reports = json.loads((self.folder / "comparison.json").read_bytes())
        self.assertTrue({"tile/dot4.json", "tile/dot4_ff.json", "tile/dot4_ss.json",
                         "tile/repair/dot4_ff.json", "tile/tapered/dot4_ff.json",
                         "tile/witness/dot4_tt.json"}
                        <= {row["file"] for row in reports})
        for row in reports:
            path = model.PHYSICAL / row["file"]
            self.assertEqual(row["trace_sha256"], sha256(path.read_bytes()).hexdigest(), path)
            self.assertEqual(set(row["models"]), {"cells", "fitted"})
            for label, result in row["models"].items():
                table = model.PHYSICAL / label / (row["corner"] + ".json")
                self.assertEqual(result["table_sha256"], sha256(table.read_bytes()).hexdigest())
            if "chain_sha256" in row:
                chain = operating.PROFILES[row["profile"]]
                self.assertEqual(row["chain_sha256"], sha256(chain.read_bytes()).hexdigest())
            if "boundary_sha256" in row:
                self.assertEqual(row["boundary_sha256"], sha256(operating.BOUNDARY.read_bytes()).hexdigest())
            if row["file"] == "tile/tapered/dot4_ff.json":
                self.assertEqual(row["bit_checks"], 60)
                self.assertEqual(row["measured_reads"]["words"], [0, 900, 123, 552, 471, 471])
                for entry in row["models"].values():
                    self.assertEqual(entry["projected"]["id_errors"], 0)
                    self.assertTrue(entry["projected"]["passed"])
            if row["file"] == "tile/witness/dot4_tt.json":
                self.assertEqual([i["launch"] for i in row["read_issues"]], [2, 6])
                self.assertEqual(row["models"]["fitted"]["projected"]["errors"], {"overlap": 2})

    def test_proxy_reports_pin_loss_separately(self):
        rows = json.loads((self.folder / "proxy.json").read_bytes())
        cases = {r["file"]: r for r in rows}
        for name, row in cases.items():
            raw = (model.PHYSICAL / "tree" / name).read_bytes()
            self.assertEqual(row["source_sha256"], sha256(raw).hexdigest())
            graph = model.arithmetic().build("tile")
            timing, _ = proxy.audit(graph, json.loads(raw))
            self.assertEqual(row["timing"], timing)
        self.assertEqual(cases["spines.json"]["timing"]["pins_reason_counts"],
                         {"missing": 32, "runt": 40})
        self.assertIsNone(cases["spines.json"]["replay"])
        self.assertLess(cases["grouped.json"]["replay"]["2"]["margins_ps"]["phase"], 0)
        repaired = cases["spines_boost.json"]
        self.assertTrue(repaired["replay"]["2"]["passed"])
        self.assertEqual(repaired["replay"]["3"]["errors"]["launch_index"], 40)
        self.assertEqual(repaired["fitted"]["2"]["errors"]["phase"], 6)

    def test_sensitivity_baseline_matches_per_pin_python_replay(self):
        archive = json.loads((self.folder / "advance.json").read_bytes())
        self.assertTrue(archive["hypothetical"])
        for path, digest in archive["sha256"].items():
            self.assertEqual(sha256((model.ROOT / path).read_bytes()).hexdigest(), digest, path)
        routes = json.loads((self.folder / "proxy.json").read_bytes())
        name = "spines_boost65.json"
        extended = next(r["extended"] for r in routes if r["file"] == name)
        self.assertEqual(extended["words"], archive["directed_words"])
        baseline = archive["cases"][0]
        self.assertEqual(baseline["advance_per_hop_ps"], 0)
        for label in ("cells", "fitted"):
            observed = baseline["directed"][label]
            self.assertEqual(extended[label]["good"], observed["good"])
            for key, margin in observed["margins_ps"].items():
                self.assertEqual(round(extended[label]["margins_ps"][key], 4), margin)
        raw = json.loads((model.PHYSICAL / "tree" / name).read_bytes())
        graph = model.arithmetic().build("tile")
        _, timing = proxy.audit(graph, raw)
        offsets, held = advance.offsets(graph, timing, 20)
        self.assertEqual(held, [1, 2, 6])
        self.assertEqual(offsets[-1], -260)
        self.assertTrue(all(row["minimum_hop_ps"] > 0 for row in archive["cases"]))
        stronger = archive["cases"][-1]
        self.assertEqual(stronger["final_advance_ps"], 312)
        for run in stronger["burst"].values():
            self.assertTrue(run["passed"])
            self.assertEqual(run["outside_table"], 0)
            self.assertEqual(run["bits"], 409600)
        measured = json.loads((self.folder / "stretch.json").read_bytes())
        src = model.PHYSICAL / "tree" / measured["file"]
        self.assertEqual(measured["source_sha256"], sha256(src.read_bytes()).hexdigest())
        self.assertEqual(measured["burst_sha256"], archive["burst_sha256"])
        self.assertEqual(measured["negative_hops"], 12)
        for label, run in measured["burst"].items():
            self.assertTrue(run["passed"])
            self.assertEqual(run["good"], 10240)
            self.assertTrue(measured["extended"][label]["passed"])
        layout = json.loads((self.folder / "stretch_layout.json").read_bytes())
        src = model.PHYSICAL / "tree" / layout["file"]
        self.assertEqual(layout["source_sha256"], sha256(src.read_bytes()).hexdigest())
        self.assertEqual(layout["burst_sha256"], archive["burst_sha256"])
        self.assertEqual(layout["burst"]["fitted"]["errors"], {"overlap": 7605})


if __name__ == "__main__":
    unittest.main()
