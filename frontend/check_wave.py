"""Check the registered boundaries of one wave candidate in a Yosys netlist."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


GATES = {
    "$_NOT_", "$_AND_", "$_NAND_", "$_ANDNOT_", "$_OR_", "$_NOR_",
    "$_ORNOT_", "$_XOR_", "$_XNOR_", "$_MUX_", "$_NMUX_",
}
FF = "$_DFF_P_"


def read_manifest(path):
    manifest = json.loads(path.read_text())
    if not isinstance(manifest, dict) or set(manifest) != {"top", "clock", "launch", "capture"}:
        raise ValueError("manifest requires exactly top, clock, launch and capture")
    names = [manifest["top"], manifest["clock"]]
    for role in ("launch", "capture"):
        ports = manifest[role]
        if not isinstance(ports, list) or not ports:
            raise ValueError(f"{role} must be a nonempty list of port names")
        names.extend(ports)
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(f"expected a simple identifier, got {name!r}")
    if len(set(names[1:])) != len(names) - 1:
        raise ValueError("clock, launch and capture ports must be distinct")
    return manifest


def elaborate(top, sources):
    # Map arithmetic to single-bit gates so a truncated operand cannot look
    # connected just because another bit of the same vector reaches the output.
    passes = (
        f"hierarchy -check -top {top}; proc; flatten -noscopeinfo; check -assert; "
        "techmap; opt_clean; check -assert"
    )
    with tempfile.TemporaryDirectory() as directory:
        netlist = Path(directory) / "netlist.json"
        subprocess.run(
            ["yosys", "-q", "-f", "verilog -sv -noautowire", "-p", passes,
             "-o", netlist, *(path.absolute() for path in sources)],
            check=True,
        )
        return json.loads(netlist.read_text())["modules"][top]


def bit_names(name, signal):
    bits = signal["bits"]
    if len(bits) == 1:
        yield bits[0], name
        return
    offset = signal.get("offset", 0)
    indices = range(offset, offset + len(bits))
    if signal.get("upto"):
        indices = reversed(indices)
    for bit, index in zip(bits, indices):
        yield bit, f"{name}[{index}]"


def port_bits(module, names, direction):
    result = {}
    for name in names:
        port = module["ports"].get(name)
        if not port or port["direction"] != direction:
            raise ValueError(f"{name}: expected a top-level {direction} port")
        for bit, label in bit_names(name, port):
            if not isinstance(bit, int) or bit in result:
                raise ValueError(f"{label}: expected a distinct signal bit")
            result[bit] = label
    return result


def check(module, manifest):
    clock = port_bits(module, [manifest["clock"]], "input")
    if len(clock) != 1:
        raise ValueError("clock must be a single input bit")
    launch = port_bits(module, manifest["launch"], "input")
    capture = port_bits(module, manifest["capture"], "output")
    inputs = {}
    for name, port in module["ports"].items():
        if port["direction"] == "input":
            inputs.update(bit_names(name, port))
        elif port["direction"] == "inout":
            raise ValueError(f"{name}: inout ports are unsupported")

    labels = dict(inputs)
    for name, net in module["netnames"].items():
        if not net["hide_name"]:
            for bit, label in bit_names(name, net):
                labels.setdefault(bit, label)

    drivers = {}
    for cell in module["cells"].values():
        for pin, direction in cell.get("port_directions", {}).items():
            if direction == "output":
                for bit in cell["connections"][pin]:
                    drivers[bit] = cell

    def driver(bit, endpoint):
        if bit in inputs:
            raise ValueError(f"{endpoint}: raw input {inputs[bit]} bypasses the launch bank")
        if bit in ("x", "z"):
            raise ValueError(f"{endpoint}: unsupported {bit} in the data path")
        if bit not in drivers:
            raise ValueError(f"{endpoint}: no supported driver for {bit!r}")
        return drivers[bit]

    def data_pin(cell, endpoint):
        pins = cell["connections"]
        if pins["C"] != list(clock):
            raise ValueError(f"{endpoint}: expected posedge {manifest['clock']}")
        return pins["D"][0]

    launches = {}
    gates = set()
    for output, endpoint in capture.items():
        cell = driver(output, endpoint)
        if cell["type"] != FF:
            raise ValueError(f"{endpoint}: expected a rising-edge capture flop, got {cell['type']}")
        root = data_pin(cell, endpoint)
        pending = [root]
        seen = set()
        reached_launch = False
        while pending:
            bit = pending.pop()
            if bit in seen or bit in ("0", "1"):
                continue
            seen.add(bit)
            cell = driver(bit, endpoint)
            kind = cell["type"]
            if kind == FF:
                source = data_pin(cell, endpoint)
                if source not in launch:
                    label = labels.get(bit, cell["attributes"].get("src", str(bit)))
                    raise ValueError(f"{endpoint}: unexpected state at {label}, expected a launch flop")
                if bit == root:
                    raise ValueError(f"{endpoint}: direct register bypass from {launch[source]}")
                if launches.setdefault(source, bit) != bit:
                    raise ValueError(f"{endpoint}: multiple launch flops for {launch[source]}")
                reached_launch = True
            elif kind in GATES:
                gates.add(bit)
                for pin, direction in cell["port_directions"].items():
                    if direction == "input":
                        pending.extend(cell["connections"][pin])
            else:
                location = cell["attributes"].get("src", "unknown location")
                raise ValueError(f"{endpoint}: unsupported {kind} at {location}")
        if not reached_launch:
            raise ValueError(f"{endpoint}: no launch path")
    for bit, label in launch.items():
        if bit not in launches:
            raise ValueError(f"{label}: no launch path to the capture bank")
    return len(launches), len(capture), len(gates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        manifest = read_manifest(args.manifest)
        top = manifest["top"]
        module = elaborate(top, args.sources)
        launch, capture, gates = check(module, manifest)
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    print(f"PASS {top} structure, {launch} launch bits, {capture} capture bits, {gates} gates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
