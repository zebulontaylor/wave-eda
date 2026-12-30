"""Replay a new word sequence using only the archived TT tile coefficients."""

import gzip
import json
from argparse import ArgumentParser

import numpy as np
import torch

from ..predict import PHYSICAL, load
from .forecast import HERE
from .stream import REFERENCES, Stream, train

ARCHIVE = HERE / "coefficients.json.gz"
ARRAYS = ("clock", "transmitter", "receiver", "adjustment", "tau")


def archive():
    records, routes = {}, {}
    common = None
    for name in REFERENCES:
        m = train(name)
        d = m.circuit
        key = d["annotation"]["route"]
        graph = d["graph"]
        circuit = {
            "graph": {
                k: graph[k]
                for k in ("name", "inputs", "input_bits", "outputs", "nodes", "depth")
            },
            "supply_v": d["supply_v"],
            "prior": m.prior,
            "correction": m.correction,
        }
        raw = encode(circuit)
        if common is not None and common != raw:
            raise ValueError("mismatched tile topology or shared fit")
        common = raw
        route = {
            "spef_sha256": d["annotation"]["spef_sha256"],
            "cap_ff": m.cap_ff.tolist(),
        }
        if routes.setdefault(key, route) != route:
            raise ValueError("different wire loads for the same route")
        records[name] = {
            "route": key,
            "samples_sha256": m.source,
            "period_ps": d["source"]["period_ps"],
            "read_ps": m.read,
            **{a: getattr(m, a) for a in ARRAYS},
        }
    return encode({"shared": json.loads(common), "routes": routes, "models": records})


def encode(obj):
    return json.dumps(
        obj,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
        default=np.ndarray.tolist,
    ).encode()


def restore(name):
    doc = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    shared, row = doc["shared"], doc["models"][name]
    route = doc["routes"][row["route"]]
    reference, read = REFERENCES[name]
    evidence = load(PHYSICAL / f"compact_rc/evidence/{reference}.json")
    if (
        row["samples_sha256"] != evidence["samples_sha256"]
        or row["read_ps"] != read
        or row["period_ps"] != evidence["source"]["period_ps"]
        or route["spef_sha256"] != evidence["annotation"]["spef_sha256"]
    ):
        raise ValueError("changed six-launch reference")
    circuit = {
        "graph": shared["graph"],
        "supply_v": shared["supply_v"],
        "source": {"period_ps": row["period_ps"]},
        "annotation": {"route": row["route"], "spef_sha256": route["spef_sha256"]},
    }

    def coefficients(field):
        return {
            op: [np.array(a) for a in values] for op, values in shared[field].items()
        }

    return Stream(
        circuit,
        row["samples_sha256"],
        coefficients("prior"),
        coefficients("correction"),
        np.array(route["cap_ff"]),
        *(np.array(row[k]) for k in ARRAYS),
        read,
    )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--reference", choices=REFERENCES, default="tile680")
    parser.add_argument("--read", type=int, help="override the fixed read delay in ps")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--export", action="store_true", help="save all fits from the six-launch traces"
    )
    action.add_argument(
        "--check", action="store_true", help="compare all fits with the traces"
    )
    action.add_argument(
        "--words",
        nargs="+",
        type=lambda s: int(s, 16),
        help="unsigned 64-bit hex words",
    )
    args = parser.parse_args()
    if args.read is not None and (args.read <= 0 or not args.words):
        parser.error("--read needs a positive delay and --words")
    torch.set_num_threads(1)
    if args.words:
        model = restore(args.reference)
        if args.read is not None:
            model.read = args.read
        try:
            bits, data = model.replay(args.words)
        except ValueError as error:
            parser.error(str(error))
        print(
            json.dumps(model.assess(args.words, bits, data), indent=2, allow_nan=False)
        )
    else:
        raw = archive()
        if args.export:
            ARCHIVE.write_bytes(gzip.compress(raw, mtime=0))
        elif raw != gzip.decompress(ARCHIVE.read_bytes()):
            raise ValueError("archived fit differs from raw calibration")
        print(ARCHIVE, ARCHIVE.stat().st_size)
