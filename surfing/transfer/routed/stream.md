# Continuous routed tile replay

Use a [stored fit](coefficients.json.gz) to screen an operand sequence
on a TX2 tile. Each fit applies to one routed layout, 25 °C, 1.8 V,
D at +70 ps and a single clock period. It uses a full six-launch
calibration on that exact circuit, in addition to the [inset dot
calibration](README.md). New operands need no target SPICE trace.
For local output flops and input latches, use the [registered tile
model](registered.md) and its separate 624 ps calibration.

From `wave-eda` with the sibling checkouts and NumPy and PyTorch installed,
run this example to reproduce the tightest predicted guide setup.

```sh
export OPENBLAS_NUM_THREADS=1
python3 -B -m surfing.transfer.routed.portable --reference guide640 \
  --words 87e7f7a8b5e0e053 f04dc5a42a1f5553 2ca4ac0eb1465f39
```

The last word puts gate 739's estimated Q settling time at 1915.070 ps,
leaving just 4.930 ps before the 1920 ps read. Add `--read 1940` to test
a later read with the same inputs. Supply two or more unsigned 64-bit
hex words in launch order. A missing transition produces
a null Q endpoint. Such a burst cannot demonstrate a guarded read.

## What the model checks

The [estimator](stream.py) takes the first observed clock waveform at
each pin for startup and the median of the next five for later launches.
Each launcher has a delay for its previous and current bit. Arithmetic
gates use the stack, input timing, history and active wire loads from
the routed model plus their median delay error by output polarity.
Unobserved launcher or gate states use that pin's median. Receivers use
per-pin 10% and 90% delays on changing bits, falling back to the median
for that polarity across receivers. The Q window starts when the last
changed bit settles and ends when any bit starts its next change.
`q_guard` requires 20 ps on both sides of the fixed read.

For each driven pair and each nominal gap, the reset estimate assumes
exponential decay from half supply. The time constant is proportional
to the prior active rail's wire load plus 10 fF. The model takes the
largest proportionality factor across the five calibration gaps on that
driver. It flags a projected joint low at or above 0.18 V, a nonpositive
50% gap or width, or a Q guard violation. It does not model each
aggressor waveform, check every receiving pin, or test timing peaks.
A pass is a candidate for SPICE.

## Continuous model runs

The [CPU and CUDA comparison](tensor.py) uses independent NumPy and
float64 PyTorch event propagation with shared feature definitions. Both
keep the entire history while batching gates at the same stage. Every
logical node must agree and the 40 output bits must also agree with the
arithmetic reference. The test compares every driver edge to within
0.0000001 ps, then checks Q, reset and warnings on the CPU. The six runs
below also agree after rounding all edges to femtoseconds.

```sh
python3 -B -m surfing.transfer.routed.tensor tile680
python3 -B -m surfing.transfer.routed.tensor guide640 --pairs
python3 -B -m surfing.transfer.routed.tensor tile650 --device cpu --count 64
```

CUDA is the default. Select `--device cpu` to compare NumPy against CPU
PyTorch. The [10,240 launches](../../native/__init__.py) combine directed
inputs and xorshift64 in one stream, totaling 25,067,520 edges and
409,600 arithmetic bits. The separate [324-launch burst](../../../../wave-array/surfing/transition.py)
covers all 33,440 ordered local operand transitions across 968 gates.
These numbers describe model runs. SPICE covers only the shorter bursts
below.

| Fit and stream | Q, ps | Read, ps | Minimum gap, ps | Highest reset estimate, V | Flagged events |
| --- | --- | ---: | ---: | ---: | --- |
| [TX2 680 long](tile680_stream.json) | 1921.235–2006.695 | 1950 | 141.908 | 0.11008 | 0 |
| [TX2 680 pairs](tile680_pairs.json) | 1909.145–2007.998 | 1950 | 147.589 | 0.10810 | 0 |
| [TX2 650 long](tile650_stream.json) | 1923.117–1976.395 | 1950 | 120.885 | 0.19567 | 985 reset |
| [TX2 650 pairs](tile650_pairs.json) | 1911.390–1977.682 | 1950 | 129.209 | 0.19145 | 22 reset |
| [Guide 640 long](guide640_stream.json) | 1915.070–1967.336 | 1920 | 108.175 | 0.11917 | 106 setup |
| [Guide 640 pairs](guide640_pairs.json) | 1908.086–1968.997 | 1920 | 120.224 | 0.09514 | 3 setup |

