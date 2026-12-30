"""Fit one timing model to repeated kernels sharing the same launch bank."""

from collections import Counter, defaultdict
from dataclasses import replace
from statistics import mean


def average(graphs, kernel, prefixes):
    """Pool matching arcs without giving a long wire in one layout its own plan."""
    if not prefixes or len(set(prefixes)) != len(prefixes):
        raise ValueError("expected distinct replica prefixes")

    def local(pin):
        prefix, = [p for p in prefixes if pin.startswith(p)]
        return pin[len(prefix):]

    starts, ends, arcs = defaultdict(list), defaultdict(list), defaultdict(list)
    expected = Counter((p, e, a.sink, *a.source)
                       for (p, e), paths in kernel.inputs.items() for a in paths)
    for graph in graphs:
        for (pin, edge), pair in graph.launch.items():
            starts[local(pin), edge].append(pair)
        for (pin, edge), limits in graph.endpoints.items():
            ends[local(pin), edge].append(limits)
        seen = {p: Counter() for p in prefixes}
        for (pin, edge), paths in graph.inputs.items():
            base = local(pin)
            prefix = pin.removesuffix(base)
            for arc in paths:
                src, polarity = arc.source
                if (not arc.sink.startswith(prefix)
                        or (not src.startswith(prefix) and arc.source not in graph.launch)):
                    raise ValueError(f"unexpected cross-replica path at {arc.sink}")
                key = base, edge, local(arc.sink), local(src), polarity
                seen[prefix][key] += 1
                arcs[key].append((arc.early, arc.late))
        if any(rows != expected for rows in seen.values()):
            raise ValueError("per-replica timing paths differ from the kernel")

    if kernel.launch.keys() != starts.keys() or kernel.endpoints.keys() != ends.keys():
        raise ValueError("launch or capture inventory differs from the kernel")

    def averages(groups):
        return {key: tuple(map(mean, zip(*values))) for key, values in groups.items()}

    delays = averages(arcs)
    limits = {v: (lat, round(setup), round(hold))
              for v, (lat, setup, hold) in averages(ends).items()}
    inputs = {}
    for v, paths in kernel.inputs.items():
        inputs[v] = []
        for arc in paths:
            lo, hi = delays[(*v, arc.sink, *arc.source)]
            inputs[v].append(replace(arc, early=lo, late=hi))
    return replace(kernel, launch=averages(starts), endpoints=limits, inputs=inputs)
