"""Import the propagation-only OpenSTA SDFs from wave-physical/gate."""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from graphlib import TopologicalSorter
import os
from pathlib import Path
import re
import sys


@dataclass(frozen=True)
class Source:
    """Launch flop with leaf clock insertion, CLK→Q delays and port→D wire delays in fs."""

    port: str
    clock_fs: int
    rise_fs: int
    fall_fs: int
    input_rise_fs: int = 0
    input_fall_fs: int = 0


@dataclass(frozen=True)
class Gate:
    """LUT bit zero uses all-low inputs. Input 0 is the low bit of the state.

    For a change on input i, select delays[i * 2**len(inputs) + new_state].
    Each entry gives the rise and fall delay of the output in fs.
    """

    name: str
    inputs: tuple[str, ...]
    lut: int
    delays: tuple[tuple[int, int], ...]


@dataclass
class Circuit:
    sources: dict[str, Source]
    nodes: list[Gate]
    receivers: dict[str, int]
    # Capture D pin to (rise, fall) CLK-to-Q delay in fs.
    capture_delays: dict[str, tuple[int, int]] = field(default_factory=dict)


GPURTL = Path(os.getenv("GPURTL", Path(__file__).resolve().parents[3] / "GPURTL"))
SKY130HD = Path(os.getenv("SKY130HD", Path.home() / "Desktop/AccumulatorEvaluation/OpenROAD/test/sky130hd"))
# Logic functions and pin order come from TT. All delays come from the selected SDF.
LIB = SKY130HD / "sky130_fd_sc_hd__tt_025C_1v80.lib"


@cache
def _readers():
    if not (GPURTL / "sdf/sdf.py").is_file() or not (GPURTL / "cells/liberty.py").is_file():
        raise ValueError("Set GPURTL to the checkout containing sdf/sdf.py and cells/liberty.py")
    if not LIB.is_file():
        raise ValueError(f"Set SKY130HD to the directory containing {LIB.name}")
    sys.path.insert(0, str(GPURTL.resolve()))
    from cells import liberty
    from sdf import sdf

    return sdf, liberty, liberty.parse_liberty(LIB).cells


def _bind(text, sdf, library, open_loads):
    # OpenSTA writes flat CELL records and a top-level INTERCONNECT list.
    # Resolve names against Liberty before GPURTL parses delays and conditions.
    records = re.findall(r'\(CELLTYPE\s+"([^"]+)"\)\s*\(INSTANCE\s+([\w$]+)\)', text)
    kinds = {name: kind for kind, name in records}
    if len(kinds) != len(records):
        raise ValueError("Duplicate SDF instance")
    ports = {}
    for pair in re.findall(r"\(INTERCONNECT\s+(\S+)\s+(\S+)", text):
        for pin in pair:
            if "/" not in pin:
                ports.setdefault(pin, (sdf.G.ARCS_INST_PORT, len(ports)))
            elif pin.endswith("/DIODE"):
                # The passive antenna loads have wires but no IOPATH records.
                kinds.setdefault(pin.split("/")[0], "sky130_fd_sc_hd__diode_2")
            elif pin.endswith("/A") and pin[:-2] in open_loads:
                kinds.setdefault(pin[:-2], open_loads[pin[:-2]])
    unknown = set(kinds.values()) - library.keys()
    if unknown:
        raise ValueError(f"Missing Liberty cells {sorted(unknown)}")
    pins = [{p.name: i for i, p in enumerate(library[t].signal_pins())} for t in kinds.values()]
    return sdf.Cells(top="", design_id=bytes(16), types=[], paths=list(kinds), type_of=[],
                     pin_of=pins, type_name=list(kinds.values()),
                     inst_by_path={name: i for i, name in enumerate(kinds)},
                     insts_by_type={}, port_by_name=ports)