The guide's estimated long interval also accommodates 1940 ±20 ps.
The 1920 ps primary check and 1940 ps alternate both fail the
[short SPICE challenge](guide640_extremes_observed.json) on reset.
TX2 at 650 ps also fails [a six-word challenge](tile650_neighbor_observed.json).
A correct read alone cannot qualify either period.

## SPICE holdouts

The [physical stimulus generator](../../../../wave-physical/surfing/compact_rc/holdout.py)
defines the six held-out words, the 29 directed words and the seven
complementary words. The held-out burst is a subset of the directed
burst. Directed inputs include the first five nominal words. The
complement contains new words. Each forecast records the deck, training
sample, stimulus and predicted edge hashes before scoring. The
`without_adjustment` baseline removes the per-gate polarity offsets
while keeping the same clocks, launch and receiver estimates.

On the [six new TX2 680 words](tile680_heldout_observed.json), output rise
mean absolute error fell from 12.50 to 4.54 ps and maximum error from
29.67 to 22.66 ps. The predicted 1898.49–2010.07 ps interval compares
with 1895.61–2014.08 ps by interpolation and 1897.5–2012.5 ps sampled.
All 240 bits passed at 1930, 1950 and 1970 ps. The model overestimated
the worst reset voltage by 65 mV.

The [seven complementary TX2 680 words](tile680_complement_observed.json)
reduced output rise error from 12.33 to 4.54 ps. The predicted
1890.17–2009.99 ps interval compares with 1895.14–2012.20 ps by
interpolation. All 280 bits passed the same three reads. On the [six
new guide words](guide640_heldout_observed.json) rise error fell from
12.58 to 4.72 ps. The estimate was 1898.67–1971.92 ps against
1889.74–1975.28 ps. All 240 bits passed at 1900, 1920 and 1940 ps.

For the [guide complement](guide640_complement_observed.json), rise error
fell from 12.61 to 4.63 ps. The 1892.48–1970.73 ps estimate compares with
1896.94–1973.59 ps measured. The same 1920 ±20 ps guard passed.

Across all four new-word cases the per-gate correction reduced false
accepts from 19 to 2 of 199 unsafe reads, and false rejects from 4 to 2
of 45 safe reads. The two remaining false accepts occurred at 1915 ps
on the complement bursts. Both measured windows begin at 1897.5 ps,
so that read allows only 17.5 ps of sampled setup time. Run
`python3 -B -m surfing.transfer.routed.read_grid operands` to reproduce
the same 1800–2100 ps grid as the layout comparison.

On the [29 directed TX2 680 words](tile680_directed_observed.json), all
1,160 bits passed each of the 1930, 1950 and 1970 ps reads. The
[forecast](tile680_directed_plan.json) gave 1894.408–2007.769 ps,
against 1896.182–2007.811 ps interpolated and 1897.5–2007.5 ps sampled.
Mean absolute output rise error fell from 13.05 to 4.47 ps and width
error from 9.24 to 4.77 ps. Maximum width error increased from 31.00
to 32.90 ps. SPICE measured a maximum driver residual of 0.03766 V on
t863 before launch 1. The [worst sink](../../../../wave-physical/surfing/compact_rc/evidence/tile680_directed.json)
reached 0.04007 V. Across all 34,272 intervals the ordered-transition
model reduced mean absolute reset error from 4.50 to 3.30 mV. Both
reset models correctly flagged zero intervals. As the directed words
begin with calibration inputs, these results stay separate from the
four new-word comparisons.

On the [29 directed guide words](guide640_directed_observed.json) all
1,160 bits also passed each fixed read. Rise error fell from 13.244 to
4.634 ps. The predicted 1893.927–1969.504 ps interval compares with
1889.143–1970.162 ps interpolated and 1892.5–1967.5 ps sampled. None of
the 34,272 driver intervals failed. The separate nine-word challenge
still disqualifies this period.

## Selecting short SPICE challenges

The [extreme burst generator](witness.py) extracts the two previous words
and the selected launch for each setup, hold and reset extreme in that
order. The [650 ps test](stress.py) preserves the first two startup
launches followed by the previous three words and the selected reset
launch. All indices start at zero. The saved plans include the exact
words, short indices and edge predictions.

