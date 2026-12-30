"""Propagate rising-edge phase bounds from isolated, finite-pulse SPICE sweeps."""

from bisect import bisect_right
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite, sqrt
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[2] / "wave-physical/surfing/results.json"
STAGES = 36
SPACING = 24  # nominal fast hops between launches
ERRORS = (0, 1, 2, 5, 10, 15)  # independent ± percent, each gate and each fast hop


@dataclass(frozen=True)
class Pulse:
    phase: tuple[float, ...]
    delay: tuple[float, ...]
    slow: float
    recovery: float
    period: float

    @classmethod
    def from_sweep(cls, sweep, name, *, variant=None, period=None):
        curve = sweep["curves"][name] if variant is None else sweep["mismatch"][name][variant]
        x, y = sweep["phase_ps"], curve["delay_ps"]
        slow, reset = curve["unassisted_ps"], curve["recovery_ps"]
        widths = curve["width_ps"]
        data, fast = sweep["data_width_ps"], sweep["fast_width_ps"]
        times = [*y, *widths, slow, reset, data, fast]
        if (len(x) < 3 or len(x) != len(y) or len(x) != len(widths) or
                any(v is None or not isfinite(v) for v in [*x, *times]) or
                min(times) <= 0 or min(y) >= slow or
                any(b <= a for a, b in zip(x, x[1:]))):
            raise ValueError(f"{name}: incomplete or invalid gate sweep")
        # Join each tail to fast-disabled delay over one extra sample interval.
        phase = (2 * x[0] - x[1], *x, 2 * x[-1] - x[-2])
        if period is None:
            period = SPACING * sqrt(min(y) * slow)
        if max(phase[-1] - phase[0], reset, *widths, data, fast) >= period:
            raise ValueError(f"{name}: isolated pulses overlap at this period")
        return cls(phase, (slow, *y, slow), slow, max(reset, data), period)

    @property
    def hop(self):
        return sqrt(min(self.delay) * self.slow)

    def delay_at(self, x):
        # Only the gate response is periodic. Never fold the launch ID into x.
        t = (x - self.phase[0]) % self.period + self.phase[0]
        j = bisect_right(self.phase, t)
        if j == len(self.phase):
            return self.slow
        a, b = self.phase[j-1:j+1]
        return self.delay[j-1] + (t - a) / (b - a) * (self.delay[j] - self.delay[j-1])

    def crossings(self, level):
        """Leading and trailing crossings of one acceleration dip."""
        roots = []
        for i, (p, q) in enumerate(zip(self.delay, self.delay[1:])):
            a, b = self.phase[i:i+2]
            if min(p, q) <= level < max(p, q):
                roots.append(a + (level - p) * (b - a) / (q - p))
        if len(roots) != 2 or roots[0] >= roots[1]:
            raise ValueError("expected one connected acceleration interval")
        return roots

    def hop_range(self, error):
        """Open interval satisfying both speed inequalities for every stage."""
        ratio = (1 + error) / (1 - error)
        return min(self.delay) * ratio, self.slow / ratio

    def lock(self, error):
        lo, hi = self.hop_range(error)
        if not lo < self.hop < hi:
            return None
        ratio = (1 + error) / (1 - error)
        early, previous = self.crossings(self.hop * ratio)
        late, following = self.crossings(self.hop / ratio)
        return {"capture_open_ps": [previous - self.period, following],
                "invariant_ps": [early, late]}

    def propagate(self, launch, data_error, hop_error, variants=(), *, hop=None):
        """Extrema over independently selectable response curves and delay factors."""
        gates = (self, *variants)
        for gate in gates:
            # Endpoint propagation needs x + (1+d)D(x) increasing on every segment.
            arrival = [x + (1 + data_error) * d for x, d in zip(gate.phase, gate.delay)]
            if any(b <= a for a, b in zip(arrival, arrival[1:])):
                raise ValueError("nonmonotone arrival map needs interior extremum checks")
        hop = self.hop if hop is None else hop
        lo, hi = launch
        spans = [hi - lo]
        for _ in range(STAGES):
            lo += min(g.delay_at(lo) for g in gates) * (1 - data_error) - hop * (1 + hop_error)
            hi += max(g.delay_at(hi) for g in gates) * (1 + data_error) - hop * (1 - hop_error)
            spans.append(hi - lo)
        required_gap = max(g.recovery for g in gates) * (1 + data_error)
        return {
            "phase_span_ps": {str(n): spans[n] for n in (0, 1, 4, 6, 12, STAGES)},
            "final_phase_ps": [lo, hi],
            "recovery_margin_bound_ps": self.period - max(spans) - required_gap,
        }

    def bounds(self, error, launch):
        phase = self.propagate(launch, error, error)
        reference_error = STAGES * self.hop * error
        initial = launch[1] - launch[0]
        unassisted_span = initial + 4 * reference_error
        return {
            **phase,
            "hop_open_ps": self.hop_range(error),
            "lock": self.lock(error),
            "flat_phase_span_ps": unassisted_span,
            "absolute_span_bound_ps": phase["phase_span_ps"][str(STAGES)] + 2 * reference_error,
            "flat_absolute_span_ps": initial + 2 * reference_error,
            "common_drift_ps": reference_error,
            "flat_recovery_margin_bound_ps": self.period - unassisted_span - self.recovery * (1 + error),
        }

    def late_launch(self, offset):
        """Trace an event just before or after the unstable trailing crossing."""
        stable, edge = self.crossings(self.hop)
        x = edge + offset
        following = stable + self.period
        hazard = None
        for n in range(1001):
            if hazard is None and following - x <= self.recovery:
                hazard = n
            for pulse, target in enumerate((stable, following)):
                if abs(target - x) < 0.01 * self.hop:
                    return {"launch_ps": edge + offset, "isolated_target_pulse": pulse,
                            "settled_stage": n, "first_recovery_hazard_stage": hazard}
            x += self.delay_at(x) - self.hop
        raise ValueError("event did not approach either pulse")

    def cascade(self, launch, measured):
        """Compare the same two launches at the sixth output of the connected gates."""
        phases = measured["phase_ps"]
        if (len(phases) != 7 or any(len(row) != 2 for row in phases) or
                abs(measured["period_ps"] - self.period) > 0.001 or
                any(abs(x - y) > 0.001 for x, y in zip(launch, phases[0]))):
            raise ValueError("cascade and isolated model use different operating points")
        hop = measured["hop_ps"]
        # With fast disabled the gate delay is independent of phase.
        flat = launch[1] - launch[0]
        model = self.propagate(launch, 0, 0, hop=hop)["phase_span_ps"]["6"] if hop else flat
        lo, hi = self.hop_range(0.02)
        return {"hop_ps": hop, "predicted_span_ps": model,
                "cascade_span_ps": round(abs(phases[-1][1] - phases[-1][0]), 3),
                "cascade_mean_drift_ps": round((sum(phases[-1]) - sum(phases[0])) / 2, 4),
                "in_isolated_2pct_range": lo < hop < hi if hop else None}