def _gate(inst, cell, paths, conditions, sdf, liberty):
    inputs = [p.name for p in cell.input_pins()]
    outputs = cell.output_pins()
    if len(outputs) != 1 or not 1 <= len(inputs) <= 6:
        raise ValueError(f"{inst}: expected one output and 1–6 inputs")
    name = f"{inst}/{outputs[0].name}"
    states = 1 << len(inputs)
    lut = liberty.compile_truth_table(outputs[0].function, inputs) & ((1 << states) - 1)
    delays = [None] * (len(inputs) * states)
    pins = [p.name for p in cell.signal_pins()]
    input_id = {i: inputs.index(pin) for i, pin in enumerate(pins) if pin in inputs}
    for path in paths:
        if path.in_pin not in input_id or pins[path.out_pin] != outputs[0].name:
            raise ValueError(f"{inst}: invalid IOPATH pins")
        offset = input_id[path.in_pin] * states
        cond = None if path.cond == sdf.G.ARCS_NO_COND else conditions[path.cond]
        if cond:
            # GPURTL packs condition bits in expression order, independently
            # of the Liberty input order used by the logic LUT.
            if not set(cond.pins) <= input_id.keys():
                raise ValueError(f"{inst}: IOPATH condition requires an output pin")
            bits = [input_id[p] for p in cond.pins]
        for state in range(states):
            if cond:
                key = sum(((state >> bit) & 1) << j for j, bit in enumerate(bits))
                if not (cond.table >> key) & 1:
                    continue
            if delays[offset + state] is not None:
                raise ValueError(f"{name}: overlapping IOPATH conditions")
            delays[offset + state] = (path.rise_fs, path.fall_fs)
    if None in delays:
        raise ValueError(f"{name}: incomplete IOPATH coverage")
    return Gate(name, tuple(f"{inst}/{pin}" for pin in inputs), lut, tuple(delays))


def load(sdf: Path) -> Circuit:
    """Return a launch-Q to capture-D graph for a single rising-edge clock."""
    return _region(*read_raw(sdf))


def read_raw(sdf: Path, *, text=None):
    """Return timed gates and wires, flop delays and ports before choosing register banks."""
    reader, liberty, library = _readers()
    if text is None:
        text = sdf.read_text()
    # Some exports omit negative IOPATHs on dummy clock loads. Preserve
    # their input wires only when the netlist confirms the output is open.
    netlist = sdf.with_name("routed.v")
    open_loads = {}
    if netlist.is_file():
        for kind, inst in re.findall(
                r"(sky130_fd_sc_hd__\w+)\s+(clkload\d+)\s*\(\s*\.A\(\w+\)\s*\)\s*;",
                netlist.read_text()):
            open_loads[inst] = kind
    cells = _bind(text, reader, library, open_loads)

    class ReplayParser(reader.Parser):
        # GPURTL discards edge qualifiers when building Iopath records.
        # Check each pin here, including paths nested in COND.
        def _port_spec(self):
            pin, edge = super()._port_spec()
            if pin == "CLK" and library[self.celltype].is_seq:
                if edge != "posedge":
                    self.err("Expected positive-edge CLK to Q delays")
            elif edge is not None:
                self.err(f"Unsupported IOPATH edge qualifier ({edge} {pin})")
            return pin, edge

    try:
        parsed = ReplayParser(text, str(sdf), cells, corner="max").parse()
    except reader.SdfError as error:
        raise ValueError(str(error)) from error

    ports = list(cells.port_by_name)
    pins = [library[kind].signal_pins() for kind in cells.type_name]

    def pin(inst, index, direction):
        if inst == reader.G.ARCS_INST_PORT and direction == "out":
            return ports[index]
        if inst == reader.G.ARCS_INST_PORT:
            raise ValueError(f"Unexpected top-level sink {ports[index]} after capture Q")
        endpoint = pins[inst][index]
        name = f"{cells.paths[inst]}/{endpoint.name}"
        if endpoint.direction != direction:
            raise ValueError(f"{name}: invalid INTERCONNECT direction")
        return name

    gates = {}
    for arc in parsed.netarcs:
        start = pin(arc.from_inst, arc.from_pin, "out")
        end = pin(arc.to_inst, arc.to_pin, "in")
        if arc.flags or end in gates:
            raise ValueError(f"{end}: unsupported or duplicate INTERCONNECT")
        if not end.endswith("/DIODE"):
            gates[end] = Gate(end, (start,), 2, ((arc.rise_fs, arc.fall_fs),) * 2)

    paths = defaultdict(list)
    for path in parsed.arcs:
        if path.flags & ~reader.G.ARC_F_NEGATIVE or path.reject_fs != reader.G.ARCS_NO_LIMIT:
            raise ValueError(f"{sdf}:{path.line}: unsupported IOPATH delay")
        paths[path.inst].append(path)

    flops = {}
    for i, inst in enumerate(cells.paths):
        cell = library[cells.type_name[i]]
        if cell.is_seq:
            if not re.fullmatch(r"sky130_fd_sc_hd__dfxtp_\d+", cell.name) or len(paths[i]) != 1:
                raise ValueError(f"{inst}: expected a single CLK to Q path on dfxtp")
            path = paths[i][0]
            if path.flags:
                raise ValueError(f"{inst}: negative CLK to Q delay")
            pair = pins[i][path.in_pin].name, pins[i][path.out_pin].name
            if pair != ("CLK", "Q") or path.cond != reader.G.ARCS_NO_COND:
                raise ValueError(f"{inst}: invalid CLK to Q path")
            flops[inst] = (path.rise_fs, path.fall_fs)
        elif not cell.fill:
            if not paths[i] and open_loads.get(inst) == cell.name:
                continue
            gate = _gate(inst, cell, paths[i], parsed.conds, reader, liberty)
            if gate.name in gates:
                raise ValueError(f"{gate.name}: multiple drivers")
            gates[gate.name] = gate

    return gates, flops, ports


