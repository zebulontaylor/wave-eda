# Screening the registered 624 ps tile

Use the [registered fit](registered624.json.gz) to rank input sequences
for coupled SPICE. This fit is specific to the [extracted tile with
64 latches and 40 output flops](../../../../wave-physical/surfing/readout/REGISTERED.md),
TT at 1.8 V and 25 °C, a 624 ps period with 303 ps high, 80 ps
external ramps and input changes at −135 ps. Launch zero is the first
rising edge at the block port.

From `wave-eda` with NumPy, PyTorch and the sibling checkouts, supply
useful operands as unsigned 64-bit hexadecimal numbers. The [replay](registered.py)
adds three drain clocks with the last operand held.

```sh
export OPENBLAS_NUM_THREADS=1
python3 -B -m surfing.transfer.routed.registered replay \
  --words 2ca4ac0eb1465f39 d9f35c7a4dda3dc7 68cdfd06b88e187c
```

This example reproduces two estimates for n815 before launch 2.
The pooled estimate reaches 0.20807 V and the ordered-transition
estimate reaches 0.17154 V. They fall on opposite sides of the 0.18 V
reset threshold. Send this case to SPICE. The model does not test
every sink, the input latch and TX guards or the registered port values.

## Calibration and margins

The [nominal simulation](../../../../wave-physical/surfing/readout/registered-tile.json)
uses six useful launches and three drain clocks. Its measured timing
leaves, launcher delays, gate polarity corrections, pin loads and reset
coefficients replace those of the unregistered tile. The [shared
fit](README.md) supplies only the delay equations and their coefficients.
Source and pin report hashes bind this calibration to one selection of
wires, clock waveform and operands.

For each changed bit, measure when the sampled local D pin leaves its
old 10/90% band and reaches the new band, relative to the final rail's
half-supply rise. Keep the per-pin median for each polarity. Both
directions were exercised on every capture pin in calibration.
The [pin records](../../../../wave-physical/surfing/readout/registered-tile-pins.json)
supply local capture delays. For launch `j` and period `T`, calculate
the following margins from the estimated D-pin times relative to that
launch.

- Setup uses `3T + earliest local delay − D settlement − 172 ps`.
- Hold uses `D departure − 2T − latest local delay − 38 ps`.

The hold calculation checks the capture of the previous result. The
setup calculation checks capture of the new result. The 172 and 38 ps
requirements use the [TT timing tables](../../../../wave-physical/surfing/readout/liberty.py)
at the nominal ceilings of 65 ps data slew and 20 ps clock slew.
Model forecasts reuse those ceilings. SPICE scores recompute them
from the new pin records. Only the SPICE run checks both high and low
clock widths and timing at every physical endpoint.

## Selecting the short challenges

The [10,240-launch replay](registered624_stream.json) compares NumPy
and CUDA on all 25,067,520 half-supply edges. The two paths agree after
rounding to femtoseconds. All 409,600 output bits agree with the
arithmetic reference. The minimum modeled capture margin is 1.681 ps,
smaller than the 5 ps SPICE output step. Across 12,532,536 driver
intervals, the pooled model warns on 174 resets. The [ordered-transition
model](stream.md#reset-by-ordered-output-transition) warns on none.
It falls back to pooled estimates for 2,230,667 transitions missing
from calibration. These counts cannot establish a passing period.

The [first burst](registered624_stress_plan.json) reuses the nine
words that failed on the guide layout. It already contains the
10,240-word replay's limiting hold context. The [second burst](registered624_extremes_plan.json)
keeps two predecessors for each of the other three targets. Each
has nine useful inputs and three drain clocks. The 10,240-word stream
itself has no drain.

| Selected context | Continuous index | Short launch | Predicted value in both replays |
| --- | ---: | --- | --- |
| Bit 30 hold at pair 1212 | 3553 | First burst, 5 | +1.681 ps |
| Bit 18 setup at pair 739 | 4727 | Second burst, 2 | +38.284 ps |
| Worst driver reset at n815 | 1944 | Second burst, 5 | 0.20807 V pooled, 0.17154 V ordered |
| Highest load divided by gap at a repeated majority, pair 621 | 23 | Second burst, 8 | 124.168 ps gap |

## Coupled results

**Both registered bursts fail reset.** Every one of the 360 bits in
each burst read correctly at 2636, 2656 and 2676 ps. The sampled
capture margins were positive. Neither result qualifies 624 ps.

| Measurement | [First burst](registered624_stress_observed.json) | [Second burst](registered624_extremes_observed.json) |
| --- | ---: | ---: |
| Setup margin, estimated / measured (ps) | 60.318 / 70.227 | 38.284 / 60.303 |
| Hold margin, estimated / measured (ps) | 1.681 / 3.221 | 12.477 / 13.870 |
| Common registered window (ps) | 2613.5–2886.5 | 2618.5–2886.5 |
| Mean output rise error before / after local adjustments (ps) | 9.349 / 4.205 | 9.519 / 4.662 |
| Maximum output rise error before / after (ps) | 27.971 / 31.959 | 26.938 / 30.948 |
| Failed driver / sink pairs | 4 / 8 | 4 / 10 |
| Worst n379 driver / sink (V) | 0.41381 / 0.41438 | 0.37745 / 0.37766 |

Both driver reports include all 480 pulses reaching output pairs,
including the three drain clocks. The model found the exact setup and
hold bits and launches on both bursts. It underestimated the worst
reset by more than 350 mV. The second burst measured 0.17774 V at n815
before launch 5, just below the limit. Both estimates missed the
actual n379 failure. The [driver ranking](sentinel.py) by effective
load over the time between previous release and new evaluation was
chosen after the [first miss](registered624_stress_majority_observed.json).
It [selected n379 before launches 10 and 11](registered624_extremes_majority.json)
before opening the second trace. Both [selected gaps failed](registered624_extremes_majority_observed.json),
including the worst at launch 11. The loaded output-gap score selected
pair 621 before launches 8 and 9, also both failures. Each run had
18 failed majority driver intervals. Use both rankings to select
local probes. Their top two locations do not cover every failure.

The physical [first pin report](../../../../wave-physical/surfing/readout/registered-tile-stress-pins.json)
and [second report with pins](registered624_extremes_pins.json.gz)
preserve the local timing evidence. The second archive contains the
physical summary and exact pin JSON for the physical register validator.

## Reproduce

From `wave-eda`, the first command uses only archived coefficients,
plus the sibling evidence. Use `--device cpu` on a host without CUDA.
The remaining commands require the registered route build in
`wave-physical`. Set `nominal` to the directory holding the six-word
TT624 deck, raw trace, measured pins and result. Set `work` to a new
parent directory for the two coupled transients.

```sh
python3 -B -m surfing.transfer.routed.registered long
python3 -B -m surfing.transfer.routed.registered calibrate --work "$nominal"
nice -n 12 python3 -B -m surfing.transfer.routed.registered stress --simulate --work "$work/stress"
nice -n 12 python3 -B -m surfing.transfer.routed.registered extremes --simulate --work "$work/extremes"
```

The commands compare forecasts before starting the full simulations.
For existing coupled transients, replace `--simulate` with `--score`.
The scoring code compares the unadjusted and calibrated gate delays
under identical clocks, loads, launch and receiver data. For each D
transition, the hold and setup errors use its actual local clock edges
and sampled stability intervals.
