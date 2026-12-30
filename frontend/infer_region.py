"""Infer a checked whole-module region from registered SystemVerilog."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from . import check_wave
else:
    import check_wave


def _infer_top(sources):
    # Keep all roots visible. Yosys -auto-top can pick one even when several
    # modules are uninstantiated, e.g. a candidate and its registered baseline.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "hierarchy.json"
        subprocess.run(["yosys", "-q", "-f", "verilog -sv -noautowire",
                        "-p", "setattr -mod -unset top; hierarchy; proc",
                        "-o", path, *sources], check=True)
        modules = json.loads(path.read_text())["modules"]

    children = {cell["type"] for m in modules.values() for cell in m["cells"].values()}
    # A parameter override instantiates a specialization. Its original module
    # definition can remain in the design with no direct instances.
    for name, module in modules.items():
        if name.startswith("$paramod") and name in children:
            children.add(module["attributes"].get("hdlname", name))
    roots = sorted(modules.keys() - children)
    if not roots:
        raise ValueError("no top module found. Supply its RTL source or select a module with --top NAME")
    if len(roots) > 1:
        raise ValueError(f"ambiguous top modules ({', '.join(roots)}). Select one with --top NAME")
    return roots[0]


def _infer_clock(module):
    clocks = set()
    for name, cell in module["cells"].items():
        kind = cell["type"]
        if kind == check_wave.FF:
            clocks.add(cell["connections"]["C"][0])
        elif kind not in check_wave.GATES:
            location = cell["attributes"].get("src", name)
            raise ValueError(f"unsupported {kind} at {location}. Use plain rising-edge registers "
                             "without reset or enable and combinational logic between them")
    if not clocks:
        raise ValueError("no rising-edge registers found. Register the inputs and outputs")
    ports = module["ports"]
    if len(clocks) != 1:
        labels = {bit: label for name, port in ports.items() if port["direction"] == "input"
                  for bit, label in check_wave.bit_names(name, port)}
        names = sorted(labels.get(bit, f"internal bit {bit}") for bit in clocks)
        raise ValueError(f"multiple clocks ({', '.join(names)}). Use one clock for both banks")
    clock, = clocks
    matches = [name for name, port in ports.items()
               if port["direction"] == "input" and port["bits"] == [clock]]
    if len(matches) != 1:
        raise ValueError("connect both register banks directly to a single-bit input clock")
    return matches[0]


def infer_manifest(sources, *, top=None, merge=False, allow_bypass=False):
    """Select every data port in declaration order and check all of its bits."""
    sources = [Path(p).absolute() for p in sources]
    if not sources:
        raise ValueError("expected at least one RTL source")
    if top is None:
        top = _infer_top(sources)
    check_wave.check_identifier(top)
    module = check_wave.elaborate(top, sources, merge=merge)
    clock = _infer_clock(module)
    ports = module["ports"]
    manifest = check_wave.validate_manifest(dict(
        top=top, clock=clock,
        launch=[n for n, p in ports.items() if p["direction"] == "input" and n != clock],
        capture=[n for n, p in ports.items() if p["direction"] == "output"],
    ))
    check_wave.check_surfing(module, manifest, allow_bypass=allow_bypass)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("sources", type=Path, nargs="+")
    parser.add_argument("--top", help="select a module when the sources have multiple roots")
    parser.add_argument("--merge", action="store_true", help="merge identical launch registers")
    parser.add_argument("--allow-bypass", action="store_true",
                        help="allow registered copies alongside logic for surfing relay insertion")
    parser.add_argument("--out", type=Path, help="write the manifest to this file (default stdout)")
    args = parser.parse_args()
    try:
        manifest = infer_manifest(args.sources, top=args.top, merge=args.merge,
                                  allow_bypass=args.allow_bypass)
        data = json.dumps(manifest, indent=2) + "\n"
        if args.out:
            if args.out.exists() and any(args.out.samefile(p) for p in args.sources):
                raise ValueError("RTL and manifest paths must be distinct")
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(data)
        else:
            sys.stdout.write(data)
    except subprocess.CalledProcessError as error:
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
