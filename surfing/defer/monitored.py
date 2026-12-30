"""Monitor an emitted event network at every pulse and the following spacer."""

from dataclasses import replace
from .emit import original, rtl


def monitor(depth, network, timing, dense_ps):
    timing.deadlines(1)
    dense = replace(timing, period_ps=dense_ps, stable_ps=dense_ps)
    dense.deadlines(1)
    if dense_ps > timing.period_ps:
        raise ValueError("dense launches must be at least as frequent as nominal")
    lines = [f"    localparam integer DEPTH = {depth};",
             f"    localparam integer WIDTH_PS = {timing.width_ps};",
             f"    localparam integer PITCH_PS = {timing.pitch_ps};",
             f"    localparam integer PERIOD_PS = {timing.period_ps};",
             f"    localparam integer DENSE_PS = {dense_ps};",
             "    int checked [0:DEPTH];",
             "    time last_open;",
             "    bit seen;",
             "    always @(posedge fire) begin",
             '        if (fire !== 1 || (seen && $time-last_open < DENSE_PS))',
             '            $fatal(1, "%m bad launch or launch interval");',
             "        last_open = $time;",
             "        seen = 1;",
             "    end",
             "    always @(negedge fire) begin",
             "        if (seen && (fire !== 0 || $time-last_open != WIDTH_PS))",
             '            $fatal(1, "%m incorrect launch width");',
             "    end"]
    levels = [[] for _ in range(depth+1)]
    for bank in network:
        for node in bank:
            levels[node["level"]].append(node["id"])
    for level, indices in enumerate(levels):
        if not indices:
            raise ValueError("empty level in monitored graph")
        lo, hi = min(indices), max(indices)
        if hi-lo+1 != len(indices):
            raise ValueError("expected contiguous driver IDs per level")
        lines += [
            f"    always @(posedge fast[{level}]) begin",
            "        #(WIDTH_PS/2);",
            f"        if ((t[{hi}:{lo}] ^ f[{hi}:{lo}]) !== '1)",
            f'            $fatal(1, "%m invalid rails at level {level}");',
            "        #(DENSE_PS/2);",
            f"        if ((t[{hi}:{lo}] | f[{hi}:{lo}]) !== '0)",
            f'            $fatal(1, "%m missing spacer at level {level}");',
            f"        checked[{level}]++;",
            "    end"]
    return "\n".join(lines)


def pulses(graph, module, timing, dense_ps):
    """Generate a self-checking model with a common launch and capture time."""
    if graph.get("capture_lead"):
        raise ValueError("mixed-age receiver requires per-bit capture timing")
    network = original(graph)
    checks = monitor(graph["depth"], network, timing, dense_ps)
    return rtl(graph, network, module, timing, monitor=checks)
