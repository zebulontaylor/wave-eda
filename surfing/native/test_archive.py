"""Check saved burst coverage and provenance without a compiler or simulator."""

from functools import cache
from hashlib import sha256
import json
from math import isfinite
import unittest

from surfing import model
from surfing.native import digest, words
from surfing.native.archive import CORNERS, NAMES, PHYSICAL, RESULTS, Experiment


def packed_hash(stream):
    return sha256(b"".join(word.to_bytes(8, "little") for word in stream)).hexdigest()


@cache
def arithmetic(name):
    graph = model.arithmetic().build(name)
    stream = words(graph, 10240)
    outputs = [model.arithmetic().reference(name, word) for word in stream]
    return graph, packed_hash(stream), packed_hash(outputs)


class ArchiveTests(unittest.TestCase):
    def test_coverage(self):
        report = json.loads((RESULTS / "bursts.json").read_bytes())
        observed = [(r["corner"], r["name"], r["assist"]) for r in report["cases"]]
        self.assertCountEqual(observed, [(c, n, a) for c in CORNERS for n in NAMES for a in (True, False)])
        self.assertCountEqual([(r["corner"], r["name"]) for r in report["checks"]],
                              [(c, n) for c in CORNERS for n in NAMES])
        self.assertCountEqual([r["corner"] for r in report["early_captures"]], CORNERS)
        for key in ("cases", "early_captures"):
            for row in report[key]:
                with self.subTest(section=key, name=row["name"], corner=row["corner"], assist=row["assist"]):
                    self.check_burst(row, key == "early_captures")
        for row in report["checks"]:
            self.check_short(row)

    def check_burst(self, row, early):
        name, corner = row["name"], row["corner"]
        graph, stream, expected = arithmetic(name)
        cells = json.loads((PHYSICAL / "cells" / f"{corner}.json").read_bytes())
        case = Experiment(graph, cells, cycles=1 if early else None)
        timing, _, rx = case.stimuli(1)
        self.assertEqual(row["launches"], 10240)
        self.assertEqual(row["bit_checks"], row["launches"] * len(graph["outputs"]))
        self.assertEqual(row["fired"], row["launches"] * len(graph["nodes"]))
        self.assertEqual(row["expected_sha256"], expected)
        self.assertEqual(row["words_sha256"], stream)
        self.assertEqual(row["timing_sha256"], digest(timing))
        self.assertEqual(row["period_ps"], timing["period_ps"])
        self.assertEqual(row["capture_cycles"], case.cycles)
        self.assertEqual(row["receiver"], rx)
        for k, v in case.source.items():
            self.assertEqual(row[k], v)
        self.assertEqual(row["passed"], row["good"] == row["launches"])
        self.assertEqual(row["passed"], row["first_failure"] is None)
        self.assertEqual(row["passed"], sum(row["errors"].values()) == 0)
        for check, value in row["margins_ps"].items():
            self.assertTrue(isfinite(value))
            self.assertEqual(row["errors"][check] > 0, value < 0 or
                             (check in ("phase", "output_gap") and value == 0))
        if early:
            self.assertEqual(name, "tile")
            self.assertTrue(row["assist"])
            self.assertEqual(row["good"], 0)
            self.assertEqual(row["errors"]["mixed"], row["bit_checks"])
        elif row["assist"]:
            self.assertTrue(row["passed"])
            self.assertEqual(row["observed_sha256"], expected)
            self.assertEqual(row["outside_table"], 0)
        elif name in ("dot4", "tile"):
            self.assertGreater(row["errors"]["overlap"], 0)

    def check_short(self, check):
        name, corner = check["name"], check["corner"]
        trace = json.loads((RESULTS / f"{name}_{corner}_trace.json").read_bytes())
        graph, _, _ = arithmetic(name)
        self.assertEqual(check["launches"], 16)
        self.assertEqual(check["bit_checks"], 16 * len(graph["outputs"]))
        self.assertEqual(trace["sampled_ids"], [[i] * len(graph["outputs"]) for i in range(16)])
        self.assertEqual(check["sample_sha256"], digest(trace["sampled_ids"]))
        self.assertEqual(trace["margins_ps"], check["margins_ps"])
        self.assertEqual(trace["observed"], trace["expected"])
        self.assertEqual([r["word"] for r in trace["inputs"]], words(graph, 272)[256:])


