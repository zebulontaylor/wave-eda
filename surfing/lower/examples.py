"""Write six-word training and holdout bursts with independent arithmetic answers."""

import argparse
from pathlib import Path


def distance(word):
    xor = (word >> 12) ^ (word & 0xfff)
    return sum(((xor >> (3*i)) & 7).bit_count() << (2*i) for i in range(4))


def dot(word):
    def lane(i):
        return (word >> (4*i)) & 15
    return sum(lane(i) * lane(i+4) for i in range(4))


# Keep the dot-product prefix from wave-array/surfing/patterns.py.
BURSTS = {
    "add8_wave": (16, 9, lambda x: (x & 255) + (x >> 8),
                  [0, 0xffff, 0x01ff, 0x00ff, 0x00ff, 0x5566],
                  [0x8000, 0x8080, 0x807f, 0xfeff, 0xfffe, 0x7f7f]),
    "small_hd_wave": (24, 8, distance,
                      [0, 0xfff000, 0x000249, 0x000db6, 0x000db6, 0xabcdef],
                      [0x555555, 0x555aaa, 0x33317a, 0x333e85, 0xfedcba, 0xabc123]),
    "parity_wave": (64, 1, lambda x: x.bit_count() & 1,
                    [0, 1, 2**64 - 1, 2**63, 2**63, 0x5a5aa5a5],
                    [3, 7, 2**64 - 2, 2**63 - 2, 0x5555555555555555, 0xabcdef0]),
    "dot4_wave": (32, 10, dot,
                  [0, 0xffffffff, 0x0c09e8f3, 0xb7ce99ff, 0xfba4abef, 0xfba4abef],
                  [0xffff0000, 0xffffefff, 0xe8f30c09, 0x99ffb7ce, 0xabeffba4, 0x12345678]),
}


def vectors(name, holdout=False):
    ni, no, reference, train, test = BURSTS[name]
    return "".join(f"{word:0{(ni+3)//4}x} {reference(word):0{(no+3)//4}x}\n"
                   for word in (test if holdout else train))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("build/surf_lower"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for top in BURSTS:
        for suffix in ("", "_holdout"):
            (args.out / f"{top}{suffix}.hex").write_text(vectors(top, bool(suffix)))
