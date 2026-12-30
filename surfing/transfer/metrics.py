"""Shared error statistics for aligned driver edges, loads and read decisions."""

import numpy as np

COLUMNS = ["rise", "fall", "width", "low_gap"]


def stats(values):
    valid = np.abs(values[np.isfinite(values)])
    if not len(valid):
        return [0, None, None]
    return [len(valid), round(float(valid.mean()), 3), round(float(valid.max()), 3)]


def errors(delta):
    """Gap spans the previous fall and current rise. Drop both sides of any missing pulse."""
    rise, fall = delta[..., 0], delta[..., 1]
    return [stats(v) for v in (rise, fall, fall - rise, rise[:, 1:] - fall[:, :-1])]


def confusion(warn, bad):
    return {
        "cases": bad.size,
        "bad": int(bad.sum()),
        "false_safe": int((~warn & bad).sum()),
        "false_reject": int((warn & ~bad).sum()),
    }
