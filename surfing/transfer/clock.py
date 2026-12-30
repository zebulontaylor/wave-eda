"""Time a single loaded spine without any arithmetic gates or data sources."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

import numpy as np

from ..inset.samples import CASES, circuit, connected, edges, payload_sha256

HERE = Path(__file__).resolve().parent
BUILD = HERE.parents[1] / "build/surfing/transfer"


def spine(design):
    """One fourth of each balanced timing tree, with fixed fast-pin loads."""
    deck = design["deck"]
    text = (
        deck[: deck.index("Vclear")]
        + deck[deck.index("Xb0_neg0") : deck.index("Xb1_neg0")]
    )
    outputs = []
    for level, pins in enumerate(design["pins"]["leaves"]):
        if len(pins) % 4 or len(design["pins"]["spines"]) != 4:
            raise ValueError("expected four symmetric spines")
        # TX4 connects two NAND stacks. All other leaves drive one lean gate.
        for pin in pins[: len(pins) // 4]:
            text += f"Cproxy{pin} {pin} 0 {10 if level == 0 else 7}f\n"
            outputs.append(pin)
    text += "".join(f".save v({p})\n" for p in ["clk", *outputs])
    text += deck[deck.index(".control") :]
    if any(
        line.startswith(("Xtx", "Xg", "Vd")) and not line.startswith("Vdd")
        for line in text.splitlines()
    ):
        raise ValueError("a data path entered the timing probe")
    return design | {"deck": text}


def signature(probe):
    digest = sha256()
    for key, value in sorted(connected.files(probe, "inset_gds").items()):
        digest.update(key.encode())
        digest.update(value.encode())
    return digest.hexdigest()


def measure(design, folder, *, simulate):
    probe = spine(design)
    if simulate:
        folder.mkdir(parents=True, exist_ok=False)
    connected.simulate(probe, "inset_gds", folder, not simulate)
    raw = folder / "trace.raw"
    t, v = connected.read_raw(raw, probe["source"]["stop_ps"])
    supply = probe["supply_v"]
    roots = edges(t, v["clk"], supply / 2)["rise_ps"]
    if len(roots) != len(probe["source"]["words"]):
        raise ValueError("unexpected probe launch count")
    # Pins sharing one leaf have identical load, wire and source.
    groups = []
    for j, pins in enumerate(probe["pins"]["leaves"]):
        stride = 4 if j == 0 else 8
        level = []
        for pin in pins[: len(pins) // 4 : stride]:
            wave = edges(t, v[pin], supply / 2)
            level.append(
                [
                    [round(1000 * (a - r)), round(1000 * (b - r))]
                    for a, b, r in zip(
                        wave["rise_ps"], wave["fall_ps"], roots, strict=True
                    )
                ]
            )
        groups.append(level)
    return {
        "probe_sha256": signature(probe),
        "samples_sha256": payload_sha256(raw),
        "leaves_fs": groups,
    }


def unpack(design, probe):
    if signature(spine(design)) != probe["probe_sha256"]:
        raise ValueError("wrong timing probe")
    groups = probe["leaves_fs"]
    return [
        np.repeat(np.array(group, dtype=float), 4 if j == 0 else 8, axis=0)[
            : len(pins) // 4
        ]
        / 1000
        for j, (pins, group) in enumerate(
            zip(design["pins"]["leaves"], groups, strict=True)
        )
    ]


def estimate(design, probe, nominal, reference, train):
    """Transfer each timing change relative to one connected TT480 calibration."""
    old = unpack(nominal, reference)
    new = unpack(design, probe)
    measured = np.array(train["fast_fs"]) / 1000
    result = np.empty(
        (sum(map(len, design["pins"]["leaves"])) + 192, *new[0].shape[1:])
    )
    for j, (prior, target) in enumerate(zip(old, new, strict=True)):
        ids = [int(p[1:]) for p in nominal["pins"]["leaves"][j]]
        actual = measured[ids].reshape(4, *prior.shape).mean(axis=0)
        # Separate startup from subsequent launches. Never copy word-specific timing.
        delta = actual - prior
        delta[:, 1:] = delta[:, 1:].mean(axis=1, keepdims=True)
        if len(prior) != len(target):
            delta = delta.mean(axis=0)
        times = np.tile(target + delta, (4, 1, 1))
        dest = [int(p[1:]) for p in design["pins"]["leaves"][j]]
        result[dest] = times
    result[:256] = result[np.array(design["graph"]["input_bits"]) * 4]
    return result


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("cases", nargs="+", choices=CASES)
    p.add_argument("--simulate", action="store_true")
    p.add_argument("--out", type=Path, default=BUILD / "probes.json")
    args = p.parse_args()
    items = {}
    for case in args.cases:
        result = measure(circuit(case), BUILD / case, simulate=args.simulate)
        items[case] = result
        print(case, result["samples_sha256"], flush=True)
    args.out.write_text(json.dumps(items, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
