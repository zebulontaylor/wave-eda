"""Differential pulse, capture and capacity tests on a CUDA device."""

import ctypes as c
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from random import Random
from statistics import median
import unittest

from surfing import gpu, native
from surfing.native.test_native import fixture


def case(op="sxor", n=8, **kwargs):
    graph, cells, timing, inputs = fixture(op, n)
    return dict(graph=graph, cells=cells, timing=timing, inputs=inputs, **kwargs)


def rx(capture):
    return dict(capture_ps=capture, min_width_ps=30, min_gap_ps=40,
                max_settle_ps=20, min_contamination_ps=5)


HERE = Path(__file__).resolve().parent


class SavedResults(unittest.TestCase):
    def test_nominal_and_controls(self):
        data = json.loads((HERE / "results.json").read_bytes())
        archive = json.loads((HERE.parent / "native/results/bursts.json").read_bytes())
        batches = data["batches"]
        self.assertEqual(len(batches), 13)
        for row in batches.values():
            self.assertEqual(row["cpu_sha256"], row["gpu_sha256"])
            self.assertEqual(sorted(row["cases"]), sorted(row["passed"] + list(row["first_failures"])))
            self.assertGreater(row["gpu"]["kernel_ms"], 0)
        for ref in archive["cases"]:
            if ref["name"] not in ("dot4", "tile") or not ref["assist"]:
                continue
            row = batches[f'{ref["name"]}_{ref["corner"]}']
            self.assertEqual(row["passed"], ["nominal"])
            self.assertEqual(row["good"], ref["launches"])
            for key in ("bit_checks", "fired", "period_ps"):
                self.assertEqual(row[key], ref[key])
            for key, digest in row["input_sha256"].items():
                self.assertEqual(digest, ref[f"{key}_sha256"])
        controls = batches["controls_tt"]["first_failures"]
        early = next(r for r in archive["early_captures"] if r["corner"] == "tt")
        off = next(r for r in archive["cases"] if r["name"] == "tile" and
                   r["corner"] == "tt" and not r["assist"])
        self.assertEqual(controls, dict(early=early["first_failure"], off=off["first_failure"]))

    def test_variation_launch_ids(self):
        from surfing.variation.fields import FIELDS, SHORT
        path = HERE.parent / "variation/results.json"
        if not path.exists():
            self.skipTest("requires the CPU variation archive")
        cpu = json.loads(path.read_bytes())
        gpu_data = json.loads((HERE / "results.json").read_bytes())
        for corner, reference in cpu["corners"].items():
            for profile, variant in (("short", "grouped"), ("tapered", "grouped_faster")):
                sweep = reference["variants"][variant]["short"]
                expected = {f"{mode}{p:+d}": sweep[mode][str(p)]
                            for mode in FIELDS for p in (-5, 5)}
                expected.update({f"independent{i}": k for i, k in enumerate(sweep["independent"])})
                row = gpu_data["batches"][f"ocv_{profile}_{corner}"]
                self.assertEqual(row["launches_per_case"], SHORT)
                self.assertEqual(set(row["cases"]), {"nominal", *expected})
                self.assertEqual({k: v["launch"] for k, v in row["first_failures"].items()},
                                 {k: v for k, v in expected.items() if v is not None})

    def test_repeated_batches(self):
        saved = json.loads((HERE / "results.json").read_bytes())["batches"]
        for name in ("benchmark", "benchmark_numpy"):
            report = json.loads((HERE / f"{name}.json").read_bytes())
            batch = saved[report["batch"]]
            self.assertEqual(report["samples"], len(batch["cases"]))
            self.assertEqual(report["launches"], batch["launches_per_case"])
            self.assertEqual(report["sha256"], batch["cpu_sha256"])
            for backend, rows in report["trials"].items():
                self.assertGreaterEqual(len(rows), 3)
                for key, value in report["medians"][backend].items():
                    self.assertEqual(value, median(row[key] for row in rows))

    def check_fanout(self, archive, settings, corners=("tt", "ff", "ss")):
        from surfing.native.fanout import PHYSICAL, optimized

        rows = json.loads((HERE / archive).read_bytes())["batches"]
        expected = {f"{profile}_{name}_{corner}{suffix}" for profile in settings
                    for name in ("dot4", "tile") for corner in corners
                    for suffix in ("", "_pairs")}
        self.assertEqual(set(rows), expected)
        graphs = {name: native.digest(optimized(name)) for name in ("dot4", "tile")}
        cpu = HERE.parent / "native/results"
        if archive == "fanout.json":
            refs = [row for file in ("fanout", "widths", "transitions")
                    for row in json.loads((cpu / f"{file}.json").read_bytes())["cases"]]
        else:
            data = json.loads((cpu / archive).read_bytes())
            refs = data["cases"] + data["transitions"]
        for key, row in rows.items():
            self.assertEqual(row["cpu_sha256"], row["gpu_sha256"])
            source = row["measurements"]
            self.assertEqual(source["tx_period_ps"], row["period_ps"])
            self.assertEqual(source["graph_sha256"], graphs[row["name"]])
            fields = ("graph_sha256", "cells_sha256", "timing_file_sha256",
                      "tx_file_sha256", "profile")
            reference, = (ref for ref in refs if ref["words_sha256"] == row["input_sha256"]["words"]
                          and all(ref.get(k) == source[k] for k in fields))
            self.assertEqual(reference["margins_ps"], row["margins_ps"]["assisted"])
            self.assertEqual(reference["first_failure"], row["first_failures"].get("assisted"))
            cells = PHYSICAL / "fitted" / (row["corner"] + ".json")
            self.assertEqual(source["cells_sha256"], native.digest(json.loads(cells.read_bytes())))
            files = {"timing": PHYSICAL / "pulses" / (source["timing_table"] + ".json"),
                     "tx": PHYSICAL / "io" / (source["transmitter_table"] + ".json"),
                     "io": PHYSICAL / "io/results.json"}
            for kind, path in files.items():
                self.assertEqual(source[f"{kind}_file_sha256"], sha256(path.read_bytes()).hexdigest())
            if "tx_deck_sha256" in source:
                tx, = (t for t in json.loads(files["tx"].read_bytes())["cases"]
                       if t["corner"] == row["corner"] and t["pairs"] == source["tx_pairs"]
                       and t["shared"] and not t.get("extracted") and t["wire_um"] == 0)
                timing = json.loads(files["timing"].read_bytes())["fanout"]["1.15"][row["corner"]]
                self.assertEqual(source["tx_deck_sha256"], tx["deck_sha256"])
                self.assertEqual(source["timing_deck_sha256"], timing["deck_sha256"])
                self.assertEqual(row["period_ps"], tx["period_ps"])
                self.assertEqual(row["period_ps"], timing["period_ps"])
            if key.endswith("_pairs"):
                self.assertEqual(source["coverage"]["incomplete_cells"], 0)
                self.assertEqual(source["coverage"]["launches"], row["launches_per_case"])
            else:
                self.assertEqual(row["launches_per_case"], 10240)
            self.assertEqual(sorted(row["cases"]), sorted(row["passed"] + list(row["first_failures"])))
            if "cadence" not in settings:
                self.assertEqual(row["passed"], ["assisted"])
        return rows

    def test_fanout(self):
        rows = self.check_fanout("fanout.json", ["tapered", "wide"])
        self.assertEqual(rows["wide_tile_tt"]["first_failures"]["off"]["launch"], 1)

    def test_shorter_periods(self):
        rows = self.check_fanout("accelerated.json", ["cadence"])
        for label, row in rows.items():
            self.assertEqual("assisted" in row["passed"], row["corner"] != "ss", label)
        early = rows["cadence_tile_tt"]["first_failures"]["early_100ps"]
        slow = rows["cadence_tile_ss"]["first_failures"]["assisted"]
        self.assertEqual((early["kind"], early["launch"], early["node"]), ("setup", 82, 1740))
        self.assertEqual((slow["kind"], slow["launch"], slow["node"]), ("setup", 163, 1741))
        self.assertGreater(rows["cadence_tile_ss"]["errors"]["assisted"]["mixed"], 0)

    def test_longer_ss_interval(self):
        rows = self.check_fanout("ss2450.json", ["ss2450"], ["ss"])
        for row in rows.values():
            self.assertEqual(row["period_ps"], 2450)
            self.assertGreater(row["margins_ps"]["assisted"]["setup"], 0)


