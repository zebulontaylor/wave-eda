"""Check the two-word reduction, the CAE failure and the four physical lanes offline."""

from types import SimpleNamespace
import unittest

from replay.adversarial.challenge import PAIR, vectors
from replay.pareto.workload import RESULTS, digest, encode, load_json


class Directed(unittest.TestCase):
    def test_relative_timing(self):
        full = load_json(RESULTS / "tile_k3d_directed1336.json")
        self.assertEqual(digest(PAIR), full["directed_sha256"])
        self.assertEqual(PAIR.read_text().split(), full["directed"])
        self.assertEqual((full["high_ps"], full["phase_ps"]), (742, -653))
        record, = full["cases"]
        self.assertEqual(record["expected_latency"], 4)
        self.assertEqual(record["captures"], 17*40)
        self.assertEqual(record["trace_errors"], 0)
        edge = record["first_sample_error"]
        self.assertEqual((edge["launch_id"], edge["pin"], edge["actual"], edge["expected"]),
                         (16, "d11_192_/D", 0, 1))
        gate = record["full_replay"]["first_aperture_error"]
        self.assertEqual(gate["time_fs"] - edge["time_fs"], -3236)
        for file, launch in (("pair", 0), ("k3d", 16)):
            data = load_json(PAIR.with_name(file+".json"))
            self.assertEqual(data["cpu_checked"], "all")
            failed = data["results"][0]
            self.assertEqual((failed["period_ps"], failed["k"], failed["phase_ps"]), (1336, 4, -653))
            sample = failed["first_sample_error"]
            self.assertEqual((sample["launch"], sample["pin"]), (launch, edge["pin"]))
            self.assertEqual(sample["adjacent"][-2:] if launch else sample["adjacent"], full["directed"])
            self.assertEqual(failed["first_aperture_error"]["dt_fs"], gate["dt_fs"])
            self.assertEqual(failed["sample_errors"], 1)

    def test_neighbor_sweeps(self):
        tile = SimpleNamespace(words={"bench": []})
        pairs = vectors(tile, "neighbors", None)
        self.assertEqual(len(pairs), 4*(1+64+64*63//2))
        fingerprint = encode(w for row in pairs for w in row)
        for name, expected in (("neighbors", {1336: (451, 455), 1348: (7, 7), 1591: (0, 0),
                                               1592: (0, 0), 1593: (0, 0)}),
                               ("phase", {1345: (0, 0), 1350: (0, 0), 1355: (0, 0)}),
                               ("k3h", {1305: (0, 0), 1433: (0, 0), 1450: (0, 0)})):
            data = load_json(PAIR.with_name(name + ".json"))
            self.assertEqual(data["words_sha256"], fingerprint)
            self.assertEqual((data["streams"], data["launches_per_stream"]), (8324, 2))
            self.assertEqual(data["cpu_checked"], "all")
            self.assertEqual(data["overflow"], 0)
            self.assertEqual(data["route_sha256"], load_json(RESULTS / (data["trial"]+"_phase.json"))["route_sha256"])
            observed = {row["period_ps"]: (row["sample_errors"], row["aperture_errors"])
                        for row in data["results"]}
            self.assertEqual(observed, expected)
