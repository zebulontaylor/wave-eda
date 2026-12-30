"""Find the smallest set of probes that separates incompatible period choices."""

from collections import defaultdict
from functools import cache


def groups(names, readings):
    by_signature = defaultdict(list)
    for name in names:
        by_signature[readings[name]].append(name)
    return {key: tuple(value) for key, value in by_signature.items()}


def common(grids, names):
    """Intersect the actual codes, preserving holes from other timing screens."""
    return set.intersection(*(set(grids[name]) for name in names))


def witness(grids, names):
    """Shrink a conflict to an inclusion-minimal set of scenarios."""
    subset = list(names)
    if common(grids, subset):
        return []
    for name in names:
        other = [n for n in subset if n != name]
        if other and not common(grids, other):
            subset = other
    return subset


def minimum_probes(grids, probes):
    """Choose labels from {label: (margin, {scenario: hashable reading})}.

    Every candidate probe must work in every scenario. Minimize the number
    of probes, then maximize the worst probe margin. Return None on failure.
    """
    if not grids or any(not grid for grid in grids.values()):
        return None
    for margin, readings in probes.values():
        if margin < 0 or readings.keys() != grids.keys():
            raise ValueError("each probe needs guarded readings in all scenarios")

    def score(labels):
        return len(labels), -min(probes[label][0] for label in labels), labels

    @cache
    def search(conflicts):
        if not conflicts:
            return ()
        # Any solution must split this witness. Refining a class that already
        # shares a period never makes it infeasible, so drop those classes.
        required = witness(grids, conflicts[0])
        choices = {}
        for label, (margin, readings) in probes.items():
            if len({readings[n] for n in required}) == 1:
                continue
            remaining = tuple(sorted(part for c in conflicts
                                     for part in groups(c, readings).values()
                                     if not common(grids, part)))
            other = choices.get(remaining)
            if other is None or score((label,)) < score((other,)):
                choices[remaining] = label
        solutions = []
        for remaining, label in choices.items():
            tail = search(remaining)
            if tail is not None:
                solutions.append(tuple(sorted((*tail, label))))
        return min(solutions, key=score, default=None)

    names = tuple(sorted(grids))
    labels = search((names,)) if not common(grids, names) else ()
    return list(labels) if labels is not None else None


def minimum_periods(grids):
    """Smallest period set even with an ideal observer, or None for an empty grid."""
    @cache
    def search(names):
        if not names:
            return ()
        # At least one selected code must serve this scenario. Codes covering
        # identical outstanding scenarios are interchangeable for this bound.
        target = min(names, key=lambda n: len(grids[n]))
        choices = {}
        for period in sorted(grids[target]):
            rest = tuple(n for n in names if period not in grids[n])
            choices.setdefault(rest, period)
        solutions = []
        for rest, period in choices.items():
            tail = search(rest)
            if tail is not None:
                solutions.append(tuple(sorted((*tail, period))))
        return min(solutions, key=lambda x: (len(x), x), default=None)

    periods = search(tuple(sorted(grids)))
    return list(periods) if periods is not None else None