| Plan | Setup context | Hold context | Reset context |
| --- | --- | --- | --- |
| [TX2 680](tile680_extremes_plan.json) | 2224–2226 at 739 | 3551–3553 at 1212 | 5864–5866 at 332 |
| [Guide 640](guide640_extremes_plan.json) | 1940–1942 at 739 | 3551–3553 at 1212 | 74–76 at 660 |
| [TX2 650](tile650_extremes_plan.json) | — | — | 8170–8173 at 574 |

The two nine-word replays reproduce all six chosen driver pulse edges,
both Q endpoints and the worst reset estimates from their long streams
at the archived precision. The six-word 650 ps replay reproduces the
0.19567 V reset prediction. These checks establish the selected model
contexts. Adjacent words outside a short burst can still affect analog
state in the longer circuit.

The [grounded 650 ps cuts](tile650_extremes_cut.json) each retain 31
active cells and 57 loads. Pair 574 reached 0.14122 V before nominal
launch 5, but only 0.03678 V before launch 5 of the stress burst. Both
are below 0.18 V. The full nominal simulation measured 0.17681 V on that
pair, so the cut alone cannot rule out a coupling-dependent failure.

The [six-word TX2 650 simulation](tile650_extremes_observed.json)
confirmed a false warning at pair 574. It measured 0.03593 V there,
close to the local result. The actual worst reset was 0.17761 V at
pair 332 before launch 4. All 240 bits passed the three reads. The
predicted 1896.376–1982.838 ps interval compares with 1894.927–1984.369 ps
by interpolation and 1897.5–1982.5 ps by sampling.

The [nine-word TX2 680 simulation](tile680_extremes_observed.json) passed
all 360 bits at 1930, 1950 and 1970 ps. SPICE measured a 1904.996–2004.731 ps
common Q window with the predicted limiting gates and launches. The
sampled interval was 1907.5–2002.5 ps. Mean output rise error was
4.26 ps and maximum error was 29.38 ps. The selected reset pair 332
reached just 0.02659 V. The worst pair was 574 on the same launch at
0.177 V, only 3 mV below the limit.

A [separate cross-period test](tile650_neighbor_plan.json) retains
the final four of those nine words after two standard startup words.
This sequence targets the actual 680 ps worst reset at n574. The
ordinary 650 ps fit projected 0.16665 V there and warned at t332.
A second estimate uses the **measured** 0.177 V at 680 ps and scales
its exponential discharge by the predicted gap ratio 226.584/251.763.
It projects 0.20826 V at n574 and flags a failure. The plan fixes both
predictions before the 650 ps run.

The [650 ps coupled result](tile650_neighbor_observed.json) confirmed
that n574 fails before launch 5. Its joint low reached 0.34281 V and
both receiving pins failed. All 240 bits were correct at 1930, 1950
and 1970 ps. SPICE measured 1852.426–1980.566 ps by interpolation,
1852.5–1977.5 ps by sampling, against 1848.979–1979.216 ps predicted.
The model overestimated the read margin at the start of the interval
by less than 4 ps but underestimated the reset voltage by 135 mV
even after transferring the measured 680 ps result.

The [sampled trajectories](pulses.py) show why a 50% crossing gap
alone cannot decide reset. The minimum of the larger rail voltage
must be below 180 mV. Each point is a sample from the coupled tile.

![Joint low intervals for the two 650 ps bursts and the 680 ps extreme](reset.svg)