def experiment(raw):
    sweep = json.loads(raw)
    curves = {name: Pulse.from_sweep(sweep, name) for name in ("tt", "ff", "ss")}
    tt = curves["tt"]
    results = {}
    for name, curve in curves.items():
        stable, edge = curve.crossings(curve.hop)
        launch = (stable - curve.hop / 2, stable + curve.hop / 2)
        tracked = tt.hop / tt.slow * curve.slow
        variants = [Pulse.from_sweep(sweep, name, variant=v, period=curve.period)
                    for v in ("minus", "plus")]
        results[name] = {
            "hop_ps": curve.hop,
            "period_ps": curve.period,
            "stable_ps": stable,
            "unstable_ps": edge,
            "launch_ps": launch,
            "max_equal_error_pct_exclusive": 100 * (curve.slow - curve.hop) / (curve.slow + curve.hop),
            "tt_ratio_hop_ps": tracked,
            "fixed_tt_2pct": curve.propagate(launch, 0.02, 0.02, hop=tt.hop),
            "tracked_2pct": curve.propagate(launch, 0.02, 0.02, hop=tracked),
            "inside_edge": curve.late_launch(-1),
            "outside_edge": curve.late_launch(1),
            "error_pct": {str(e): curve.bounds(e / 100, launch) for e in ERRORS},
            "mismatch_hop_2pct": curve.propagate(launch, 0, 0.02, variants),
            "stage_6_hop_pct": {
                pct: curve.cascade(launch, trial) for pct, trial in sweep["cascade"][name].items()
            },
        }
    return {"source_sha256": sha256(raw).hexdigest(), "stages": STAGES,
            "period_in_hops": SPACING, "curves": results}


if __name__ == "__main__":
    print(json.dumps(experiment(SOURCE.read_bytes()), indent=2, allow_nan=False))
