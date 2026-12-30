"""Continuous paired-pulse timing for the Ethernet syndrome kernels."""

from hashlib import sha256
from pathlib import Path

from ..compiled.samples import emit
from ..predict import load
from ..routed.portable import encode

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
BENCH = WORKSPACE / "wave-array/build/fec/bench"
GRAPHS = WORKSPACE / "wave-eda/build/surf_lower/linear"
PHYSICAL = WORKSPACE / "wave-physical/surfing/fec"
REFERENCE = HERE.parent / "backannotate/phase760_fit.json"
KERNELS = {
    "fec4_wave": (1, 40, 10),
    "fec8_wave": (2, 80, 10),
    "fec8x30_wave": (3, 80, 300),
}


def fingerprint(value):
    return sha256(encode(value)).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value) + b"\n")


def fixture(graph, folder=BENCH):
    """Read all wave-fec kernel checks. Only complete codeword beats count as traffic."""
    column, width, outputs = KERNELS[graph["name"]]
    if emit.launch_ids(graph)[-1] + 1 != width or len(graph["outputs"]) != outputs:
        raise ValueError("wrong Ethernet kernel dimensions")
    plan = load(folder / "plan.json")
    for name, key in (("kernels", "kernels"), ("fec", "stream")):
        if (
            sha256((folder / f"{name}.hex").read_bytes()).hexdigest()
            != plan[key + "_sha256"]
        ):
            raise ValueError(f"changed {name} fixture")
    data = (folder / "kernels.hex").read_text().splitlines()
    count, *control = (folder / "fec.hex").read_text().splitlines()
    if int(count) != plan["cycles"] or int(count) != len(data):
        raise ValueError("incomplete stream")
    rows, valid = [], []
    for j, (entry, slot) in enumerate(zip(data, control, strict=True)):
        fields = [int(word, 16) for word in entry.split()]
        reset, tx, word = slot.split()
        if (
            len(fields) != 4
            or fields[0] != int(word, 16)
            or not 0 <= fields[0] < 2**80
            or reset not in ("0", "1")
            or tx not in ("0", "1")
        ):
            raise ValueError(f"invalid slot {j}")
        rows.append((fields[0] % (1 << width), fields[column]))
        valid.append((reset, tx) == ("0", "1"))
    issued = [False] * len(rows)
    prev = -1
    for frame in plan["frames"]:
        a, b = frame["first"], frame["last"]
        if (
            not prev < a <= b < len(rows)
            or sum(valid[a : b + 1]) != 68
            or not valid[a]
            or not valid[b]
        ):
            raise ValueError("incomplete or overlapping codeword")
        issued[a : b + 1] = valid[a : b + 1]
        prev = b
    return [(x, y, live) for (x, y), live in zip(rows, issued, strict=True)]
