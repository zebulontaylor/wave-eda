"""Exercise gate timing semantics, blind inference boundaries and archived failures."""

import gzip
import json
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from ..native import digest, words
from .routed.read_grid import LAYOUTS, OPERANDS, comparison

HERE = Path(__file__).resolve().parent
HAS_MODEL = bool(find_spec("torch") and find_spec("numpy"))
if HAS_MODEL:
    import numpy as np
    import torch

    from . import predict
    from .clock import spine, unpack
    from .metrics import confusion, errors
    from .model import Samples, conducting
    from .routed import holdout, majority, pulses, rail_state, registered
    from .routed.portable import restore
    from .routed.probe import reduce
    from .routed.tensor import TensorOps
    from .routed.triage import preserve_coupling, repeated


def read(name):
    return json.loads((HERE / name).read_bytes())


class Evidence(unittest.TestCase):
    def test_missing_pulses_and_resets_remain_separate(self):
        cases = read("results.json")["cases"]
        for name, count in (("tt440", 12), ("tail430", 27)):
            row = cases[name]
            self.assertEqual(row["missing"] + row["runt"], count)
            self.assertEqual(row["probe"]["transfer"]["warnings"]["false_safe"], 0)
        weak = cases["tail440_witness"]
        self.assertEqual(weak["probe"]["transfer"]["misses"], [[1231, 2]])
        self.assertIsNone(weak["probe"]["observed_q_ps"])
        self.assertTrue(weak["q_faults"])
        reset = cases["tail460_witness"]
        self.assertEqual(reset["reset_pairs"], 4)
        self.assertEqual(reset["probe"]["transfer"]["warnings"]["bad"], 0)
        self.assertEqual(reset["probe"]["transfer"]["reads"]["false_safe"], 3)
        self.assertFalse(read("relay.json")["tail460"]["reset"])

    def test_separate_recovery_split(self):
        rows = read("results.json")["recovery"]["long_input"].values()
        total = lambda key, field: sum(row[key][field] for row in rows)
        self.assertEqual(total("reset_transfer", "bad"), 367)
        self.assertEqual(total("reset_transfer", "false_safe"), 3)
        self.assertEqual(total("reset_5ps", "false_safe"), 0)
        self.assertLess(
            total("reset_5ps", "false_reject"), total("reset_prior", "false_reject")
        )

    def test_frozen_routed_edges(self):
        rows = read("routed/results.json")["cases"]
        for file in (HERE / "routed").glob("*_forecast.json"):
            with self.subTest(case=file.stem):
                row = rows[file.stem.removesuffix("_forecast")]
                frozen = read(file)
                for key in ("prior", "routed"):
                    self.assertEqual(
                        row[key]["edges_fs_sha256"], frozen[key]["edges_fs_sha256"]
                    )
                    self.assertEqual(row[key]["q_ps"], frozen[key]["q_ps"])
                self.assertEqual(
                    row["probe"]["samples_sha256"], frozen["probe"]["samples_sha256"]
                )
                self.assertEqual(
                    row["electrical"]["samples_sha256"], row["full"]["samples_sha256"]
                )

    def test_no_same_period_anchor(self):
        anchor = read("routed/tile680_coupled_anchor.json")
        self.assertNotEqual(anchor["case"], anchor["reference"])
        rows = read("routed/results.json")["cases"]
        target = rows[anchor["case"]]
        prior = rows[anchor["reference"]]
        self.assertEqual(target["spef_sha256"], prior["spef_sha256"])
        self.assertEqual(anchor["reference_sha256"], prior["full"]["samples_sha256"])
        self.assertEqual(
            anchor["q_ps"],
            [
                round(a + b - c, 3)
                for a, b, c in zip(
                    target["routed"]["q_ps"],
                    prior["observed_q_ps"],
                    prior["routed"]["q_ps"],
                    strict=True,
                )
            ],
        )

    def test_interpolation_between_measured_periods(self):
        rows = read("routed/results.json")["cases"]
        lo, hi = (rows[f"tile{x}_coupled"] for x in (640, 680))
        plan = read("routed/tile650_coupled_plan.json")
        self.assertEqual(
            plan["reference_sha256"],
            [row["full"]["samples_sha256"] for row in (lo, hi)],
        )
        q = [
            round(0.75 * a + 0.25 * b, 3)
            for a, b in zip(lo["observed_q_ps"], hi["observed_q_ps"], strict=True)
        ]
        self.assertEqual(q, plan["q_ps"])
        a, b = (r["electrical"]["worst_reset"] for r in (lo, hi))
        self.assertEqual(a["pin"], b["pin"])
        self.assertEqual(a["pulse_index"], b["pulse_index"])
        self.assertEqual(
            round(0.75 * a["volts"] + 0.25 * b["volts"], 5), plan["linear_v"]
        )
        self.assertEqual(
            round(a["volts"] ** 0.75 * b["volts"] ** 0.25, 5), plan["log_interp_v"]
        )
        self.assertLess(plan["log_interp_v"], 0.18)
        self.assertGreater(plan["linear_v"], 0.18)

    def test_fixed_layout_forecasts(self):
        rows = read("routed/results.json")["cases"]
        for case in ("guide640", "matched600", "matched560"):
            plan = read(f"routed/{case}_coupled_plan.json")
            score = read(f"routed/{case}_coupled_observed.json")
            baseline = rows[plan["reference"]]
            self.assertEqual(
                plan["reference_sha256"], baseline["full"]["samples_sha256"]
            )
            self.assertNotEqual(plan["reference_sha256"], score["source_sha256"])
            self.assertNotEqual(plan["spef_sha256"], baseline["spef_sha256"])
            self.assertTrue(score["read_guard"])
            self.assertIn("timing_peak", plan["warnings"])
            self.assertEqual(score["electrical"] == "pass", case == "guide640")
            errors = score["timing_error_ps"]
            self.assertLess(
                errors["transfer"]["outputs"][0][1],
                errors["copy_reference"]["outputs"][0][1],
            )
            expected = [
                round(a - b, 3)
                for a, b in zip(plan["q_ps"], score["observed_q_ps"], strict=True)
            ]
            self.assertEqual(expected, errors["transfer"]["q_endpoint_error_ps"])

    def test_fixed_long_contexts(self):
        stream = words({"inputs": list(range(64))})
        for name in ("tile650", "tile680", "guide640"):
            full = read(f"routed/{name}_stream.json")
            pairs = read(f"routed/{name}_pairs.json")
            burst = read(f"routed/{name}_extremes_plan.json")
            self.assertEqual(full["word_sha256"], digest(stream))
            self.assertEqual(full["edges"], 2 * 1224 * len(stream))
            self.assertTrue(full["same_rounded_fs"])
            self.assertTrue(pairs["same_rounded_fs"])
            self.assertEqual(pairs["coverage"]["covered"], 33440)
            self.assertEqual(pairs["coverage"]["incomplete_cells"], 0)
            self.assertEqual(burst["reference_sha256"], full["reference_sha256"])
            short = [int(w, 16) for w in burst["words_hex"]]
            self.assertEqual(digest(short), burst["word_sha256"])
            for row in burst["contexts"].values():
                j, k = row["long_index"], row["burst_index"]
                previous = 3 if name == "tile650" else 2
                self.assertEqual(
                    stream[j - previous : j + 1], short[k - previous : k + 1]
                )
                if "long_edges_ps" in row:
                    self.assertEqual(row["long_edges_ps"], row["burst_edges_ps"])
            self.assertEqual(full["reset"]["volts"], burst["reset"]["volts"])
            if name != "tile650":
                self.assertEqual(full["q_ps"], burst["q_ps"])

    def test_ranked_targets(self):
        rows = read("routed/triage.json").values()
        self.assertEqual(sum(row["gates"] for row in rows), 9196)
        self.assertEqual(sum(len(row["failed"]) for row in rows), 15)
        for row in rows:
            base = set(row["original"])
            size = len(row["expanded"])
            for key in ("expanded", "by_load", "by_gap"):
                self.assertTrue(base.issubset(row[key]))
                self.assertEqual(size, len(set(row[key])))
            self.assertEqual(
                row["missed_expanded"],
                sorted(set(row["failed"]) - set(row["expanded"])),
            )
        for keys, total, hits in (
            (("original",), 22, 4),
            (("expanded",), 191, 8),
            (("by_gap",), 191, 10),
            (("by_load",), 191, 12),
            (("by_gap", "by_load"), 356, 14),
        ):
            plans = [{i for key in keys for i in r[key]} for r in rows]
            self.assertEqual(sum(map(len, plans)), total)
            self.assertEqual(
                sum(
                    len(set(row["failed"]) & plan)
                    for row, plan in zip(rows, plans, strict=True)
                ),
                hits,
            )

    def test_matched_reset_undershoot(self):
        for period in (600, 560):
            result = read(f"routed/matched{period}_coupled_observed.json")
            diagnostic = result["at_worst_reset"]
            self.assertLess(diagnostic["reference"]["trough_v"], 0)
            self.assertEqual(diagnostic["forecast"]["trough_v"], 0)
            self.assertEqual(
                diagnostic["target"]["trough_v"], result["worst_reset"]["volts"]
            )
            self.assertGreater(diagnostic["target"]["trough_v"], 0.18)

    def test_neighbor_transfer(self):
        source = read("routed/tile680_extremes_observed.json")
        srcplan = read("routed/tile680_extremes_plan.json")
        plan = read("routed/tile650_neighbor_plan.json")
        transfer = plan["transfer"]
        self.assertEqual(srcplan["deck_sha256"], source["deck_sha256"])
        self.assertEqual(transfer["reference_sha256"], source["samples_sha256"])
        self.assertEqual(srcplan["words_hex"][-4:], plan["words_hex"][-4:])
        self.assertEqual(transfer["reference_v"], source["worst_reset"]["volts"])
        ratio = transfer["new_gap_ps"] / transfer["old_gap_ps"]
        self.assertAlmostEqual(
            0.9 * (transfer["reference_v"] / 0.9) ** ratio,
            transfer["transferred_v"],
            places=5,
        )
        self.assertFalse(transfer["reset"])

    def test_layout_read_grid(self):
        rows = comparison(LAYOUTS)
        self.assertEqual(
            rows["layout_transfer"],
            {"unsafe": 129, "safe": 54, "false_safe": 0, "false_reject": 2},
        )
        self.assertEqual(rows["copy_reference"]["false_reject"], 28)
        self.assertEqual(rows["dot_fit"]["false_safe"], 27)

    def test_operand_grid(self):
        rows = comparison(OPERANDS)
        self.assertEqual(
            rows["without_adjustment"],
            {"unsafe": 199, "safe": 45, "false_safe": 19, "false_reject": 4},
        )
        self.assertEqual(
            rows["with_adjustment"],
            {"unsafe": 199, "safe": 45, "false_safe": 2, "false_reject": 2},
        )

    def test_electrical_veto(self):
        guide = read("routed/guide640_extremes_observed.json")
        middle = read("routed/guide640_midpoint.json")
        self.assertEqual(guide["samples_sha256"], middle["samples_sha256"])
        for row in (guide, middle):
            self.assertFalse(row["capture"]["inside"])
            self.assertIn("q18", row["capture"]["trials"][0]["failure"])
        neighbor = read("routed/tile650_neighbor_observed.json")
        for row in (guide["alternate"], neighbor):
            self.assertTrue(row["capture"]["inside"])
            self.assertEqual(row["verdict"], "fail")
            self.assertEqual(row["errors"], {"data_overlap": 1, "sink_overlap": 2})
        self.assertEqual(guide["worst_reset"]["pin"], "n331")
        self.assertEqual(neighbor["worst_reset"]["pin"], "n574")
        state = read("routed/rail_state_observed.json")
        self.assertEqual(state["tile650_neighbor"]["conditional"]["false_safe"], 0)
        self.assertEqual(state["guide640_extremes"]["conditional"]["false_safe"], 2)

    def test_expanded_cut(self):
        cut = read("routed/matched600_coupled_expanded.json")
        self.assertNotIn(149, cut["original"])
        self.assertIn(149, cut["expanded"])
        self.assertEqual(cut["worst"]["gate"], 149)
        self.assertEqual(cut["worst"]["pulse_index"], 3)
        self.assertGreater(cut["worst"]["volts"], 0.18)

    def test_matched_period_transfer(self):
        ref = read("routed/guide640_extremes_observed.json")
        plan = read("routed/guide660_extremes_plan.json")
        measured = read("routed/guide660_extremes_observed.json")
        self.assertEqual(
            plan["words_hex"], read("routed/guide640_extremes_plan.json")["words_hex"]
        )
        self.assertEqual(plan["reference_sha256"], ref["samples_sha256"])
        self.assertEqual(plan["deck_sha256"], measured["deck_sha256"])
        self.assertFalse(plan["reset"])
        ratio = plan["after"]["volts"][-1] / plan["before"]["volts"][-1]
        self.assertAlmostEqual(
            plan["ratio_v"], ratio * ref["worst_reset"]["volts"], places=5
        )
        self.assertEqual(measured["verdict"], "pass")
        self.assertTrue(measured["capture"]["inside"])
        self.assertLess(measured["observed_v"][-1], 0.18)
        for trial in measured["alternates"].values():
            self.assertEqual(trial["verdict"], "pass")
            self.assertTrue(trial["capture"]["inside"])
        for row in measured["quality"].values():
            self.assertEqual(row["observed_rises"], row["expected_rises"])
            self.assertLess(row["max_reset"]["volts"], 0.18)
            self.assertGreaterEqual(row["min_peak"]["volts"], 1.62)

    def test_routed_reset_controls(self):
        reset = read("routed/reset.json")
        self.assertTrue(reset["dot640_coupled"]["reset"])
        self.assertFalse(reset["dot620_coupled"]["reset"])
        self.assertEqual(
            reset["dot620_coupled"]["gate"], reset["dot640_coupled"]["gate"]
        )


