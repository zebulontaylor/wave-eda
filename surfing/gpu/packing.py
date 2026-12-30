"""Reuse validated graph and pulse data across static variation samples."""

import ctypes as c

from ..native import binding as native


def _gains(np, raw, default, count, positive=False):
    if raw is None:
        return default
    if isinstance(raw, (int, float)):
        return native.positive(raw) if positive else native.finite(raw)
    values = np.asarray(raw, dtype=np.float64)
    if (values.shape != (count,) or not np.isfinite(values).all() or
            (positive and values.min() <= 0)):
        raise ValueError("Invalid variation vector")
    return values


def _source(np, inputs, ports):
    # Use a ctypes owner so Job retains the allocation when these views expire.
    src = (native.D * (2*len(inputs)*ports))()
    pulses = np.frombuffer(src).reshape(len(inputs), 2, ports)
    for k, key in enumerate(("rise_ps", "width_ps")):
        rows = [p[key] for p in inputs]
        if all(row is rows[0] for row in rows):
            pulses[:, k] = native.vector(rows[0], ports, native.positive if k else native.finite)
            continue
        try:
            values = np.asarray(rows, dtype=np.float64)
        except (ValueError, TypeError):
            # A mixture of per-port vectors and scalar launches is legal.
            return None
        if values.shape == (len(inputs),):
            pulses[:, k] = values[:, None]
        elif values.shape == (len(inputs), ports):
            pulses[:, k] = values
        else:
            return None
    if not np.isfinite(pulses).all() or pulses[:, 1].min() <= 0:
        raise ValueError("Invalid source pulse")
    return src


def prepare(case):
    """Validate large transmitter arrays in one pass before native graph packing."""
    ports = len(case["graph"]["inputs"])
    if len(case["inputs"])*ports < 8192:
        return native.prepare(**case)
    try:
        import numpy as np
    except ImportError:
        return native.prepare(**case)
    src = _source(np, case["inputs"], ports)
    return native.prepare(**case, _src=src)


def prepare_like(first, base, case):
    """Reuse table and word storage when the first case validates those inputs."""
    if (first["cells"] is not case["cells"] or first["timing"] != case["timing"] or
            case.get("frozen") is not None or
            case.keys() - {"graph", "cells", "timing", "inputs", "assist", "scale", "skew",
                           "receiver", "frozen"}):
        return prepare(case)
    for a, b in zip(first["inputs"], case["inputs"], strict=True):
        if (type(b["word"]) is not int or a["word"] != b["word"] or
                "expected" in a or "expected" in b):
            return prepare(case)
    try:
        import numpy as np
    except ImportError:
        return native.prepare(**case)
    src = (base.src if first["inputs"] is case["inputs"]
           else _source(np, case["inputs"], base.inputs))
    if src is None:
        return native.prepare(**case)
    # Preserve integer topology, curve indices and the native structure padding.
    gates = (native.Gate * base.nodes)()
    c.memmove(gates, base.gates, c.sizeof(gates))
    count = base.inputs + base.nodes
    for key, default in (("scale", 1.), ("skew", 0.)):
        target = np.ndarray((base.nodes,), "d", gates, getattr(native.Gate, key).offset,
                            (c.sizeof(native.Gate),))
        values = _gains(np, case.get(key), default, count, positive=key == "scale")
        target[:] = values if np.isscalar(values) else values[base.inputs:]
    run = native.Run(base.n, base.inputs, base.nodes, base.depth, base.outputs,
                     bool(case.get("assist", True)), base.period, gates, base.curves, base.points,
                     base.pins, base.words, base.expected, src, base.taps)
    run.input_bits = base.input_bits
    return run, native.receiver_params(case.get("receiver"), base.outputs)
