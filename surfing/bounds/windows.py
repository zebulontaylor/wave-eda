"""Check the earlier reset deadline used in the 17-gate transistor experiment."""

import json
from pathlib import Path

from .archive import CORNERS, FAST, TARGET
from .cases import hashes, inputs, load
from .intervals import changes, demand
from .reduced import CUT
from .solver import bound


GUARDS = ("window_trigger", "window_fall", "window_reset")


def scenarios(case, targets):
    width = TARGET[case.chain["corner"]]
    fixed = dict(extend_ppm=dict.fromkeys(targets, width))
    yield "original", 0, 0, {}
    yield "original", 5000, 5000, {}
    yield "fixed", 0, 0, fixed
    yield "fixed", 50000, 5000, fixed
    for spec in ("width", "neighbors", "rise"):
        yield spec, 20000, 20000, dict(changes=changes(case, targets, spec))
    for d, t in ((0, 0), (50000, 5000)):
        yield "rise", d, t, dict(changes=changes(case, targets, "rise"))


def report(run):
    gates = run["gates"]
    return dict(event_inconclusive=[k for k in run["inconclusive"] if k not in GUARDS],
                margins_ps={k: run["margins_ps"][k] for k in GUARDS},
                limiting={k: run["limiting"][k] for k in GUARDS},
                inconclusive_nodes={k: sum(g[k] <= 0 for g in gates.values()) for k in GUARDS},
                cut_margins_ps={k: min(gates[i][k] for i in CUT) for k in GUARDS})


def generate():
    archive = json.loads(Path(__file__).with_name("results.json").read_bytes())
    for c in CORNERS:
        targets = demand(archive, c)
        for profile in ("fanout/1.15", FAST[c]):
            case = load("tile", c, profile)
            checks = []
            for name, d, t, opts in scenarios(case, targets):
                run = bound(**inputs(case), data_ppm=d, timing_ppm=t, trace=True,
                            quarter_window=True, **opts)
                checks.append(dict(stress=name, data_ppm=d, timing_ppm=t, **report(run)))
            yield dict(corner=c, profile=profile, sha256=hashes(case),
                       period_ps=case.chain["period_ps"], checks=checks)


if __name__ == "__main__":
    print(json.dumps(list(generate()), indent=2, allow_nan=False))
