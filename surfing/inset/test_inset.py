"""Pin down the compact gate semantics, residuals and rejected bursts."""

import json
import unittest
from hashlib import sha256
from importlib.util import find_spec

from .samples import HERE, PHYSICAL, circuit, connected, path

if find_spec("torch"):
    import torch

    from .model import FLOAT, branch, fit, isolated_batch, transmitters
    from .report import assess, measured_q, validate


def archive(case):
    return json.loads((HERE / f"{case}_results.json").read_bytes())


class Evidence(unittest.TestCase):
    def test_decks_and_inputs(self):
        for file in HERE.glob("*_results.json"):
            case = file.stem.removesuffix("_results")
            with self.subTest(case=case):
                d = circuit(case)
                result = archive(case)
                record = json.loads(path(case).read_bytes())
                self.assertEqual(record["deck_sha256"], sha256(d["deck"].encode()).hexdigest())
                self.assertEqual(result["graph_sha256"], connected.fused.graph_hash(d["graph"]))
                self.assertEqual(
                    result["validation"]["connected"]["samples_sha256"], record["samples_sha256"]
                )
                for name, signature in result["inputs_sha256"].items():
                    self.assertEqual(
                        signature, sha256((HERE.parents[2] / name).read_bytes()).hexdigest()
                    )
                self.assertEqual(result["coverage"]["covered"], result["coverage"]["total"])
                self.assertEqual(result["long"]["arithmetic_bits"], 409600)
                self.assertEqual(result["long"]["reads"][0]["wrong_index"], 409600)
                self.assertGreater(result["long"]["launch"][0]["before"]["worst"]["ps"], 0)

    def test_witness_measurements(self):
        from .witness import drive

        for file in HERE.glob("*_witness_samples.json"):
            with self.subTest(file=file.name):
                stem = file.stem.removesuffix("_samples")
                case = stem.removesuffix("_witness")
                plan = json.loads((HERE / f"{stem}_plan.json").read_bytes())
                measurement = json.loads((HERE / f"{stem}.json").read_bytes())
                sample = json.loads(file.read_bytes())
                burst = [int(w, 16) for w in plan["words_hex"]]
                d = drive(case, burst)
                self.assertEqual(plan["deck_sha256"], sha256(d["deck"].encode()).hexdigest())
                self.assertEqual(measurement["source"], d["source"])
                self.assertEqual(sample["words"], burst)
                for key in ("graph_sha256", "samples_sha256", "includes_sha256", "deck_sha256"):
                    self.assertEqual(sample[key], measurement[key])
                for side, item in plan["selected"].items():
                    row = measurement["selected"][side]
                    i, j = item["gate"], item["trial_index"]
                    start, stop = sample["data_fs"][i][j]
                    actual = row["observed"]
                    if [start, stop] == [-1, -1]:
                        self.assertEqual(actual, [])
                    else:
                        self.assertEqual(actual[0][:2], [start / 1000, (stop - start) / 1000])
                self.assertEqual(measurement["reads"][0]["cycles"], 2)
                for read in measurement["reads"]:
                    if read["passed"]:
                        self.assertEqual(len(read["q"]), 8)
                        guards = []
                        for root, item in zip(measurement["root_ps"], read["q"], strict=True):
                            self.assertLess(item["stable_ps"][0], item["time_ps"])
                            self.assertGreater(item["stable_ps"][1], item["time_ps"])
                            delay = read["cycles"] * sample["period_ps"] + read["shift_ps"]
                            self.assertEqual(item["time_ps"], root + delay)
                            guards.append([abs(edge - item["time_ps"]) for edge in item["stable_ps"]])
                        self.assertEqual(
                            read["guard_ps"], [round(min(side), 3) for side in zip(*guards)]
                        )
                    else:
                        self.assertEqual(len(read["samples"]), 8)

    def test_correct_word_without_guard(self):
        measurement = json.loads((HERE / "tail480_witness.json").read_bytes())
        self.assertFalse(measurement["accepted"])
        self.assertEqual(measurement["failure"]["kind"], "guard")
        guards = {
            trial["cycles"] * 480 + trial["shift_ps"]: trial["guard_ps"]
            for trial in measurement["reads"]
            if trial["passed"]
        }
        self.assertEqual(guards[1500], [5, 87.5])
        self.assertEqual(guards[1538], [43, 49.5])
        self.assertEqual(guards[1540], [45, 47.5])

    def test_reset_failure_despite_common_q(self):
        record = json.loads((HERE / "tail460_witness.json").read_bytes())
        self.assertFalse(record["accepted"])
        self.assertEqual(record["failure"]["kind"], "reset")
        self.assertEqual(record["data_gaps"]["missed_reset"], {"sbuf": 17})
        readings = {q["cycles"] * 460 + q["shift_ps"]: q for q in record["reads"]}
        self.assertEqual(readings[1500]["samples"][2]["unsettled_mask"], 1 << 18)
        self.assertEqual(readings[1520]["guard_ps"], [7.5, 47.5])
        self.assertEqual(readings[1540]["guard_ps"], [27.5, 27.5])
        nominal = PHYSICAL / "lean/traces/tail3_w095_inset_gds_tt_460_d70_s120.json"
        six = json.loads(nominal.read_bytes())
        d = 460 * six["read_cycles"] + six["read_shift_ps"]
        a, b = record["aperture"]["guarded_read_ps"]
        shared = [max(a, d - six["guard_ps"][0] + 20), min(b, d + six["guard_ps"][1] - 20)]
        self.assertEqual(shared, [1532.5, 1542.5])

    def test_measured_receiver_limits(self):
        from .witness import receiver_inputs

        case = "tail440"
        graph = circuit(case)["graph"]
        samples = json.loads(path(case).read_bytes())
        actual = receiver_inputs(graph, samples)
        self.assertEqual(actual["width"]["below_limit"], 0)
        self.assertEqual(actual["gap"]["count"], 200)
        self.assertEqual(actual["gap"]["below_limit"], 28)
        self.assertEqual(actual["gap"]["min_ps"], 90.941)
        # An absent pulse removes both neighboring gap measurements.
        samples["data_fs"][graph["outputs"][0]][1] = [-1, -1]
        actual = receiver_inputs(graph, samples)
        self.assertEqual(actual["width"]["count"], 239)
        self.assertEqual(actual["gap"]["count"], 198)

    def test_runt_reaches_wrong_q(self):
        measurement = json.loads((HERE / "tail440_witness.json").read_bytes())
        sample = json.loads((HERE / "tail440_witness_samples.json").read_bytes())
        self.assertFalse(measurement["accepted"])
        self.assertEqual(measurement["failure"]["nodes"], ["t1231"])
        self.assertEqual(sample["pulse_failures"]["runt"], [[1231, 2, 1.33475]])
        self.assertEqual(sample["rx_fs"], [])
        self.assertEqual(len(sample["pulse_failures"]["q_transitions"]), 2)
        self.assertEqual(measurement["data_gaps"]["missed_reset"], {"sbuf": 24, "smaj": 4})
        self.assertEqual(len(sample["pulse_failures"]["reset"]), 6)
        for trial in measurement["reads"][2:]:
            self.assertFalse(trial["passed"])
            self.assertEqual([q["wrong_mask"] for q in trial["samples"]], [0, 0, 1 << 18, 0, 0, 0, 0, 0])
            self.assertFalse(any(q["unsettled_mask"] for q in trial["samples"]))

    def test_tail_read_controls(self):
        case = "tail480"
        result = archive(case)
        source = PHYSICAL / "lean/traces/tail3_w095_inset_gds_tt_480_d70_s100.json"
        raw = json.loads(source.read_bytes())
        self.assertEqual(result["validation"]["connected"]["samples_sha256"], raw["samples_sha256"])
        roots = raw["edges"]["clk"]["rise_ps"]
        for point in (1538, 1540):
            samples = [
                (root + point - q["stable_ps"][0], q["stable_ps"][1] - root - point)
                for root, q in zip(roots, raw["q"], strict=True)
            ]
            self.assertGreaterEqual(min(min(a, b) for a, b in samples), 20)
            for stream in ("long", "pairs"):
                (trial,) = (r for r in result[stream]["reads"] if r["read_ps"] == point)
                self.assertEqual(trial["wrong_index"], 0)
                self.assertEqual(trial["within_20ps_guard"], 0)
        lower, upper = result["long"]["windows"]["shared"]["guarded_ps"]
        self.assertGreater(lower, upper)


