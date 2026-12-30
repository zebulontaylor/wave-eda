# Can a traveling pulse contain timing spread?

A pulse that temporarily speeds up a gate can pull late events forward.
Earlier events see less assistance. The [phase model](surfing.py) shows
why this needs a timing path that tracks local gate delay. The six-stage
transistor simulation shows why matching an isolated gate is insufficient.
At SS, increasing the timing pulse's delay per stage by 15%
reduced the spread of two output phases from 19.60 to 2.98 ps at
the same launch rate.

The inputs are [ngspice sweeps of one pulse-assisted AND](../../wave-physical/surfing/README.md)
with SKY130 transistor models at 1.8 V and 25 °C. TT, FF and SS here
change **process only**. The [routed arithmetic](../../wave-lab/reports/arithmetic/README.md)
uses ordinary static cells with different voltages and temperatures at
FF and SS. No wave layout in those reports includes this circuit.

## Compare timing chains

A timing hop is the delay between the same pulse reaching adjacent
stages. Each data delay and timing hop can vary independently by ±2%.
These stress bounds carry no probability or yield estimate. In this
model each stage repeats the isolated gate response. The table gives
full spans of arrival time relative to the pulse, in ps.

| Process | Launch | Stage 36, flat control | Fixed TT hop | Tracked hop | Locally optimized hop |
| --- | ---: | ---: | ---: | ---: | ---: |
| TT | 53.84 | 208.89 | 8.57 | 8.57 | 8.57 |
| FF | 42.77 | 165.95 | 141.05 | 6.59 | 6.67 |
| SS | 71.15 | 276.08 | 411.78 | 10.35 | 10.37 |

* **Locally optimized** chooses a nominal timing hop `F` that maximizes
  tolerance to equal fractional errors in both paths. It gives 53.84 ps
  TT, 42.77 ps FF and 71.15 ps SS. The flat control sets data delay to
  the same `F` for every phase and applies the same error bounds. Matching
  nominal speed removes a constant latency difference from this comparison.
* **Fixed TT** uses 53.84 ps everywhere. Even without variation this exceeds
  the FF unassisted delay and falls below the SS minimum delay.
* **Tracked** multiplies the local unassisted delay by the TT ratio
  `F / unassisted`. This tests an ideal replica. A physical implementation
  would need matched loading and routing, pulse regeneration and a way to
  trim the ratio.

The period is 24 locally optimized hops for each process. The launch
range spans one hop centered at the local stable phase. Each comparison
keeps that period and launch range fixed while changing only the response
or timing chain. At the local optimum 36 hops take 1.5 periods. This
choice puts overlapping waves in the chain without setting a frequency
target for the dot product.

In a separate test each gate takes one of three responses. Its two
evaluation NMOS devices share a threshold shift of −25, 0 or +25 mV.
Each stage can choose a different shift. With ±2% timing error and no
additional data multiplier, the phase span after 36 stages is 6.33 ps
TT, 4.75 ps FF and 7.49 ps SS. This covers only the three sampled shifts.

## Check against connected gates

The [six-stage ngspice chain](../../wave-physical/surfing/README.md)
uses the same early and late launch phases, an initial conditioning pulse
and ideal `fast` sources. With no added delay errors, compare the difference
between the two output phases in ps.

| Process | `fast` off, connected | `fast` on, repeated isolated response | `fast` on, connected |
| --- | ---: | ---: | ---: |
| TT | 53.862 | 1.389 | 6.040 |
| FF | 42.811 | 1.068 | 2.229 |
| SS | 71.150 | 1.228 | 19.598 |

The model assumes a 150 ps data pulse, 250 ps `fast` pulse, 30 ps edges
and 6 fF load at every stage. Each of the first five connected gates
drives the next input pair and a 1 fF capacitor.
Pulse shape, loading and history change. The 36-stage bounds therefore
describe the assumed transfer function only.

At SS, increasing the hop from 71.15 to 81.83 ps while holding the period
fixed reduces the connected spread to 2.982 ps. The isolated model
predicts the opposite trend, an increase from 1.228 to 7.828 ps. In the
connected chain the midpoint shifts by −2.98 ps across six stages,
down from +33.75 ps. At 85.38 ps the spread drops to 1.769 ps, but the
midpoint shifts by −10.61 ps and the hop exceeds the isolated model's
upper bound of 82.48 ps for ±2% errors. Calibrating only for the narrowest
pair of outputs can sacrifice timing margin. Recheck the delay inequalities
below with the actual loading.

