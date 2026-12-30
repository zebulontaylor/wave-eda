"""Check the registered boundaries of one wave candidate in a Yosys netlist."""

import argparse
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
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
SKY130 = "sky130_fd_sc_hd__"
# Allow only combinational families with a single output. In particular,
# an enabled flop or a latch must never be traversed as combinational logic.
SKY_GATES = re.compile(
    SKY130 + r"(?:n?(?:and|or)[234]b{0,2}|xn?or[23]|maj3|mux2i?|mux4|"
    r"a[1-4b]+oi?|o[1-4b]+ai?|(?:clk)?(?:buf|inv)|"
    r"clkdlybuf4s[0-9]+|dlygate4sd[123]|dlymetal6s[246]s)_[0-9]+"
)


def read_mapped(data, top):
    modules = json.loads(data)["modules"]
    if top not in modules:
        raise ValueError(f"{top}: missing from mapped netlist")
    module = modules[top]
    for inst, cell in module["cells"].items():
        kind = cell["type"]
        if kind == "$scopeinfo" and not cell["connections"]:
            continue
        # The lab writes Liberty black boxes into mapped.json. Check each
        # pin against its declaration so a missing input cannot hide a path.
        if not kind.startswith(SKY130) or kind not in modules:
            raise ValueError(f"{inst}: expected a mapped SKY130 HD cell, got {kind}")
        ports = modules[kind]["ports"]
        directions = {pin: port["direction"] for pin, port in ports.items()}
        pins = cell["connections"]
        if (directions != cell["port_directions"] or pins.keys() != ports.keys()
                or any(len(bits) != 1 for bits in pins.values())):
            raise ValueError(f"{inst}: pin mismatch for {kind}")
    return module


def is_flop(kind):
    return kind == FF or re.fullmatch(SKY130 + r"dfxtp_[0-9]+", kind) is not None


def read_manifest(path):
    return validate_manifest(json.loads(path.read_text()))


def check_identifier(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"expected a simple identifier, got {name!r}")


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or set(manifest) != {"top", "clock", "launch", "capture"}:
        raise ValueError("manifest requires exactly top, clock, launch and capture")
    names = [manifest["top"], manifest["clock"]]
    for role in ("launch", "capture"):
        ports = manifest[role]
        if not isinstance(ports, list) or not ports:
            raise ValueError(f"{role} must be a nonempty list of port names")
        names.extend(ports)
    for name in names:
        check_identifier(name)
    if len(set(names[1:])) != len(names) - 1:
        raise ValueError("clock, launch and capture ports must be distinct")
    return manifest