class FittedTests(unittest.TestCase):
    def test_receiver_controls(self):
        from surfing.native.receivers import configurations
        from surfing.native.transitions import transition
        report = json.loads((RESULTS / "receivers.json").read_bytes())
        _, stream, target = arithmetic("tile")
        pairs = transition().burst("tile")
        answers = packed_hash(model.arithmetic().reference("tile", word) for word in pairs)
        fired = {}
        for corner in CORNERS:
            for label, rx, case in configurations(corner):
                with self.subTest(corner=corner, label=label, receiver=rx):
                    row = report["cases"].pop(0)
                    short = report["transitions"].pop(0)
                    self.check_results(case, row, 10240, stream, target)
                    self.check_results(case, short, 324, packed_hash(pairs), answers)
                    self.check_witnesses(case, row)
                    self.assertEqual(row["receiver"], case.stimuli(1)[2])
                    self.assertEqual(short["coverage"]["incomplete_cells"], 0)
                    if label == "fixed" and rx == "original":
                        self.check_flight(row, report["fixed_flight"].pop(0))
                    for data in (row, short):
                        self.assertEqual((data["configuration"], data["envelope"]), (label, rx))
                        self.assertEqual(data["period_ps"], data["tx_period_ps"])
                        self.assertEqual(data["passed"], data["period_ps"] != 2300)
                        # Replacing only the receiver envelope leaves the rail times unchanged.
                        key = (label, corner, data["launches"])
                        shape = (data["latency_ps"], data["phase_ps"], data["margins_ps"]["overlap"])
                        self.assertEqual(shape, fired.setdefault(key, shape))
        self.assertFalse(any(report.values()))

    def test_connected_dot_failures(self):
        rows = json.loads((RESULTS / "fitted.json").read_bytes())["cases"]
        dot, = [r for r in rows if (r["name"], r["corner"]) == ("dot4", "tt")]
        spice = json.loads((PHYSICAL / "tile/witness/dot4_tt.json").read_bytes())
        predicted = dot["witnesses"]
        self.assertEqual(spice["source"]["words"], [w for r in predicted for w in r["words"]])
        failure = spice["failure"]
        outputs = zip(failure["stored_words"], failure["expected_words"], strict=True)
        wrong = [i for i, (actual, expected) in enumerate(outputs) if actual != expected]
        self.assertEqual(wrong, [w["launch"] for w in spice["witnesses"]])
        for replay, measured in zip(predicted, spice["witnesses"], strict=True):
            self.assertEqual((replay["launch"], replay["node"]), (measured["replay_launch"], measured["gate"]))
            i = measured["launch"]
            self.assertLess(failure["input_overlap_ps"][i], replay["required_overlap_ps"])
            self.assertLess(failure["peak_v"]["n474"][i], spice["supply_v"] / 2)

    def test_matched_transmitters_and_keeper_limits(self):
        from surfing.native.flight import configurations
        from surfing.native.keeper import limiting_pair
        from surfing.native.transitions import transition
        labels = ("fanout", "cadence", "accelerated", "ss2450", "keeper", "keeper115")
        reports = {k: json.loads((RESULTS / f"{k}.json").read_bytes()) for k in labels}
        flight = json.loads((RESULTS / "flight.json").read_bytes())["cases"]
        for name in ("dot4", "tile"):
            _, stream, expected = arithmetic(name)
            pairs = transition().burst(name)
            target = packed_hash(model.arithmetic().reference(name, w) for w in pairs)
            for corner in CORNERS:
                for matched in (False, True):
                    for label, case in configurations(name, corner, matched):
                        with self.subTest(name=name, corner=corner, label=label):
                            report = reports[label]
                            row, = [r for r in report["cases"] if r["name"] == name and r["corner"] == corner]
                            report["cases"].remove(row)
                            snapshot, = [r for r in flight if (r["configuration"], r["name"], r["corner"])
                                         == (label, name, corner)]
                            flight.remove(snapshot)
                            self.check_flight(row, snapshot)
                            if label in ("fanout", "cadence"):
                                continue
                            self.check_results(case, row, 10240, stream, expected)
                            self.check_witnesses(case, row)
                            short, = [r for r in report["transitions"]
                                      if r["name"] == name and r["corner"] == corner]
                            report["transitions"].remove(short)
                            self.check_results(case, short, 324, packed_hash(pairs), target)
                            self.assertEqual(short["coverage"], transition().summarize(case.graph, pairs))
                            self.assertEqual(short["coverage"]["incomplete_cells"], 0)
                            if matched:
                                self.assertEqual(row["period_ps"], row["tx_period_ps"])
                            if label.startswith("keeper"):
                                report["limits"].remove(limiting_pair(case, words(case.graph), row))
                                report["limits"].remove(limiting_pair(case, pairs, short))
        self.assertFalse(flight)
        self.assertFalse(any(section for report in reports.values() for section in report.values()))

    def check_flight(self, row, snapshot):
        for key in row.keys() & snapshot.keys():
            self.assertEqual(snapshot[key], row[key])
        if not row["passed"]:
            self.assertNotIn("overlap", snapshot)
            return
        events = snapshot["overlap"]
        self.assertEqual(events["boundaries"], row["launches"] - 1)
        counts = ("all_rises_pending", "some_rises_pending", "only_falls_pending", "cleared")
        self.assertEqual(sum(events[k] for k in counts), events["boundaries"])
        self.assertEqual(events["first_rise"]["min_ps"] > 0,
                         events["all_rises_pending"] == events["boundaries"])
        if snapshot["configuration"] in ("accelerated", "ss2450"):
            self.assertEqual(events["all_rises_pending"], events["boundaries"])

    def test_overlap_boundaries(self):
        from surfing.native.flight import measure
        # TX bit 1 lags bit 0. An old edge simultaneous with bit 1 has already arrived.
        inputs = [dict(rise_ps=[i*10-1, i*10]) for i in range(5)]
        outputs = [dict(rise_ps=[a, b], width_ps=[1, 2])
                   for a, b in [(11, 12), (20, 21), (29, 30), (38, 38), (50, 51)]]
        result = measure(inputs, outputs)
        for key in ("all_rises_pending", "some_rises_pending", "only_falls_pending", "cleared"):
            self.assertEqual(result[key], 1)
        self.assertEqual(result["first_rise"]["min_ps"], -2)
        self.assertEqual(result["last_fall"]["min_ps"], 0)

    def test_live_tables_and_witnesses(self):
        from surfing.native.transitions import configurations, transition
        from surfing.native.widths import TABLE, TX
        reports = {}
        for file in ("fitted", "tapered", "fanout", "widths", "cadence", "transitions"):
            rows = json.loads((RESULTS / f"{file}.json").read_bytes())["cases"]
            for row in rows:
                key = {"fitted": "connected", "widths": row.get("profile"),
                       "transitions": row.get("configuration")}.get(file, file)
                index = (row["name"], row["corner"], key, file == "transitions")
                self.assertNotIn(index, reports)
                reports[index] = row

        for name in ("dot4", "tile"):
            _, stream, expected = arithmetic(name)
            pair_words = transition().burst(name)
            pair_hash = packed_hash(pair_words)
            pair_expected = packed_hash(model.arithmetic().reference(name, w) for w in pair_words)
            for corner in CORNERS:
                for key, case in configurations(corner, name, TX, TABLE):
                    with self.subTest(name=name, corner=corner, configuration=key):
                        pairs = reports.pop((name, corner, key, True))
                        self.check_results(case, pairs, 324, pair_hash, pair_expected)
                        self.assertEqual(pairs["coverage"], transition().summarize(case.graph, pair_words))
                        self.assertEqual(pairs["coverage"]["incomplete_cells"], 0)
                        if key != "isolated":
                            row = reports.pop((name, corner, key, False))
                            self.check_results(case, row, 10240, stream, expected)
                            self.check_witnesses(case, row)
        self.assertFalse(reports)

    def check_results(self, case, result, count, stream, expected):
        for key, value in case.source.items():
            self.assertEqual(result[key], value)
        self.assertEqual(result["period_ps"], case.chain["period_ps"])
        self.assertEqual(result["launches"], count)
        self.assertEqual(result["fired"], len(case.graph["nodes"])*count)
        self.assertEqual(result["words_sha256"], stream)
        self.assertEqual(result["expected_sha256"], expected)
        self.assertEqual(result["passed"], result["first_failure"] is None)
        self.assertEqual(result["passed"], result["good"] == count)
        self.assertEqual(result["passed"], not any(result["errors"].values()))
        for check, value in result["margins_ps"].items():
            self.assertTrue(isfinite(value))
            self.assertEqual(result["errors"][check] > 0, value < 0 or
                             (check in ("phase", "output_gap") and value == 0))
        if result["passed"]:
            self.assertEqual(result["observed_sha256"], expected)

    def check_witnesses(self, case, result):
        from surfing.native.fitted import witness
        self.assertEqual(result["passed"], not result["witnesses"])
        expected_witnesses = []
        first = result["first_failure"]
        if first:
            expected_witnesses.append(witness(case, "first", first["check"], first["launch"],
                                              first["node"], first["margin_ps"]))
        for k, v in result["margins_ps"].items():
            if v < 0:
                point = result["limiting"][k]
                expected_witnesses.append(witness(case, "minimum", k, point["launch"],
                                                  point["node"], v))
        self.assertEqual(result["witnesses"], expected_witnesses)