## When the wave loses alignment

Let `x` be the data rise time minus the rise time of its intended `fast`
pulse, both at 50% supply. A negative phase means the data leads.
`D(x)` interpolates the single-gate samples linearly. It joins each end
to the unassisted delay over one extra sample spacing, stays flat in the
gap and repeats every period. Only `D` wraps. The phase retains its launch
index. With fractional data and hop errors `d` and `f`,

```text
x_next = x + (1 + d) D(x) − (1 + f) F
```

The script checks that `x + (1 + d) D(x)` increases on every segment.
It therefore suffices to propagate the two endpoints of the phase
interval with opposite extremes of data and timing error.
For `|d|, |f| ≤ e`, [Winters and Greenstreet, §3, Eq. 4](https://www.cs.ubc.ca/~mrg/mypapers/micro03.pdf#page=5)
requires a hop between the assisted and unassisted delays. With
`A = min D` and `S` the unassisted delay, the allowable range is

```text
A (1 + e) / (1 − e) < F < S (1 − e) / (1 + e)
```

The bounds meet at `F = sqrt(A S)`. The limiting error is about 9.2–9.4%
for these curves. At ±5% the TT interval is 49.47–58.59 ps and the final
phase span is 22.80 ps. At ±10% the interval is empty at every process
corner. A finite chain can still separate waves while they drift apart.
The [results](results/surfing.json) give both the open interval of input
phases attracted to the intended pulse and the closed interval that
contains all subsequent phases once entered.

The falling edge matters. At nominal TT, moving the input from 1 ps before
to 1 ps after the unstable crossing near 218.66 ps changes the isolated
event's destination from pulse 0 to pulse 1. Extending the chain past 36
stages exposes a recovery hazard at stage 57 when the following wave is
present. The isolated trajectory beyond that point cannot predict a real
collision. The spacing diagnostic subtracts the largest modeled phase
span and a recovery allowance from the period. That allowance is the
greater of input width and last measured departure from the reset band,
scaled by `1 + e`. The span can combine extremes from different static
timing chains, so it can overstate the risk for two waves sharing one
chain. This check does not characterize a minimum repeat period.

## What a receiver still has to tolerate

A coherent 2% slowdown of both paths leaves a nominally aligned event
at its stable phase but moves its absolute arrival by 38.76 ps at TT.
Allowing for drift in either direction adds twice that amount to the
8.57 ps phase span. The resulting upper bound on absolute spread is
86.09 ps. The flat control's absolute spread is 131.37 ps. The
pulse-relative improvement overstates the gain at a fixed clock.

For scale, the [routed `csa4` SS point](../../wave-lab/reports/arithmetic/README.md#timed-gate-evidence)
has just 44 ps setup and 26 ps hold margin. Replacing its gates changes
the timing paths. Recheck both constraints using the actual pulse
generator, receiver and extracted delays.

Keep [path balancing and clock calibration](README.md) for the routed
tile. For a first surfing implementation, try a uniform dual-rail XOR
chain with the [paper's local timing path and interface circuits](https://www.cs.ubc.ca/~mrg/mypapers/micro03.pdf#page=11).
The arithmetic tile would need pulse encoders, enough same-wave input
overlap at each compressor, and storage at unmatched joins. The final
stage must retain the value through capture. Test reset, noise margin,
missing pulses, wall-clock latency and energy including the timing path
before replacing a register.

## Reproduce the bounds

From `wave-eda` with Python 3.10+ and the saved
[gate sweeps](../../wave-physical/surfing/results.json), run

```sh
python3 -B variation/surfing.py > /tmp/surfing.json
cmp /tmp/surfing.json variation/results/surfing.json
python3 -B -m unittest discover -s variation -p test_surfing.py
```

The JSON records the sweep hash, delay intervals and stage-by-stage
samples. The tests check both sides of the pulse boundary, compare
propagated bounds with every four-stage error-sign combination and
recompute the saved results.
