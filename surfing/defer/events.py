"""Nominal pulse replay with per-launch source replacement and rail identity checks."""

from hashlib import sha256
from . import Timing, materialize
from .emit import original


def _propagate(network, word, epoch, timing, previous):
    """Intersect the input and assist windows, then apply the symmetric inertial delay."""
    tx, nodes = network
    pitch, width = timing.pitch_ps, timing.width_ps
    events = {}

    def put(driver, start, end, value):
        if end-start != width or start < previous.get(driver, -1)+1:
            raise ValueError(f"missing pulse width or spacer at pair {driver}")
        events[driver] = start, end, value
        previous[driver] = end

    for tap in tx:
        start = epoch + pitch*tap["level"]
        put(tap["id"], start, start+width, (word >> tap["bit"] & 1) ^ tap["invert"])
    for node in nodes:
        start = epoch + (node["level"]-1)*pitch
        end = start+width
        values = []
        for pin, inv in zip(node["args"], node["invert"]):
            arrival, departure, bit = events[pin]
            start, end = max(start, arrival), min(end, departure)
            values.append(bit ^ inv)
        if end-start <= pitch:
            raise ValueError(f"filtered pulse at pair {node['id']}")
        op = node["op"]
        if op in ("sbuf", "sand"):
            value = int(all(values))
        elif op == "smaj":
            value = int(sum(values) >= 2)
        else:
            value = sum(values) & 1
        put(node["id"], start+pitch, end+pitch, value)
    return events


def replay(g, plan, words, *, arrivals=None, writes=None, expected=None):
    """Check pulse identity at every remaining pair.

    arrivals gives the latest arrival in ps per logical bit relative to each
    launch. writes[k] lists (time_ps, bit_mask) for source replacements within
    launch k. The guard applies even if the same value is written again.
    """
    before, after = original(g), materialize(g, plan)
    timing = Timing(**plan["timing"])
    ni = len(g["launch"])
    if arrivals is None:
        arrivals = [0]*ni
    if len(arrivals) != ni or any(type(a) is not int or a < 0 for a in arrivals):
        raise ValueError("supply an arrival in integer ps for each input")
    for bit, d in enumerate(plan["levels"]):
        if arrivals[bit] > d*timing.pitch_ps:
            raise ValueError(f"input {bit} arrives after its TX opens")
    if writes is None:
        writes = {}
    if any(type(i) is not int or not 0 <= i < len(words) for i in writes):
        raise ValueError("unexpected source replacement index")
    if not words:
        raise ValueError("empty replay")
    baseline, shifted = {}, {}
    digest = sha256()
    checked = 0
    for j, word in enumerate(words):
        if type(word) is not int or not 0 <= word < 1 << ni:
            raise ValueError("launch exceeds input width")
        epoch = j*timing.period_ps
        for t, mask in writes.get(j, []):
            if (type(t) is not int or type(mask) is not int or not 0 < mask < 1 << ni or
                    not 0 <= t <= timing.period_ps):
                raise ValueError("invalid source write")
            for bit, level in enumerate(plan["levels"]):
                if mask >> bit & 1 and t < level*timing.pitch_ps + timing.width_ps + timing.guard_ps:
                    raise ValueError(f"input {bit} overwritten too soon after launch {j}")
        a = _propagate(before, word, epoch, timing, baseline)
        b = _propagate(after, word, epoch, timing, shifted)
        for wire, event in b.items():
            if event != a[wire]:
                raise ValueError(f"changed pulse at pair {wire} on launch {j}")
        checked += len(b)
        value = sum((b[wire][2] ^ inv) << i for i, (wire, inv) in enumerate(
            zip(g["outputs"], g["output_invert"])))
        if expected is not None and value != expected(word):
            raise ValueError(f"unexpected arithmetic on launch {j}")
        digest.update(value.to_bytes((len(g["capture"])+7)//8, "little"))
    return dict(launches=len(words), pulse_checks=checked, outputs_sha256=digest.hexdigest())