def elaborate(top, sources, *, merge=False):
    # Map arithmetic to single-bit gates so a truncated operand cannot look
    # connected just because another bit of the same vector reaches the output.
    # Expose enables before mapping and fold constant gate inputs afterward.
    merge_pass = "opt_merge t:$_DFF_P_;" if merge else ""
    passes = (
        f"hierarchy -check -top {top}; proc; flatten -noscopeinfo; check -assert; "
        f"opt_dff -keepdc; techmap; opt_expr -keepdc; {merge_pass} opt_clean; check -assert"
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
    if len(bits) == 1 and not signal.get("offset"):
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
        if not port["bits"]:
            raise ValueError(f"{name}: empty port")
        for bit, label in bit_names(name, port):
            if not isinstance(bit, int) or bit in result:
                raise ValueError(f"{label}: expected a distinct signal bit")
            result[bit] = label
    return result


def check(module, manifest):
    return _check(module, manifest, allow_bypass=False)


def check_surfing(module, manifest, *, allow_bypass=False):
    """Return direct RTL endpoints separately so a pulse scheduler can relay them."""
    return _check(module, manifest, allow_bypass=allow_bypass)


def _check(module, manifest, *, allow_bypass):
    clock = port_bits(module, [manifest["clock"]], "input")
    if len(clock) != 1:
        raise ValueError("clock must be a single input bit")
    launch = port_bits(module, manifest["launch"], "input")
    capture = port_bits(module, manifest["capture"], "output")
    inputs = {}
    for name, port in module["ports"].items():
        if port["direction"] == "input":
            for bit, label in bit_names(name, port):
                if bit in inputs:
                    raise ValueError(f"{label}: aliased input bit {inputs[bit]}")
                inputs[bit] = label
        elif port["direction"] == "inout":
            raise ValueError(f"{name}: inout ports are unsupported")

    labels = dict(inputs)
    for name, net in module["netnames"].items():
        if not net["hide_name"]:
            for bit, label in bit_names(name, net):
                labels.setdefault(bit, label)

    drivers = {}
    for inst, cell in module["cells"].items():
        for pin, direction in cell.get("port_directions", {}).items():
            if direction == "output":
                for bit in cell["connections"][pin]:
                    if bit in inputs or bit in drivers:
                        raise ValueError(f"{inst}/{pin}: multiple drivers for bit {bit}")
                    drivers[bit] = inst, pin, cell

    def driver(bit, endpoint):
        if bit in inputs:
            raise ValueError(f"{endpoint}: raw input {inputs[bit]} bypasses the launch bank")
        if bit in ("x", "z"):
            raise ValueError(f"{endpoint}: unsupported {bit} in the data path")
        if bit not in drivers:
            raise ValueError(f"{endpoint}: no supported driver for {bit!r}")
        return drivers[bit]

    def data_pin(inst, pin, cell, endpoint):
        pins = cell["connections"]
        clk = "C" if cell["type"] == FF else "CLK"
        if pin != "Q" or set(pins) != {"D", "Q", clk}:
            raise ValueError(f"{endpoint}: unexpected flop pins at {inst}")
        if pins[clk] != list(clock):
            raise ValueError(f"{endpoint}: expected posedge {manifest['clock']}")
        return pins["D"][0]

    launches = {}
    endpoints = {}
    internal = {}
    fanin = {}
    sources = {}
    for output, endpoint in capture.items():
        inst, pin, cell = driver(output, endpoint)
        if not is_flop(cell["type"]):
            raise ValueError(f"{endpoint}: expected a rising-edge capture flop, got {cell['type']}")
        root = data_pin(inst, pin, cell, endpoint)
        endpoints[endpoint] = inst + "/D", root
        pending = [root]
        while pending:
            bit = pending.pop()
            if bit in fanin or bit in ("0", "1"):
                continue
            inst, pin, cell = driver(bit, endpoint)
            kind = cell["type"]
            if is_flop(kind):
                source = data_pin(inst, pin, cell, endpoint)
                if source not in launch:
                    label = labels.get(bit, inst)
                    raise ValueError(f"{endpoint}: unexpected state at {label}, expected a launch flop")
                name = launch[source]
                launch_pin = inst + "/Q"
                if launches.setdefault(name, launch_pin) != launch_pin:
                    raise ValueError(f"{endpoint}: multiple launch flops for {name}")
                sources[bit] = {name}
                fanin[bit] = []
            elif kind in GATES or SKY_GATES.fullmatch(kind):
                internal[bit] = inst + "/" + pin
                fanin[bit] = [
                    value for port, direction in cell["port_directions"].items()
                    if direction == "input" for value in cell["connections"][port]
                    if value not in ("0", "1")
                ]
                pending.extend(fanin[bit])
            else:
                raise ValueError(f"{endpoint}: unsupported {kind} at {inst}")

    # Propagate launch sets once through shared logic, including reconvergent
    # paths. Mapped JSON bypasses the Yosys loop check used for RTL.
    try:
        for bit in TopologicalSorter(fanin).static_order():
            if bit in internal:
                sources[bit] = set().union(*(sources[pred] for pred in fanin[bit]))
    except CycleError as error:
        pin = internal[error.args[1][0]]
        raise ValueError(f"combinational loop at {pin}") from error

    captures = {}
    bypasses = {}
    for endpoint, (pin, root) in endpoints.items():
        if not sources.get(root):
            raise ValueError(f"{endpoint}: no launch path")
        if root not in internal:
            source, = sources[root]
            if not allow_bypass or drivers[root][2]["type"] != FF:
                raise ValueError(f"{endpoint}: direct register bypass from {source}")
            bypasses[endpoint] = source
        captures[endpoint] = {"pin": pin, "launch": sorted(sources[root])}
    for label in launch.values():
        if label not in launches:
            raise ValueError(f"{label}: no launch path to the capture bank")
    result = dict(top=manifest["top"], clock=manifest["clock"], launch=launches,
                  capture=captures, internal=sorted(internal.values()))
    if bypasses:
        if len(bypasses) == len(captures):
            raise ValueError("direct register bypass on every output. Include a combinational data path")
        result["bypasses"] = bypasses
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("sources", type=Path, nargs="*")
    parser.add_argument("--mapped", type=Path, help="read the SKY130 HD mapped.json instead of RTL")
    parser.add_argument("--merge", action="store_true",
                        help="merge identical plain positive-edge RTL flops before checking")
    parser.add_argument("--out", type=Path, help="write bit and pin mapping as JSON")
    args = parser.parse_args()
    if bool(args.sources) == bool(args.mapped):
        parser.error("supply RTL sources or --mapped, exclusively")
    if args.merge and args.mapped:
        parser.error("--merge is only available for RTL")
    try:
        manifest = read_manifest(args.manifest)
        top = manifest["top"]
        if args.mapped:
            data = args.mapped.read_bytes()
            module = read_mapped(data, top)
        else:
            module = elaborate(top, args.sources, merge=args.merge)
        result = check(module, manifest)
        if args.mapped:
            result["sha256"] = sha256(data).hexdigest()
        if args.out:
            args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    print(f"PASS {top} structure, {len(result['launch'])} launch bits, "
          f"{len(result['capture'])} capture bits, {len(result['internal'])} gates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
