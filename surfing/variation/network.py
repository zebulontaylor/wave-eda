"""Share pulse-path errors along the tile's four spines and two-inverter trees."""

from dataclasses import dataclass
from functools import cache
import importlib.util
from itertools import accumulate

from surfing.model import ARRAY
from surfing.operating import schedule

from .fields import Site, factors


@dataclass(frozen=True)
class TimingPath:
    spine: int
    level: int
    branch: int
    leaf: int

    @property
    def keys(self):
        s, j = self.spine, self.level
        return (f"hop_{s}_{j}", f"branch_{s}_{j}_{self.branch}", f"leaf_{s}_{j}_{self.leaf}")


@cache
def mapper():
    path = ARRAY.with_name("levels.py")
    spec = importlib.util.spec_from_file_location("surfing_levels", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.levels


def topology(graph, by_output=False):
    """Match tile/run.py's equal level partitions and tree/tree.py's pin order."""
    levels = mapper()(graph, by_output)
    copies = {}
    for node, bit in zip(graph["inputs"], graph.get("input_bits", graph["inputs"]), strict=True):
        copies.setdefault(bit, []).append(node)
    # One launch pin controls all output pairs of a multi-output TX.
    levels[0] = [copies[i][0] for i in range(len(copies))]
    depth = graph["depth"]
    count = 4 if graph["name"] == "tile" else 1
    sites, paths = {}, {}
    for s in range(count):
        for j in range(depth + 4):
            x = min(1., (j + .5) / (depth + 2))
            sites[f"hop_{s}_{j}"] = Site(x, (s + .5) / count, True)
            if j > depth:
                continue
            level = levels[j]
            group = level[s*len(level)//count:(s+1)*len(level)//count]
            slots = 2 if j == 0 else 1
            if not 0 < slots * len(group) <= 64:
                raise ValueError(f"invalid tree load on spine {s}, level {j}")
            for k, node in enumerate(group):
                leaf = k*slots//8
                site = Site(x, (s + (k+.5)/len(group))/count)
                paths[node] = path = TimingPath(s, j, leaf//4, leaf)
                _, b, f = path.keys
                sites[b] = Site(x, (s + (leaf//4+.5)/2)/count, True)
                sites[f] = Site(x, (s + (leaf+.5)/8)/count, True)
                sites[f"data_{node}"] = site
    for first, *aliases in copies.values():
        for node in aliases:
            paths[node] = paths[first]
    if set(paths) != set(range(len(graph["inputs"]) + len(graph["nodes"]))):
        raise ValueError("nodes must have dense IDs")
    for j, node in enumerate(graph["outputs"]):
        sites[f"rx_{j}"] = Site(1, sites[f"data_{node}"].y)
    return paths, sites


def offsets(paths, gains, taps, branches):
    """Shift each shared tap once. The input root stays on the external clock."""
    spine_shift = {}
    for s in {path.spine for path in paths.values()}:
        extra = [(t-prev) * (gains[f"hop_{s}_{j}"]-1)
                 for j, (t, prev) in enumerate(zip(taps, [0]+taps[:-1], strict=True))]
        spine_shift[s] = list(accumulate(extra))
    skew, width = [], []
    for i in range(len(paths)):
        path = paths[i]
        s, j = path.spine, path.level
        _, b, l = path.keys
        branch, leaf = branches["tx" if j == 0 else "fast"]
        skew.append(spine_shift[s][j] + branch*(gains[b]-1) + leaf*(gains[l]-1))
        # The short launch tap uses three inverter delays. Other taps use five.
        hops = [gains[f"hop_{s}_{k}"] for k in range(j+1, j + (3 if j == 0 else 4))]
        width.append((sum(hops[:-1]) + .5 * hops[-1]) / (len(hops) - .5))
    return skew, width


def capture_interval(margins, offset, guard=0):
    """Allow shifts of the sample only if every independent check passes."""
    for k, v in margins.items():
        if k in ("setup", "hold") or v is None:
            continue
        if v < 0 or (v == 0 and k in ("phase", "output_gap")):
            return None
    lo, hi = offset - margins["setup"] + guard, offset + margins["hold"] - guard
    return [lo, hi] if lo <= hi else None


class Network:
    def __init__(self, graph, cells, spine, io, *, by_output=False):
        self.graph, self.cells, self.spine, self.io = graph, cells, spine, io
        self.paths, self.sites = topology(graph, by_output)
        first = {}
        self.owner = list(range(len(self.paths)))
        for i, bit in enumerate(graph.get("input_bits", graph["inputs"])):
            self.owner[i] = first.setdefault(bit, i)
        self.period = spine["period_ps"]

    def prepare(self, stream, mode="common", percent=0, die=0, *, assist=True, period=None,
                phase=0, tx_width=1., leaf_skew=0., capture_cycles=2, numpy=False, **kwargs):
        """Return solver arguments and timing-distribution measurements."""

        timing, inputs, rx = schedule(self.graph, self.spine, self.io, stream,
                                      period_ps=period, phase_ps=phase, capture_cycles=capture_cycles)
        gains = factors(self.sites, mode, percent, die)
        taps = [v-timing["root_ps"][0] for v in timing["backbone_ps"][0]]
        # Divide insertion equally between each branch and its leaf inverter.
        branches = {name: [timing["tree_ps"][key]/2]*2
                    for name, key in (("tx", "tx_ps"), ("fast", "gate_ps"))}
        skew, widths = offsets(self.paths, gains, taps, branches)
        for i, path in self.paths.items():
            skew[i] += leaf_skew * (1 if path.leaf % 2 else -1)
        scale = [gains[f"data_{i}"] for i in self.owner]
        tx = [self.io["tx_width_ps"]*widths[i]*tx_width for i in self.graph["inputs"]]
        shifts = [skew[i] + timing["tx_delay_ps"]*(scale[i]-1) for i in self.graph["inputs"]]
        if numpy:
            # Avoid creating millions of Python floats for long TX4 batches.
            import numpy as np
            rises = np.asarray([b["rise_ps"] for b in inputs])[:, None] + np.asarray(shifts)
        else:
            rises = ([b["rise_ps"] + dt for dt in shifts] for b in inputs)
        for batch, times in zip(inputs, rises, strict=True):
            batch.update(width_ps=tx, rise_ps=times)
        for key in ("min_width_ps", "min_gap_ps", "max_settle_ps", "min_contamination_ps"):
            rx[key] = [rx[key]*gains[f"rx_{i}"] for i in range(len(self.graph["outputs"]))]
        args = dict(graph=self.graph, cells=self.cells, timing=timing, inputs=inputs, assist=assist,
                    scale=scale, skew=skew, receiver=rx, **kwargs)
        fast = [p["width_ps"][path.level-1]*widths[i] for p in timing["pulses"]
                for i, path in self.paths.items() if path.level]
        gap = min(min((row["rise_ps"][j] - prev["rise_ps"][j] -
                       prev["width_ps"][j]*widths[i])
                      for i, path in self.paths.items() if path.level
                      for j in (path.level-1,))
                  for prev, row in zip(timing["pulses"], timing["pulses"][1:]))
        gap = min(gap, timing["period_ps"] - max(fast))
        if min(fast) <= 0 or gap <= 0:
            raise ValueError("assist pulse train has no reset interval")
        info = dict(fast_gap_ps=gap, fast_width_ps=[min(fast), max(fast)],
                    tx_width_ps=[min(tx), max(tx)], skew_ps=[min(skew), max(skew)])
        return args, info

    def run(self, stream, mode="common", percent=0, die=0, *, phase=0, **kwargs):
        from surfing.native import replay

        args, info = self.prepare(stream, mode, percent, die, phase=phase, **kwargs)
        result = replay(**args)
        result.update(info, capture_phase_ps=capture_interval(result["margins_ps"], phase))
        return result
