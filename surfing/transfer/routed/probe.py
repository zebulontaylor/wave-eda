"""Reduce an annotated dot or tile to its timing trees, launchers and their wires."""

from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256

from ..clock import BUILD

# Loading inset.samples exposes the sibling physical package.
# isort: split
from surfing.compact_rc.dot import ROUTE, dot_design
from surfing.extracted.run import simulate, stage

WORK = BUILD / "routed"
DOT = ROUTE.parent / "dot4_inset"
CASES = {
    "auto720_coupled": ("tt", 720),
    "auto640_coupled": ("tt", 640),
    "tight720_coupled": ("tt", 720),
    "tight640_coupled": ("tt", 640),
    "tight600_coupled": ("tt", 600),
    "tight460_ff": ("ff", 460),
    "tight2160_ss": ("ss", 2160),
    "tile640_coupled": ("tt", 640),
    "tile680_coupled": ("tt", 680),
    "dot630_coupled": ("tt", 630),
    "dot720_coupled": ("tt", 720),
    "dot640_coupled": ("tt", 640),
    "dot620_coupled": ("tt", 620),
    "dot460_ff": ("ff", 460),
    "dot2160_ss": ("ss", 2160),
    "heavy": ("tt", 960),
    "split690": ("tt", 690),
    "split700": ("tt", 700),
    "split710": ("tt", 710),
}


def trial(route, period, *, coupled=True, corner="tt"):
    return dot_design(
        DOT.parent / route,
        period,
        70,
        (55, 55, 80, 95, 115),
        coupled=coupled,
        corner=corner,
    )


def design(case):
    corner, period = CASES[case]
    if case.startswith("split"):
        from surfing.compact_wire.split import prepare, select, tune

        ladder = (
            (55, 55, 80, 95, 115) if period == 690 else (55, 55, 70, 80, 95, 115, 130)
        )
        if period == 700:
            ladder = (55, 55, 70, 80, 95, 95, 115, 115, 115, 95, 115)
        return select(tune(prepare(ROUTE, "strong", 6, period, 100), ladder), ROUTE)
    if case == "heavy":
        from surfing.compact_wire.run import prepare

        return prepare(ROUTE, "strong", 6, period, 70, heavy=True)
    route = DOT
    for prefix, name in (
        ("auto", "dot4_auto"),
        ("tight", "dot4_tight"),
        ("tile", "cut2_tx2"),
    ):
        if case.startswith(prefix):
            route = DOT.parent / name
    return trial(route.name, period, corner=corner)


def reduce(d):
    """Keep coupling between active nets and ground the other ends at the cut."""
    text = d["deck"].splitlines()
    lines = []
    nodes = set()
    neighbors = defaultdict(list)
    for line in text:
        if line.startswith(("Xg", "Xrx", "Cq", ".save", "Crc")):
            continue
        if line.startswith("Rrc"):
            a, b = line.split()[1:3]
            neighbors[a].append(b)
            neighbors[b].append(a)
        elif line == ".control":
            break
        else:
            lines.append(line)
            if line.startswith(("X", "Cpad")):
                nodes.update(line.split()[1:-2])
    # A fast input controls two precharge and two boost transistors.
    leaves = d["pins"]["leaves"]
    for bank in leaves[1:]:
        for pin in bank:
            nodes.add(pin)
            lines.append(f"Cfast{pin} {pin} 0 7f")
    todo = list(nodes)
    while todo:
        for pin in neighbors[todo.pop()]:
            if pin not in nodes:
                nodes.add(pin)
                todo.append(pin)
    for pin in sorted(nodes):
        if pin.startswith("pin_xg"):
            lines.append(f"Cload{pin} {pin} 0 3f")
    for line in text:
        if line.startswith(("Rrc", "Crc")):
            name, a, b, value = line.split()
            if a not in nodes and b not in nodes:
                continue
            if a not in nodes:
                a, b = b, "0"
            if b not in nodes:
                b = "0"
            lines.append(f"{name} {a} {b} {value}")
    pins = ["clk", *(p for bank in leaves for p in bank)]
    pins.extend(f"{rail}{i}" for i in d["graph"]["inputs"] for rail in "tn")
    if any(p not in nodes for p in pins):
        raise ValueError("timing probe missing a driven pin")
    lines.extend(f".save v({p})" for p in pins)
    lines.extend(text[text.index(".control") :])
    return d | {"deck": "\n".join(lines) + "\n"}


def run(case, *, target=None):
    d = reduce(design(case) if target is None else target)
    folder = WORK / case
    stage(d, folder)
    simulate(folder)
    print(case, sha256(d["deck"].encode()).hexdigest(), flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="+", choices=CASES)
    for case in parser.parse_args().cases:
        run(case)