@unittest.skipUnless(find_spec("torch"), "needs PyTorch for the event model")
class Model(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        previous = torch.get_num_threads()
        cls.addClassCleanup(torch.set_num_threads, previous)
        torch.set_num_threads(2)
        cls.g = circuit("tt480")["graph"]
        cls.record = json.loads(path("tt480").read_bytes())
        cls.cells = json.loads((PHYSICAL / "lean_fitted/tt.json").read_bytes())
        cls.model, _ = fit(cls.g, cls.record, cls.cells, 6)
        cls.tx = transmitters(cls.g, cls.record, 6)

    def test_enabling_branch(self):
        def check(op, bits, rise, fall, expected):
            result = branch(
                op, torch.tensor(bits), torch.tensor(rise, dtype=FLOAT), torch.tensor(fall, dtype=FLOAT)
            )
            self.assertEqual(tuple(x.item() for x in result), expected)

        check("sand", [1, 0], [40, 10], [70, 90], (0, 10, 90))
        check("sand", [0, 0], [40, 10], [70, 90], (0, 10, 90))
        check("sand", [1, 1], [40, 10], [70, 90], (1, 40, 70))
        check("smaj", [1, 1, 1], [40, 10, 20], [70, 90, 80], (1, 20, 80))
        check("sxor3", [1, 1, 1], [40, 10, 20], [70, 90, 80], (1, 40, 70))

    def test_reject_invalid_calibration(self):
        with self.assertRaisesRegex(ValueError, "incompatible"):
            fit(self.g, self.record, self.cells | {"holdout": True}, 6)
        with self.assertRaisesRegex(ValueError, "invalid history"):
            isolated_batch("sbuf", self.cells | {"observations": self.cells["observations"][1:]}, 7)

    def test_repeated_words_and_launch_index(self):
        stream = [0, (1 << 64) - 1, 0, 0]
        errors = archive("tt480")["validation"]["connected"]["rise_early_late_allowance_ps"]
        run = assess(self.g, self.record, self.model, self.tx, stream, "cpu", errors)
        self.assertEqual(run["launch"][0]["changes"], 128)
        self.assertEqual(run["launch"][1]["after"]["errors"], 128)
        self.assertEqual(run["reads"][0]["wrong_index"], 160)
        self.assertEqual(run["guards"]["gap"]["errors"], 0)

    def test_failed_trace_preserves_alignment(self):
        record = json.loads(path("tt440").read_bytes())
        self.assertEqual(
            record["pulse_failures"]["missing"], [[1201, 1], [1205, 1], [1209, 1], [1213, 1], [1217, 4]]
        )
        self.assertIsNone(measured_q(self.g, record))
        check = validate(self.g, record, self.model, self.tx)
        self.assertEqual(check["output_edges"]["count"], 235)
        self.assertEqual(check, archive("tt440")["validation"]["connected"])

    def test_480ps_read(self):
        raw = measured_q(self.g, self.record)
        self.assertEqual(raw, archive("tt480")["raw_q_ps"])
        slot = raw["shared"]
        self.assertGreater(slot["settled"][0], 1440)
        self.assertLess(slot["next_change"][0] - slot["settled"][0], 40)

    def test_frozen_witness(self):
        from .witness import drive, forecast

        for case in ("tail480", "trim520", "tail440", "tail460"):
            proposal, d = forecast(case)
            self.assertEqual(proposal, json.loads((HERE / f"{case}_witness_plan.json").read_bytes()))
            initial = circuit(case)
            self.assertEqual(initial["deck"], drive(case, initial["source"]["words"])["deck"])
            burst = d["source"]["words"]
            self.assertEqual(len(burst), 8)
            self.assertEqual((burst[-1] ^ burst[-2]).bit_count(), 1)
            self.assertEqual(d["graph"], initial["graph"])

    def test_measured_path(self):
        from .witness import measured_path

        for case, overlap in (("tail440", 68.525), ("tail460", 101.863), ("tail480", 124.336)):
            record = json.loads((HERE / f"{case}_witness_samples.json").read_bytes())
            plan = json.loads((HERE / f"{case}_witness_plan.json").read_bytes())
            chain = measured_path(circuit(case)["graph"], record, plan["selected"]["setup"])
            self.assertEqual(chain[0]["input_bit"], 54)
            self.assertEqual(chain[-1]["pin"], 1231)
            self.assertEqual(chain[-1]["overlap_ps"], overlap)
