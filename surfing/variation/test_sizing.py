"""Bind the width and launch cadence comparisons to the same measured sources."""

import json
from pathlib import Path
import unittest

from surfing.variation import accelerated, cadence, fixed, sense2, sizing, study, tapers, windows, witness


HERE = Path(__file__).resolve().parent


def first(detail):
    error = detail["first_error"]
    return error and [error["launch"], error["kind"]]


class SizingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cadence = json.loads((HERE / "cadence.json").read_bytes())
        cls.sizing = json.loads((HERE / "sizing.json").read_bytes())
        cls.fitted = json.loads((HERE / "fitted.json").read_bytes())["corners"]

    def test_stimulus(self):
        for key, value in sizing.report({}).items():
            if key != "layouts":
                self.assertEqual(self.sizing[key], value)
                self.assertEqual(self.cadence[key], value)
        self.assertEqual(self.cadence["long"], study.stimulus(study.LONG))

    def test_sources_and_campaign(self):
        widths = json.loads(sizing.SIZING.read_bytes())
        self.assertEqual(set(self.sizing["layouts"]), set(sizing.GRAPHS))
        self.assertEqual(set(self.cadence["corners"]), set(study.CORNERS))
        for network, records in self.sizing["layouts"].items():
            self.assertEqual(set(records), set(study.CORNERS))
            for corner, row in records.items():
                case = sizing.experiment(network, corner)
                self.assertEqual(row["period_ps"], case.chain["period_ps"])
                self.assertEqual(row["source"], study.clean(case.source))
                self.assertEqual(set(row["widths"]), set(sizing.WIDTHS))
                for width, checks in row["widths"].items():
                    chain = case.chain if width == "0.95" else widths[network][width][corner]
                    self.assertEqual(checks["chain_sha256"], study.digest(chain))
                    self.assertEqual(len(checks["independent"]), study.DIES)
                    self.assertEqual(set(checks["runs"]), {k for p in (2, 5) for k, _, _ in study.tests(p)})
                    self.assertEqual(set(checks["transitions"]), {k for k, _, _ in study.tests(5)})
                    for family, count in (("runs", study.SHORT), ("transitions", len(sizing.pairs()))):
                        for result in checks[family].values():
                            self.assertEqual(result["first"] is None, result["good"] == count)

    def test_regular_control(self):
        for corner, row in self.sizing["layouts"]["regular"].items():
            checked = self.fitted[corner]["variants"]["grouped_faster"]
            ref = row["widths"]["0.95"]
            for field, detail in checked["runs"].items():
                self.assertEqual(ref["runs"][field], sizing.compact(detail))
            self.assertEqual([x and x[0] for x in ref["independent"]], checked["independent"])

    def test_shorter_period(self):
        for corner, row in self.cadence["corners"].items():
            design = cadence.model(corner)
            self.assertEqual(row["sha256"], cadence.hashes(design))
            self.assertEqual(row["period_ps"], design.period)
            ref = self.sizing["layouts"]["fanout"][corner]
            self.assertEqual(row["tx_period_ps"], ref["period_ps"])
            self.assertEqual(row["matched_spine_sha256"], ref["widths"]["0.95"]["chain_sha256"])
            self.assertLess(row["period_ps"], row["tx_period_ps"])
            self.assertEqual(len(row["independent"]), study.DIES)
            self.assertFalse(row["off"]["passed"])
            for key, prefix in (("long", row["runs"]), ("matched", ref["widths"]["0.95"]["runs"])):
                self.assertEqual(set(row[key]), {k for k, _, _ in study.tests(5)})
                for field, detail in row[key].items():
                    self.assertEqual(detail["passed"], not detail["errors"])
                    self.assertEqual(detail["passed"], detail["good"] == study.LONG)
                    failed = first(detail)
                    seen = failed if failed and failed[0] < study.SHORT else None
                    short = prefix[field]
                    self.assertEqual(seen, first(short) if key == "long" else short["first"])

    def test_alternate_tapers(self):
        checks = json.loads((HERE / "tapers.json").read_bytes())
        for key in ("seed", "sigma_pct", "dies", "short", "transitions"):
            self.assertEqual(checks[key], self.sizing[key])
        for row, choice in zip(checks["layouts"], tapers.OPTIONS, strict=True):
            self.assertEqual((row["corner"], row["period_ps"], row["width_um"]), choice)
            design = tapers.design(*choice)
            self.assertEqual(row["sha256"], cadence.hashes(design))
            self.assertEqual(len(row["independent"]), study.DIES)
            for family in ("runs", "transitions"):
                self.assertEqual(set(row[family]), {k for k, _, _ in study.tests(5)})
            if choice == ("ss", 2450, "1.15"):
                rx = json.loads(tapers.APERTURE.read_bytes())["envelope"]["ss"]
                self.assertEqual(row["shifted"]["phase_ps"], row["sense2"]["phase_ps"])
                self.assertEqual(row["shifted"]["io_sha256"], row["sha256"]["io"])
                self.assertEqual(row["sense2"]["io_sha256"], study.digest(dict(design.io, **rx)))
                for key in row["runs"]:
                    source = row["runs"][key]["margins_ps"]
                    shifted = row["shifted"]["runs"][key]["margins_ps"]
                    self.assertAlmostEqual(shifted["setup"] - source["setup"], 300., places=4)
                    self.assertAlmostEqual(shifted["hold"] - source["hold"], -300., places=4)

    def test_matched_tx(self):
        data = json.loads((HERE / "accelerated.json").read_bytes())
        self.assertEqual(set(data["corners"]), set(study.CORNERS))
        self.assertEqual(data, accelerated.report(data["corners"]))
        for c, row in data["corners"].items():
            design, tx_hash = accelerated.network(c)
            self.assertEqual(row["sha256"], cadence.hashes(design))
            self.assertEqual(row["tx_sha256"], tx_hash)
            self.assertEqual(row["period_ps"], design.period)
            self.assertEqual(row["runs"]["nominal"], row["frozen"]["runs"]["nominal"])
            self.assertFalse(row["off"]["passed"])
            for family in (row, row["holdout"], row["frozen"]):
                self.assertEqual(len(family["independent"]), study.DIES)
                self.assertEqual(set(family["runs"]), {k for k, _, _ in study.tests(5)})
            for label, run in row["long"].items():
                self.assertEqual(run["outside_table"], 0)
                self.assertEqual(run["passed"], run["good"] == study.LONG)
                failure = first(run)
                expected = failure if failure and failure[0] < study.SHORT else None
                self.assertEqual(first(row["runs"][label]), expected)
        summary = json.loads((HERE / "windows.json").read_bytes())
        self.assertEqual(summary, windows.compare(self.cadence, data))

    def check_receivers(self, rows, ss2450=False):
        for c, cases in rows.items():
            original = cases["original"]
            for name, row in cases.items():
                model = sense2.network(c, name == "sense2", ss2450=ss2450)
                self.assertEqual(row["sha256"], cadence.hashes(model))
                self.assertEqual(row["period_ps"], model.period)
                self.assertEqual(len(row["independent"]), study.DIES)
                if ss2450:
                    self.assertEqual(row["shifted"]["phase_ps"], 300)
                    self.assertEqual(len(row["holdout"]["independent"]), study.DIES)
                for family in ("long", "transitions"):
                    for label, run in row[family].items():
                        ref = original[family][label]
                        self.assertEqual(run["phase_ps"], ref["phase_ps"])
                        self.assertEqual(run["latency_ps"], ref["latency_ps"])
                        for key in ("overlap", "output_gap", "recovery", "input_width"):
                            self.assertEqual(run["margins_ps"][key], ref["margins_ps"][key])

    def test_longer_ss_period(self):
        results = json.loads((HERE / "ss2450.json").read_bytes())
        self.assertEqual(results, accelerated.report(results["corners"]))
        self.assertEqual(set(results["corners"]), {"ss"})
        self.check_receivers(results["corners"], ss2450=True)

    def test_terminal_events(self):
        cases = json.loads((HERE / "witness.json").read_bytes())
        self.assertEqual(cases, witness.cases())
        for row in cases:
            corner = row["corner"]
            source = "ss2450" if corner == "ss" else "accelerated"
            report = json.loads((HERE / f"{source}.json").read_bytes())["corners"][corner]
            if corner == "ss":
                report = report["original"]
            field = f"{row['mode']}{row['percent']:+d}"
            failure = report["holdout"]["runs"][field]["first_error"]
            frame = next(f for f in row["frames"] if f["launch"] == row["target"])
            self.assertEqual((row["target"], row["gate"]["id"], frame["word"]),
                             (failure["launch"], failure["node"], hex(failure["word"])))

    def test_width_extension(self):
        original = cadence.model("ff")
        wider = fixed.widen(original)
        for old, new in zip(original.cells["cells"], wider.cells["cells"], strict=True):
            self.assertEqual(old["delay_ps"], new["delay_ps"])
            if old["op"] in ("sbuf", "sxor"):
                self.assertGreater(new["recovery_ps"], old["recovery_ps"])
                self.assertEqual(new["width_ps"], [1.2*w for w in old["width_ps"]])
            else:
                self.assertEqual(old, new)

    def test_receiver_pair(self):
        data = json.loads((HERE / "sense2.json").read_bytes())
        self.assertEqual(data, cadence.report(data["corners"]))
        self.assertEqual(set(data["corners"]), set(study.CORNERS))
        self.check_receivers(data["corners"])
        for c, cases in data["corners"].items():
            ref = self.sizing["layouts"]["fanout"][c]["widths"]["1.15"]
            control = cases["original"]
            for field, run in control["transitions"].items():
                self.assertEqual(ref["transitions"][field], sizing.compact(run))
            self.assertEqual(ref["independent"], [x["first"] for x in control["independent"]])

    def test_fixed_clock(self):
        data = json.loads((HERE / "fixed.json").read_bytes())
        self.assertEqual(data, fixed.report(data["corners"]))
        self.assertEqual(set(data["corners"]), set(study.CORNERS))
        for c, cases in data["corners"].items():
            for name, row in cases.items():
                model, tx = fixed.network(c, name == "sense2")
                self.assertEqual(row["sha256"], cadence.hashes(model))
                self.assertEqual(row["tx_sha256"], tx)
                self.assertEqual(row["period_ps"], model.period)
                self.assertEqual(len(row["holdout"]["independent"]), study.DIES)
                self.assertEqual(len(row["independent"]), study.DIES)
                self.assertEqual(row["sampling"], windows.scan(row["long"], model.period))
                for key in ("long", "transitions"):
                    for field, detail in row[key].items():
                        self.assertEqual(detail["passed"], not detail["errors"])
                        ref = cases["original"][key][field]
                        self.assertEqual(detail["latency_ps"], ref["latency_ps"])
                        self.assertEqual(detail["phase_ps"], ref["phase_ps"])
            revised = cases["sense2"]
            self.assertEqual(len(revised["frozen"]), study.DIES)
            self.assertEqual(len(revised["signed_prefix"]), 60)
            self.assertEqual(revised["hypothetical"]["extra_fraction"], fixed.EXTRA[c])
            for field, run in revised["long"].items():
                if field == "nominal":
                    continue
                failed = first(run)
                seen = failed if failed and failed[0] < study.SHORT else None
                self.assertEqual(seen, revised["signed_prefix"][field]["first"])
        native = json.loads((HERE.parent / "native/results/receivers.json").read_bytes())
        for row in native["transitions"]:
            if row["configuration"] == "fixed":
                saved = data["corners"][row["corner"]][row["envelope"]]
                self.assertEqual(saved["period_ps"], row["period_ps"])
                self.assertEqual(saved["transitions"]["nominal"]["margins_ps"],
                                 study.clean(row["margins_ps"]))
