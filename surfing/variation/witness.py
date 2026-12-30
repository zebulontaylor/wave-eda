"""Extract terminal-gate pulse neighborhoods from the held-out stream."""

import json

from surfing.model import pulse_train, replay
from . import accelerated, fields, study


def extract(tag, index, gate, mode, stress):
    network, _ = accelerated.network(tag, ss2450=tag == "ss")
    args, _ = network.prepare(fields.holdout(), mode, stress)
    clock = args["timing"]
    tx = clock["root_ps"][0]
    period = network.period
    train = pulse_train(clock, len(args["inputs"]), network.graph["depth"])
    pulses = clock["pulses"]
    start, end = max(index-1, 0), index+2
    # All pulses are propagated independently. Keep a neighboring launch
    # on each side to preserve the target's recovery and spacing checks.
    rows = [dict(rise_ps=train[j], width_ps=pulses[min(len(pulses)-1, j)]["width_ps"])
            for j in range(start, end)]
    args.update(inputs=args["inputs"][start:end], timing=dict(clock, pulses=rows),
                receiver=dict(args["receiver"], capture_ps=args["receiver"]["capture_ps"]+start*period))
    result = replay(**args, trace=True)
    cell = next(n for n in network.graph["nodes"] if n["id"] == gate)
    rail = cell["level"]-1
    frames = []
    for j, (row, signals) in enumerate(zip(rows, result["trace"], strict=True)):
        origin = tx + (j+start)*period
        def event(n):
            pulse = signals[n]
            return dict(node=n, bit=pulse["bit"], rise_ps=pulse["rise_ps"]-origin, width_ps=pulse["width_ps"])
        fast = row["rise_ps"][rail] + args["skew"][gate] - origin
        width = row["width_ps"][rail]
        # Both fields here assign the same multiplier to every shaper stage.
        multiplier = 1 + (stress if mode == "common" else -stress)/100
        frames.append(dict(launch=start+j, word=hex(args["inputs"][j]["word"]), root_ps=origin,
                           inputs=[event(n) for n in cell["args"]], output=event(gate),
                           fast_rise_ps=fast, measured_width_ps=width, estimated_width_ps=width*multiplier))
    return study.clean(dict(corner=tag, period_ps=period, mode=mode, percent=stress,
                            target=index, gate=cell, frames=frames))


def cases():
    return [extract("ss", 0, 1740, "differential", 5), extract("ss", 410, 1752, "common", 5),
            extract("ff", 10, 1740, "differential", -5)]


if __name__ == "__main__":
    print(json.dumps(cases(), indent=2, allow_nan=False))