def _region(gates, flops, ports):
    sources = {}
    receivers = {}
    capture_delays = {}
    launches = {}
    for inst in flops:
        d = f"{inst}/D"
        if d not in gates:
            raise ValueError(f"{d}: missing INTERCONNECT")
        driver, = gates[d].inputs
        if driver in ports and driver != "clk":
            launches[f"{inst}/Q"] = (driver, gates[d].delays[0])
            del gates[d]

    # Propagate the rising clock through the same timed wires and buffers as
    # the data. OpenROAD adds unused dummy loads at clock-tree leaves.
    clocks = {"clk": 0}
    nodes = []
    used = {pin for gate in gates.values() for pin in gate.inputs}
    order = TopologicalSorter({name: g.inputs for name, g in gates.items()})
    for name in order.static_order():
        if name in clocks or name in launches:
            continue
        if name not in gates:
            raise ValueError(f"{name}: missing driver or extra register stage")
        gate = gates[name]
        clock_path = any(pin in clocks for pin in gate.inputs)
        # Unconnected clock loads can have negative SDF delays. Reject such
        # delays on every path that participates in replay.
        if clock_path and name.startswith("clkload") and name not in used:
            continue
        if any(min(pair) < 0 for pair in gate.delays):
            raise ValueError(f"{name}: negative IOPATH delay")
        if clock_path:
            if gate.lut != 2 or len(gate.inputs) != 1:
                raise ValueError(f"{name}: expected a non-inverting clock path")
            clocks[name] = clocks[gate.inputs[0]] + gate.delays[1][0]
        else:
            nodes.append(gate)
    for inst, delays in flops.items():
        q = f"{inst}/Q"
        clk = f"{inst}/CLK"
        if clk not in clocks:
            raise ValueError(f"{clk}: missing clock path")
        if f"{inst}/D" in clocks:
            raise ValueError(f"{inst}/D: clock drives a data input")
        if q in launches:
            port, wire = launches[q]
            sources[q] = Source(port, clocks[clk], *delays, *wire)
        else:
            receivers[f"{inst}/D"] = clocks[clk]
            capture_delays[f"{inst}/D"] = delays
    if not sources or not receivers:
        raise ValueError("Missing launch or capture bank")
    return Circuit(sources, nodes, receivers, capture_delays)
