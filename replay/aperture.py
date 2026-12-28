#!/usr/bin/env python3
"""Look for visible transitions and wrong bits near captures in one GPURTL QWAV."""

import argparse
import json
import mmap
import re
import struct


# GPURTL tools/gpurtl_formats.py, QWAV_HEADER, version 1.
HEADER = struct.Struct("<8sIIIIQQ16sI")


def parse_ps(value):
    match = re.fullmatch(r"([0-9]+)(?:\.([0-9]{1,3}))?", value)
    if not match:
        raise argparse.ArgumentTypeError("expected nonnegative ps with up to three decimal places")
    return int(match[1] + (match[2] or "").ljust(3, "0"))


def inspect_wave(data, net, at, setup, hold, expect=None, step=None):
    """Times are in fs. The first expected bit belongs to the first capture."""
    if len(data) < HEADER.size:
        raise ValueError("truncated QWAV header")
    magic, nets, cycles, bins, trace, period, t0, design, size = HEADER.unpack_from(data)
    if magic != b"GPURTLQ\x01":
        raise ValueError("expected a GPURTL QWAV v1 file")
    if not nets or not cycles or not period or not 64 <= bins <= 1024 or bins % 64:
        raise ValueError("invalid QWAV dimensions or period")
    start = HEADER.size + size
    if len(data) != start + cycles * nets * (bins // 8):
        raise ValueError("QWAV size disagrees with header")
    names = data[HEADER.size:start].decode().split("\0")
    if len(names) != nets + 1 or names[-1] != "":
        raise ValueError("invalid QWAV name table")
    if not net or names.count(net) != 1:
        raise ValueError(f"expected exactly one net named {net!r}")
    index = names.index(net)

    def bit(tick):
        cycle, slot = divmod(tick, bins)
        offset = start + (cycle * nets + index) * (bins // 8)
        return (data[offset + slot // 8] >> (slot % 8)) & 1

    if step is None:
        step = period
    if step <= 0 or min(at, setup, hold) < 0:
        raise ValueError("step must be positive and other times nonnegative")
    if expect is not None and (not expect or set(expect) - {"0", "1"}):
        raise ValueError("--expect needs a sequence of 0 and 1 bits")

    samples = []
    for i, target in enumerate(expect if expect is not None else [None]):
        capture = at + i * step
        # Compare times in units of fs / bins to keep fractional bin widths exact.
        center = (capture - t0) * bins
        lo, hi = center - setup * bins, center + hold * bins
        # An edge rounded to tick k can be half a bin to either side.
        # Include ties at both ends and require a preceding value for each edge.
        first = (2 * lo + period - 1) // (2 * period)
        last = (2 * hi + period) // (2 * period)
        if first < 1 or last >= cycles * bins:
            raise ValueError(f"capture {i} needs more waveform history or tail")
        edges = []
        for tick in range(first, last + 1):
            if bit(tick) != bit(tick - 1):
                cycle, slot = divmod(tick, bins)
                edges.append({"cycle": cycle, "bin": slot, "to": bit(tick),
                              "in_window": lo <= tick * period <= hi})
        value = bit(center // period)
        expected = int(target) if target is not None else None
        samples.append({"at_ps": capture / 1000, "value": value, "expected": expected,
                        "mismatch": expected is not None and value != expected,
                        "edges": edges})
    return {"diagnostic_only": True, "net": net, "trace": trace, "design_id": design.hex(),
            "bins_per_cycle": bins, "cycle_fs": period, "t0_fs": t0,
            "setup_ps": setup / 1000, "hold_ps": hold / 1000, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qwav")
    parser.add_argument("--net", required=True, help="exact scalar QWAV name")
    parser.add_argument("--at-ps", type=parse_ps, required=True, help="absolute first capture")
    parser.add_argument("--setup-ps", type=parse_ps, required=True)
    parser.add_argument("--hold-ps", type=parse_ps, required=True)
    parser.add_argument("--expect", help="one bit per capture, earliest first (default: one stability check)")
    parser.add_argument("--step-ps", type=parse_ps, help="capture spacing (default: QWAV period)")
    args = parser.parse_args()
    try:
        with open(args.qwav, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            report = inspect_wave(data, args.net, args.at_ps, args.setup_ps, args.hold_ps,
                                  args.expect, args.step_ps)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return int(any(s["edges"] or s["mismatch"] for s in report["samples"]))


if __name__ == "__main__":
    raise SystemExit(main())
