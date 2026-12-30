"""Project the SS 512-launch pulses back onto unscaled receiver requirements."""

import json

from . import study


def measure(model, stream, draw):
    """Extract the most restrictive pulse for each receiver parameter."""
    result = model.run(stream, "independent", study.SIGMA_PCT, draw, trace=True)
    rx = result["receiver"]
    factors = [k / model.io["min_width_ps"] for k in rx["min_width_ps"]]
    width = gap = settle = contamination = (float("inf"),)
    period = model.period
    for i, row in enumerate(result["outputs"]):
        sample = rx["capture_ps"] + i * period
        for b, k in enumerate(factors):
            t, w = row["rise_ps"][b], row["width_ps"][b]
            width = min(width, (w / k, w, b, i))
            settle = min(settle, ((sample - t) / k, sample - t, b, i))
            if i:
                dt = t - prev["rise_ps"][b] - prev["width_ps"][b]
                gap = min(gap, (dt / k, dt, b, i))
                # Minimum (rise minus previous sample) is the worst hold case.
                dt = t - (sample - period)
                contamination = min(contamination, (dt / k, dt, b, i))
        prev = row

    def limiting(event):
        scaled, raw, bit, launch = event
        return dict(limit_ps=scaled, observed_ps=raw, rx_factor=factors[bit], bit=bit, launch=launch)

    return dict(min_width=limiting(width), min_gap=limiting(gap), settle_budget=limiting(settle),
                hold_before_contamination=limiting(contamination),
                errors={k: n for k, n in result["errors"].items() if n})


def analyze():
    graph = study.arithmetic().build("tile")
    io = json.loads(study.BOUNDARY.read_bytes())["envelope"]["ss"]
    cells = json.loads((study.PHYSICAL / "cells/ss.json").read_bytes())
    chain = study.profiles()["faster"]["ss"]
    model = study.Network(graph, cells, chain, io, by_output=True)
    sample = study.words(study.SHORT)
    draws = [measure(model, sample, i) for i in range(study.DIES)]
    return study.clean(dict(seed=study.SEED, sigma_pct=study.SIGMA_PCT, short=study.stimulus(study.SHORT),
                            period_ps=model.period, variant="grouped_faster", draws=draws))


if __name__ == "__main__":
    print(json.dumps(analyze(), indent=2, allow_nan=False))