@unittest.skipUnless(HAS_MODEL, "requires NumPy and PyTorch")
class Transfer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        torch.set_num_threads(1)

    def test_last_conducting_branch(self):
        # Both low-side branches conduct. The one that arrived last releases last.
        a, b = conducting(
            "sand",
            np.array([[0, 0], [1, 1]]),
            np.array([[2, 3], [2, 3]]),
            np.array([[10, 12], [10, 12]]),
        )
        self.assertEqual(a.tolist(), [2, 3])
        self.assertEqual(b.tolist(), [12, 10])
        a, b = conducting(
            "smaj",
            np.array([[1, 1, 1], [1, 1, 0]]),
            np.array([[2, 3, 4], [2, 3, 4]]),
            np.array([[10, 14, 12], [10, 14, 12]]),
        )
        self.assertEqual(a.tolist(), [3, 3])
        self.assertEqual(b.tolist(), [12, 10])

    def test_guard_and_repeat(self):
        bits = np.array([[0, 1, 1, 0]])
        edges = np.array([[[0, 0], [100, 150], [500, 600], [50, 100]]])
        rx = np.array([[5, 25], [10, 20]])
        self.assertEqual(predict.q_band(bits, edges, 500, [0], rx), [120, 555])
        self.assertEqual(predict.q_band(bits, edges, 500, [0], rx, 1), [120, 555])
        self.assertTrue(predict.guarded([100, 140], 120))
        self.assertFalse(predict.guarded([100.001, 140], 120))
        self.assertFalse(predict.guarded([100, None], 120))

    def test_lower_load_discharge(self):
        prior = {"source": {"period_ps": 100}, "supply_v": 1.8}
        gate = np.array([[[20.0, 80.0], [20.0, 80.0]]])
        bits = np.zeros((1, 2), dtype=int)
        before = np.array([[0.2]])
        with patch.object(
            holdout, "loads", side_effect=[np.full((1, 2), 20), np.full((1, 2), 5)]
        ):
            faster = holdout.projected_lows(prior, prior, bits, gate, gate, before)
        self.assertAlmostEqual(faster.item(), 0.2**2 / 0.9)
        with patch.object(holdout, "loads", return_value=np.full((1, 2), 20)):
            unchanged = holdout.projected_lows(prior, prior, bits, gate, gate, before)
        self.assertAlmostEqual(unchanged.item(), 0.2)

    def test_portable_replays(self):
        for name in ("tile650", "tile680", "guide640"):
            plan = read(f"routed/{name}_extremes_plan.json")
            burst = [int(w, 16) for w in plan["words_hex"]]
            model = restore(name)
            bits, data = model.replay(burst)
            result = model.assess(burst, bits, data)
            self.assertEqual(result, {k: plan[k] for k in result})
        with self.assertRaisesRegex(ValueError, "unsigned"):
            model.replay([0, -1])
        bits, data = model.replay([0, 0])
        quiet = model.assess([0, 0], bits, data)
        self.assertFalse(quiet["q_guard"])
        self.assertIsNone(quiet["next_change"])
        self.assertNotEqual(quiet["prediction"], "pass")

    def test_distinct_repeated_rails(self):
        graph = {
            "nodes": [
                {"id": i, "op": op}
                for i, op in enumerate(("smaj", "smaj", "smaj", "sbuf"))
            ]
        }
        bits = np.array([[0, 1, 1], [0, 0, 0], [1, 0, 1], [0, 0, 1]])
        gaps = np.array([[1, 20], [10, 11], [2, 3], [100, 5]])
        self.assertEqual(
            repeated(graph, bits, gaps),
            {"smaj": [[1, 1, 10], [0, 2, 20]], "sbuf": [[3, 1, 100]]},
        )

    def test_state_reset_replays(self):
        frozen = read("routed/rail_state_plan.json")
        parameters = json.loads(gzip.decompress(rail_state.ARCHIVE.read_bytes()))
        for case, expected in frozen.items():
            with self.subTest(case=case):
                got, levels, _ = rail_state.forecast(case, parameters)
                self.assertEqual(expected, got)
                for y in levels.values():
                    self.assertTrue(np.isfinite(y).all())
        known = read("routed/rail_state_observed.json")
        for case, row in known.items():
            for key in ("pooled", "conditional"):
                hits = row["failed"] - row[key]["false_safe"]
                self.assertEqual(
                    hits + row[key]["false_reject"], frozen[case][key]["warnings"]
                )
                count = len(rail_state.data_words(case)) - 1
                self.assertEqual(row["intervals"], 1224 * count)

    def test_prioritized_majorities(self):
        evidence = read("routed/majority_observed.json")
        plans = read("routed/majority_plan.json")
        for case, plan in plans.items():
            self.assertEqual(majority.case_ranks(case)[2], plan)
        proof = evidence["guide640_extremes"]
        first = plans["guide640_extremes"]["first_two"]
        self.assertEqual(first["loaded_gap"], [[331, 8], [331, 7]])
        self.assertEqual([row[:2] for row in proof["failed"]], first["loaded_gap"])
        self.assertGreater(proof["worst_rank"]["short_gap"], 200)

    def test_pulse_evidence(self):
        for case in pulses.CASES:
            raw = read(f"routed/{case}_pulses.json")
            measured = read(f"routed/{case}_observed.json")
            self.assertEqual(raw["samples_sha256"], measured["samples_sha256"])
            for row in raw["rows"].values():
                values = [max(a, b) for _, a, b in row["time_ps_n_v_t_v"]]
                self.assertEqual(min(values), values[row["trough_sample"]])
                self.assertAlmostEqual(row["trough_v"], min(values), places=5)
        self.assertEqual(pulses.chart(), (HERE / "routed/reset.svg").read_text())

    def test_registered_predictions(self):
        full = read("routed/registered624_stream.json")
        model, params = registered.calibrated()
        data = words(model.circuit["graph"])
        self.assertEqual(full["word_sha256"], digest(data))
        self.assertEqual(full["comparison"]["edges"], 2 * 1224 * len(data))
        self.assertTrue(full["comparison"]["same_rounded_fs"])
        self.assertEqual(sum(map(sum, params["seen"])), 118)
        for label in ("stress", "extremes"):
            plan = read(f"routed/registered624_{label}_plan.json")
            sequence = [int(w, 16) for w in plan["words_hex"]]
            self.assertEqual(plan["drain"], 3)
            self.assertEqual(sequence[-3:], [sequence[-4]] * 3)
            predicted, _ = registered.forecast(model, params, sequence)
            self.assertEqual(predicted, {k: plan[k] for k in predicted})
            for metric, idx in (("setup", 3), ("hold", 2)):
                edge = predicted["capture"][metric]
                self.assertEqual(edge["clock_index"], edge["launch"] + idx)
            if label == "stress":
                j = full["capture"]["hold"]["launch"]
                self.assertEqual(sequence[3:6], data[j - 2 : j + 1])
                self.assertEqual(
                    plan["capture"]["hold"]["margin_ps"],
                    full["capture"]["hold"]["margin_ps"],
                )
            else:
                for target in plan["contexts"].values():
                    j, k = target["index"], target["burst"]
                    self.assertEqual(sequence[k - 2 : k + 1], data[j - 2 : j + 1])
                self.assertEqual(
                    plan["capture"]["setup"]["margin_ps"],
                    full["capture"]["setup"]["margin_ps"],
                )
                for key in ("pooled", "conditional"):
                    self.assertEqual(
                        plan["reset"][key]["worst"],
                        full["reset"][key]["worst"] | {"pulse_index": 5},
                    )
                self.assertEqual(plan["reset"]["pooled"]["warnings"], 1)
                self.assertEqual(plan["reset"]["conditional"]["warnings"], 0)

    def test_registered_hold_launch(self):
        model, params = registered.calibrated()
        bits, data = model.replay([0, 2**64 - 1, 0])
        measurements = registered.margins(model, params, bits, data)
        target = measurements["hold"]
        data[target["gate"], target["launch"], 0] -= target["margin_ps"] + 1
        next_result = registered.margins(model, params, bits, data)["hold"]
        self.assertEqual(next_result["margin_ps"], -1)
        self.assertGreater(next_result["warnings"], 0)

    def test_local_coupling(self):
        cut = {"deck": "Crc1 a 0 4f\nCrc2 b 0 6f\n.control\n.endc\n.end\n"}
        full = {"deck": "Crc3 a b 3f\nCrc4 a 0 1f\nCrc5 c b 3f\nCrc6 c 0 2f"}
        result = preserve_coupling(cut, full)
        self.assertEqual(result["coupling_caps"], 1)
        self.assertIn("Crc3 a b 3f", result["deck"])
        self.assertIn("Crc5 b 0 3f", result["deck"])
        self.assertNotIn("Crc6", result["deck"])
        with self.assertRaisesRegex(ValueError, "capacitance mismatch"):
            preserve_coupling(cut, {"deck": full["deck"].replace("3f", "1f")})

    def test_replay_features_match_tensor_backend(self):
        rng = np.random.default_rng(1)
        for op, n in (("sand", 2), ("smaj", 3), ("sxor3", 3), ("sbuf", 1)):
            pins = rng.integers(2, size=(5, 11, n))
            pulses = rng.uniform(0, 50, size=(*pins.shape, 2)) + np.array(
                [100.0, 250.0]
            )
            assist = rng.uniform(0, 50, size=(5, 11, 2)) + np.array([90.0, 270.0])
            args = (pins, pulses, assist, np.arange(5) % 3)
            x = Samples(*args, 480).features(op, 3)
            y = Samples(*[torch.as_tensor(a) for a in args], 480).features(
                op, 3, TensorOps("cpu")
            )
            for expected, actual in zip((*x[0], *x[1:]), (*y[0], *y[1:]), strict=True):
                np.testing.assert_allclose(expected, actual.numpy(), atol=1e-12)

    def test_missing_edges(self):
        delta = np.array([[[1, 2], [np.nan, np.nan], [8, 9], [4, 7]]])
        self.assertEqual(errors(delta)[3], [1, 5.0, 5.0])
        self.assertEqual(errors(delta[:, :3])[3], [0, None, None])
        r = confusion(np.array([True, False, True]), np.array([False, True, False]))
        self.assertEqual((r["false_safe"], r["false_reject"]), (1, 2))

    def test_pre_simulation_inputs(self):
        real_load = predict.load

        def restricted(file):
            if file.name not in (
                "tt480.json",
                "tt.json",
                "probes.json",
                "tail480_witness_plan.json",
            ):
                raise AssertionError(file)
            return real_load(file)

        with patch.object(predict, "load", restricted):
            self.assertEqual(predict.blind("tail480"), read("forecast.json")["tail480"])
        d = predict.circuit("tail480")
        self.assertNotIn("Xtx", spine(d)["deck"])
        with self.assertRaisesRegex(ValueError, "wrong timing probe"):
            unpack(d, read("probes.json")["tt480"])

    def test_coupling_at_probe_boundary(self):
        deck = """Xspine clk f0 vdd inv
Xtx0 d0 f0 t0 n0 vdd surf_tx
Xg1 t0 n0 f1 t1 n1 vdd sbuf
Rrc1 t0 pin_xg1_at 1
Crc1 t0 n0 3f
Crc2 t1 pin_xg1_at 4f
Crc3 t1 n1 5f
.control
.endc
.end
"""
        d = {
            "deck": deck,
            "pins": {"leaves": [["f0"], ["f1"]]},
            "graph": {"inputs": [0]},
        }
        result = reduce(d)["deck"]
        self.assertIn("Crc1 t0 n0 3f", result)
        self.assertIn("Crc2 pin_xg1_at 0 4f", result)
        self.assertNotIn("Crc3", result)
        self.assertNotIn("Xg1 ", result)
        self.assertIn("Cloadpin_xg1_at pin_xg1_at 0 3f", result)

    def test_registered_reset_veto(self):
        for label in ("stress", "extremes"):
            stem = "routed/registered624_" + label
            measured = read(stem + "_observed.json")
            self.assertFalse(measured["passed"])
            self.assertEqual(measured["errors"]["data_overlap"], 4)
            self.assertEqual(set(measured["registered_read_errors"].values()), {0})
            self.assertGreater(min(measured["output"]["margin_ps"].values()), 0)
            sensor = read(stem + "_majority_observed.json")
            self.assertEqual(sensor["samples_sha256"], measured["samples_sha256"])
            self.assertEqual(sensor["worst_gate_rank"]["input_reserve"], 1)
            self.assertGreater(min(sensor["first_two_v"]["loaded_gap"]), 0.18)
            self.assertGreater(min(sensor["first_two_v"]["input_reserve"]), 0.18)
            self.assertLess(sensor["predicted_v"]["conditional"], 0.18)
        bundle = json.loads(
            gzip.decompress(
                (HERE / "routed/registered624_extremes_pins.json.gz").read_bytes()
            )
        )
        self.assertEqual(
            bundle["physical"]["samples_sha256"], measured["samples_sha256"]
        )
        self.assertEqual(
            registered.sha256(bundle["pins_json"].encode()).hexdigest(),
            measured["events_sha256"],
        )

    def test_compiled_graph(self):
        from .compiled import graph_score
        from .compiled.screen import Screen

        graph = {
            "name": "renamed",
            "inputs": [0, 1],
            "nodes": [
                {
                    "op": "sand",
                    "args": [0, 1],
                    "invert": [True, False],
                    "id": 2,
                    "level": 1,
                },
                {
                    "op": "sxor",
                    "args": [0, 1],
                    "invert": [True, True],
                    "id": 3,
                    "level": 1,
                },
            ],
            "depth": 1,
            "outputs": [2, 3],
            "output_invert": [True, False],
        }
        static = graph_score(graph)
        self.assertEqual(static[2], 4)
        model = Screen(graph)
        rows = [(0, 1), (1, 3), (2, 2), (3, 1), (2, 2)]
        report, data = model.evaluate(rows)
        self.assertEqual(data.shape, (4, 5, 2))
        self.assertTrue(report["input_gap"]["ps"] > 0)
        self.assertEqual(model.evaluate(rows, read=1)[0]["prediction"], "fail")
        self.assertEqual(model.evaluate([(0, 1)] * 2)[0]["prediction"], "unknown")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            model.evaluate([(0, 1), (1, 1)])
        with self.assertRaisesRegex(ValueError, "polarity"):
            Screen(graph | {"output_invert": [False]})
        if torch.cuda.is_available():
            cmp, other = model.evaluate(rows, device="cuda")
            self.assertEqual(cmp, report)
            np.testing.assert_allclose(other, data, rtol=0, atol=1e-7)

    def test_compiled_holdouts(self):
        plans = read("compiled/forecast.json")
        scores = read("compiled/observed.json")
        self.assertEqual(set(plans), set(scores))
        misses = rejects = improved = 0
        for case, r in scores.items():
            prediction = plans[case]["pooled"]["prediction"]
            rejects += prediction == "fail" and r["verdict"] == "pass"
            misses += prediction == "pass" and r["verdict"] == "fail"
            if "local" in r:
                self.assertNotEqual(
                    r["samples_sha256"], plans[case]["local"]["training_sha256"]
                )
                self.assertFalse(plans[case]["local"]["same_calibration_words"])
                self.assertLess(
                    r["local"]["outputs"][0][1], r["pooled"]["outputs"][0][1]
                )
                improved += 1
        self.assertEqual((misses, rejects, improved), (0, 1, 9))
