"""Screen stronger inverter tapers at the shorter periods and an SS 2450 ps point."""

import argparse
import json
import sys

from . import accelerated, cadence, sizing, study


OPTIONS = (("ss", 2450, "1.15"), ("ff", 550, "1.25"),
           ("tt", 800, "1.35"), ("ff", 550, "1.35"), ("ss", 2450, "1.35"))
APERTURE = study.PHYSICAL / "io/aperture.json"


def design(corner, period, width):
    path = cadence.SOURCE.with_name(f"fanout_{corner}_{period}_{width.replace('.', '_')}.json")
    chain = json.loads(path.read_bytes())["fanout"][width][corner]
    if chain["period_ps"] != period or chain["corner"] != corner:
        raise ValueError("unexpected pulse source")
    case = sizing.experiment("fanout", corner)
    return study.Network(case.graph, case.cells, chain, case.io, by_output=True)


def analyze(corner, period, width, gpu=False):
    print(f"{corner} {period} ps {width} um", file=sys.stderr, flush=True)
    model = design(corner, period, width)
    sample = study.words(study.SHORT)
    signs = list(study.tests(5))
    runs = dict(cadence.batch(model, sample, signs, gpu))
    transitions = dict(cadence.batch(model, sizing.pairs(), signs, gpu))
    extra = {}
    if (corner, period, width) == ("ss", 2450, "1.15"):
        params = json.loads(APERTURE.read_bytes())["envelope"][corner]
        rx = study.Network(model.graph, model.cells, model.spine, dict(model.io, **params), by_output=True)
        for label, circuit, phase in (("shifted", model, 300), ("sense2", rx, 300)):
            extra[label] = dict(phase_ps=phase, io_sha256=study.digest(circuit.io),
                                runs=dict(cadence.batch(circuit, sample, signs, gpu, phase=phase)),
                                independent=accelerated.draws(circuit, sample, 0, gpu, phase=phase))
    return study.clean(dict(corner=corner, period_ps=period, width_um=width,
                            sha256=cadence.hashes(model), runs=runs, transitions=transitions,
                            independent=accelerated.draws(model, sample, 0, gpu), **extra))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpu", action="store_true")
    args = parser.parse_args()
    rows = [analyze(*choice, gpu=args.gpu) for choice in OPTIONS]
    print(json.dumps(sizing.report(rows), indent=2, allow_nan=False))