class PackingTests(unittest.TestCase):
    def test_reject_short_wires_and_mixed_batches(self):
        with self.assertRaises(OverflowError):
            gpu.replay(**case(), capacity=7)
        with self.assertRaises(ValueError):
            gpu.replay_batch([case(), case(n=9)])
        with self.assertRaises(ValueError):
            gpu.replay_batch([case(), case("sand")])

    @unittest.skipUnless(find_spec("numpy"), "NumPy enables shared variation packing")
    def test_shared_pack_matches_scalar_validation(self):
        # A one-input population count is the identity.
        first = case("sbuf", 4)
        first["graph"]["name"] = "fa"
        for item in first["inputs"]:
            del item["expected"]
        moved = [dict(x, rise_ps=[x["rise_ps"]+5], width_ps=81.5) for x in first["inputs"]]
        second = dict(first, inputs=moved, skew=[0, 4.5], scale=.987, receiver=rx(195))
        cases = [first, second]
        shared = gpu._pack(cases, True, None)
        scalar = gpu._pack(cases, True, None, share=False)
        for attr in ("input_bits", "words", "expected", "pins", "curves", "points", "taps"):
            self.assertEqual(c.addressof(getattr(shared[0].run, attr).contents),
                             c.addressof(getattr(shared[1].run, attr).contents))
        self.assertEqual(shared[1].run.src[:8], scalar[1].run.src[:8])
        self.assertEqual(bytes(shared[1].run.gates[0]), bytes(scalar[1].run.gates[0]))
        self.assertEqual(shared[1].rx[:5], scalar[1].rx[:5])
        for key, value in (("scale", [0, 1]), ("skew", [0, float("inf")])):
            with self.assertRaises(ValueError):
                gpu._pack([first, dict(second, **{key: value})], False, None)
        moved[-1]["width_ps"] = 0
        with self.assertRaises(ValueError):
            gpu._pack(cases, False, None)

    def test_large_source_validation(self):
        job = case("sxor", 4096)
        for row in job["inputs"]:
            row["rise_ps"] = [row["rise_ps"] - 20, row["rise_ps"]]
        fast = gpu._pack([job], False, None)
        reference = gpu._pack([job], False, None, share=False)
        self.assertEqual(fast[0].run.src[:16384], reference[0].run.src[:16384])
        job["inputs"][2048]["rise_ps"][1] = float("nan")
        with self.assertRaises(ValueError):
            gpu._pack([job], False, None)