On the [guide's nine-word challenge](guide640_extremes_observed.json),
the [forecast](guide640_extremes_plan.json) correctly flagged the early
read for Q18 at gate 739, launch 2. The predicted window was
1915.070–1967.336 ps. SPICE measured 1909.824–1965.899 ps by interpolation
and 1912.5–1962.5 ps by sampling. The 1900 ps early read failed. A
[supplemental 1930 ±20 ps check](guide640_midpoint.json) also failed
at its 1910 ps early read. The original 1940 ±20 ps alternate recovered
all 360 bits. However, n331 and both receiving pins failed reset.
The driver reached only 0.21692 and 0.22170 V before launches 7 and 8.
Neither reset estimate flagged those two events.

## Reset by ordered output transition

A [second model](rail_state.py) partitions each driver's nominal
measurements into the four changes 0→0, 0→1, 1→0 and 1→1. For each
observed change it retains the longest decay time inferred from the
measured joint low and the **predicted** 50% gap. Comparing predicted
gaps on both bursts reduces systematic timing bias. Unseen changes use
the original pooled estimate. This uses the same six nominal launches
on each route, with no new timing measurements.

Five short bursts were known during development. Across
35,496 adjacent driver intervals in the two held-out bursts, the
TX2 680 complement and the first two extreme bursts, the [measured
comparison](rail_state_observed.json) reduces mean absolute reset error
from 4.93 to 3.72 mV and maximum error from 159.74 to 95.31 mV. The
worst pair and launch match in four cases, up from one. These five
bursts have **zero failed intervals**, so they cannot measure the
miss rate. The model removes the false rejection at 650 ps but still
underestimates the 680 ps extreme by 95 mV.

The [second forecast set](rail_state_plan.json) also covers the
cross-period 650 ps sequence, guide extremes, guide complement and
both directed runs. These five forecasts preceded the corresponding
measurements. For the cross-period burst it predicts a failure at
n574 before launch 5 at 0.18638 V using only the 650 ps calibration.
This fixed the pooled estimate's missed n574 fault and false warning
at t332 among 6,120 intervals. On the guide extreme the estimate at
n331 before launch 8 increased from 0.06178 to 0.07094 V. Its rank
among 9,792 intervals improved from 33 to 11. The two missed faults
remain in the [comparison](rail_state_observed.json).

On the [10,240-word TX2 650 replay](tile650_state.json), 1,018 gaps now
trigger the warning. The largest estimate is 0.19099 V before n574
launch 18. The [TX2 680 replay](tile680_state.json) peaks at 0.08428 V on
that same gate and launch, and the [guide replay](guide640_state.json)
peaks at 0.11917 V. The 680 and guide replays still have zero projected
reset failures. The calibration omits 2,230,667 of the 12,532,536
driver transitions encountered in each long stream, so these rely on
the pooled estimate.

Run the following with the archived state table to compare the two reset
estimates. Omit `--words` for the 10,240-launch stream. This comparison
uses the NumPy model. It leaves the original continuous verdicts intact.

```sh
python3 -B -m surfing.transfer.routed.rail_state --replay tile650 \
  --words 0 ffffffffffffffff 30c1c8bdd4c3bde6 2adfa82d728dd056 ba85d05c0dfa1e76 9a0e5c11e73cb7ca
```

## Why the guide missed reset

The [input histories](guide640_context.json) show just one n331 → n331
transition in the guide calibration. The three inputs changed from
`000` to `100`. The 209.615 ps measured gap gave 0.03209 V. In the
stress burst, the inputs remained `000` on launches 6, 7 and 8.
All three inputs at gate 331 arrived 138–145 ps before assist on
launches 7 and 8. Before launch 8, the previous output fell 7.063 ps
later and the new output rose 20.716 ps earlier than predicted.
The resulting 140.661 ps gap was 27.779 ps shorter than estimated.
The guide also increased the n331 wire load from 10.27 to 20.50 fF.
A table indexed by output transition alone treats `000 → 100` and
`000 → 000` alike.

The [majority probe selector](majority.py) ranks consecutive pulses
on the same rail of each majority gate. For a load estimate, add
10 fF internal and 3 fF per fanout to the active rail's wire load.
Divide this by the predicted time between the previous 50% fall and
the next 50% rise. This emphasizes early arrivals at gates with slow
discharge. It chooses where to check the analog waveform and does
not establish that a selected interval fails.

The [rankings](majority_plan.json) were developed after seeing the
above miss. Across these eight bursts, there were 6,077 eligible
intervals and two failures. Select the two highest ranked intervals
in each burst. The [measured checks](majority_observed.json) compare
identical budgets. A tie keeps graph order, then launch order.

| Score for a repeated majority pulse | Rank of n331 at launch 8 | Bursts with worst eligible interval in first two |
| --- | ---: | ---: |
| Shortest 50% gap | 286 | 1 of 8 |
| Highest wire load | 5 | 0 of 8 |
| Load divided by input reserve | 56 | 2 of 8 |
| Load divided by output gap | 1 | 4 of 8 |
| Same, weighted by number of matching inputs | 1 | 4 of 8 |

Input reserve counts from the later of the previous assist fall and
last matching input fall to the second matching input rise. Both
output-gap scores found n331 launches 8 and 7, in that order.
Additional weighting by the number of matching inputs gave no
improvement on this set. At the complement bursts and the TX2 680
extreme, even the unweighted load-to-gap score ranked the worst
eligible interval 49th or lower. A majority-only check also excludes
other gate types, including the TX2 failure at n574.

On the subsequent 29-word TX2 680 run, the load-to-gap score ranked
the worst repeated majority interval first among 2,707. SPICE
measured 0.02972 V at pair 832 before launch 9. This repeats a
transition from the six-word holdout and gives no new evidence about
failure detection.

The [660 ps forecast](guide660_extremes_plan.json) keeps the guide
layout and all nine operands. It uses the measured 640 ps stress
case as a reference. The [two local cones](paired.py) each keep
31 active cells, 60 load cells and 297 coupling capacitors. At n331
before launch 8, the local minima fell from 0.39639 to 0.23611 V.
Adding that change to the 640 ps full result predicts 0.06142 V.
Multiplying by the voltage ratio instead predicts 0.13206 V. The
conservative screen rejects because the uncorrected cut still exceeds
0.18 V. Holding the setup end fixed and extending the hold end by
20 ps predicts 1909.824–1985.899 ps for Q.

The [coupled 660 ps run](guide660_extremes_observed.json) passes.
All 360 bits were correct at each of the three 1940, 1950 and 1960 ps
centers with ±20 ps guards. The interpolated window was
1910.166–1986.684 ps and the sampled window was 1912.5–1982.5 ps.
The [n331 driver](guide660_extremes_pulses.json) reached 0.12967
and 0.13219 V before launches 7 and 8. The worst sink was
`pin_xg379_bf` at 0.13226 V. The voltage ratio estimate missed by
0.13 mV on the worst interval, while the conservative screen rejected
a passing burst. Both scaled estimates require the full nine-word
640 ps measurement and two coupled cuts. One matched pair of runs
cannot establish that the ratio will work at other settings.

## Rebuilding the comparisons

From `wave-eda`, `portable --check` recreates and compares the coefficient
archive using the full six-word coupled traces for all three fits, the
TT720 dot and its reduced probe. `--export` replaces the archive. The
tensor command can re-estimate directly from those traces with
`--from-traces`. For SPICE scoring, the matching full decks, includes,
logs and raw samples must still exist.

```sh
python3 -B -m surfing.transfer.routed.portable --check
python3 -B -m surfing.transfer.routed.rail_state --calibrate
python3 -B -m surfing.transfer.routed.rail_state --score tile680_heldout
python3 -B -m surfing.transfer.routed.stream tile680 heldout complement --portable --check
python3 -B -m surfing.transfer.routed.witness --reference tile680 --freeze
python3 -B -m surfing.transfer.routed.stress cut
python3 -B -m surfing.transfer.routed.stress full
python3 -B -m surfing.transfer.routed.neighbor
python3 -B -m surfing.transfer.routed.witness --reference guide640 --midpoint
python3 -B -m surfing.transfer.routed.pulses --chart
python3 -B -m surfing.transfer.routed.majority --explain
python3 -B -m surfing.transfer.routed.majority --score guide640_extremes
python3 -B -m surfing.transfer.routed.paired --score
```

The `--portable` flag uses the archived training coefficients while
checking the target deck, route and raw measurement. Without it,
`stream` also rebuilds the fit from calibration traces.

For a new registered burst, run `stream --freeze` with its reference and
mode before reading the coupled measurement, then run `--score`. Existing
plans cannot be overwritten. For selected contexts, use `witness` with
`--simulate` and an unused `--work` directory. Use `stress` with
`--simulate` for both 650 ps scopes under a shared `--root`. Use
`neighbor --simulate` with the same root for the cross-period test. With no
path argument these tools use `build/surfing/transfer/routed`. Omit
`--simulate` to remeasure existing traces. The paired test accepts
`--simulate-local` for the two calibration cuts and `--simulate-full`
for the coupled 660 ps circuit. Supply `--root` to point at a different
parent directory for both scopes. For a new candidate sequence, run
`majority --reference guide640 --words 0 20 40 80` to print pairs of
gate and launch indices.