@unittest.skipUnless(gpu.LIB.exists() and native.binding.LIB.exists(),
                     "build surfing/native and surfing/gpu to compare pulse solvers")
class CudaTests(unittest.TestCase):
    def compare(self, *cases):
        rows, timing = gpu.replay_batch(cases, trace=True)
        self.assertGreater(timing["kernel_ms"], 0)
        for inputs, row in zip(cases, rows, strict=True):
            cpu = native.replay(**inputs, trace=True)
            self.assertEqual(row.keys(), cpu.keys())
            for key in cpu.keys() - {"pack_ms", "solve_ms"}:
                self.assertEqual(cpu[key], row[key], key)
        return rows[0]

    def test_interpolation_all_ops_and_frozen_phase(self):
        for op in native.binding.ARITY:
            with self.subTest(op=op):
                job = case(op, 16)
                frozen = native.freeze(**job)
                self.assertTrue(self.compare(job, dict(job, assist=False),
                                             dict(job, skew=-25, frozen=frozen),
                                             dict(job, skew=-50), dict(job, skew=19))["passed"])

    def test_boundary_history(self):
        # Launch 255 starts a fresh block. Only launch 254 is out of phase.
        job = case("sbuf", 511)
        job["inputs"][254]["rise_ps"] += 120
        for row in job["cells"]["cells"]:
            row["recovery_ps"] = 181
        result = self.compare(job)
        self.assertEqual(result["errors"]["recovery"], 1)
        self.assertEqual(result["first_failure"]["launch"], 255)
        self.assertEqual(result["first_failure"]["margin_ps"], -1)
        for row in job["cells"]["cells"]:
            row.update(recovery_ps=150, unassisted_width_ps=160)
        result = self.compare(job)
        self.assertEqual(result["first_failure"]["check"], "output_gap")
        self.assertEqual(result["first_failure"]["margin_ps"], 0)
        job["inputs"][254]["width_ps"] = 200
        self.assertEqual(self.compare(job)["first_failure"]["check"], "separation")

    def test_identical_rails_and_departures_after_drain(self):
        job = case(n=3, receiver=rx(470))
        for row in job["inputs"]:
            row.update(word=0, expected=0)
        result = self.compare(job)
        self.assertEqual(result["sampled_ids"], [[1], [2], [2]])
        self.assertEqual(result["errors"]["mixed"], 2)
        self.assertEqual(result["errors"]["wrong"], 0)
        result = self.compare(dict(job, receiver=rx(169)))
        self.assertEqual(result["errors"]["extra"], 1)
        self.assertEqual(result["sampled_ids"], [[None], [0], [1]])

    def test_overlapping_and_reordered_events(self):
        rng = Random(429)
        for op in native.binding.ARITY:
            with self.subTest(op=op):
                job = case(op, 516, receiver=rx(180))
                n = len(job["graph"]["inputs"])
                for row in job["cells"]["cells"]:
                    row.update(skew_limit_ps=10, delay_per_ps=[-.1]*n, width_per_ps=[.5]*n,
                               width_test_ps=[30, 60, 110], width_pass=[False, True, True])
                for item in job["inputs"]:
                    item.update(rise_ps=[item["rise_ps"] + rng.randrange(-600, 600) for _ in range(n)],
                                width_ps=[rng.uniform(20, 150) for _ in range(n)])
                result = self.compare(job, dict(job, receiver=rx(500)), dict(job, scale=1.01))
                self.assertGreater(result["errors"]["missing"], 0)
                self.assertGreater(result["errors"]["extra"], 0)
                self.assertGreater(result["errors"]["mixed"], 0)

    def test_physical_inputs_can_repeat_logical_bits(self):
        job = case("sxor3", 4)
        job["graph"]["input_bits"] = [1, 0, 1]
        for row in job["inputs"]:
            row["expected"] = row["word"] & 1
        self.assertTrue(self.compare(job)["passed"])

    def test_distinct_leaves_within_a_level(self):
        job = case()
        job["graph"].update(depth=2, outputs=[4], nodes=[
            dict(id=2, op="sbuf", args=[0], level=1),
            dict(id=3, op="sbuf", args=[1], level=1),
            dict(id=4, op="sxor", args=[2, 3], level=2)])
        job["cells"]["cells"].extend(case("sbuf")["cells"]["cells"])
        job["timing"].update(per_node=True, pulses=[dict(rise_ps=[0, 0, 125, 100, 150],
                                                        width_ps=[100]*5)])
        result = self.compare(job)
        self.assertTrue(result["passed"])
        self.assertEqual(result["outputs"][0]["rise_ps"], [212])

    def test_device_capacity_and_invalid_response(self):
        with self.assertRaises(OverflowError):
            gpu.replay(**case(), budget_bytes=1)
        job = case(n=1)
        for curve in job["cells"]["cells"]:
            curve.update(skew_limit_ps=10, delay_per_ps=[-10., 0.], width_per_ps=[0., 0.])
        job["inputs"][0]["rise_ps"] = [80, 100]
        with self.assertRaises(ValueError):
            gpu.replay(**job)

    def test_tile_variation(self):
        from surfing.model import arithmetic
        from surfing.operating import CHAIN, BOUNDARY, PHYSICAL
        from surfing.variation.fields import words
        from surfing.variation.network import Network

        path = PHYSICAL / "cells/ff.json"
        if not all(x.exists() for x in (path, CHAIN, BOUNDARY)):
            self.skipTest("requires measured pulse, cell and boundary tables")
        net = Network(arithmetic().build("tile"), json.loads(path.read_bytes()),
                      json.loads(CHAIN.read_bytes())["short"]["ff"],
                      json.loads(BOUNDARY.read_bytes())["envelope"]["ff"], by_output=True)
        nominal, _ = net.prepare(words(300))
        perturbed, _ = net.prepare(words(300), "independent", 5, 0)
        failed = self.compare(perturbed, nominal)
        self.assertFalse(failed["passed"])
        self.assertEqual(failed["first_failure"]["kind"], "overlap")
        self.assertEqual(failed["first_failure"]["launch"], 252)


if __name__ == "__main__":
    unittest.main()
