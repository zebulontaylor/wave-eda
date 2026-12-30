# Estimating timing on an extracted route

Use the [routed probe](probe.py) after placement, routing and SPEF extraction.
It retains the launchers, timing trees and their distributed wiring. Explicit
coupling between retained nets stays in the deck. A capacitor crossing the
cut goes to ground. Each omitted gate loads its timing input by 7 fF and
each first product input loads its launcher by 3 fF.

From `wave-eda`, use the sibling [compact RC builds](../../../../wave-physical/surfing/compact_rc/)
and the NumPy, PyTorch and ngspice setup used by the [tile study](../README.md).

```sh
export OPENBLAS_NUM_THREADS=1
python3 -B -m surfing.transfer.routed.forecast tile640_coupled
python3 -B -m surfing.transfer.routed.forecast tile680_coupled --anchor tile640_coupled
python3 -B -m surfing.transfer.routed.study
python3 -B -m surfing.transfer.routed.reset
```

To build missing reduced traces, run `python3 -B -m surfing.transfer.routed.probe`
with the case names from `probe.py`. Build `dot720_coupled` and the target
for a forecast. Add the named reference for `--anchor`. The comparison uses
all cases, and the reset test creates missing cuts with `--simulate`.
Reduced runs live under `build/surfing/transfer/routed`. A deck or cell mismatch
stops scoring. Predictions can be frozen to new files using `--freeze`.

## Calibration boundary

Every run uses the [unrouted TT480 fit](../model.py). The routed correction
also requires **one full coupled TT720 inset dot**. A second ridge fit predicts
its residual using the active rail's SPEF capacitance, the mean load driving
its inputs and the load nearest to the enabling transition. Per-level clock
and TX offsets use the TT720 difference between the full dot and its probe.
The receiver has one median 10/90% delay pair per polarity. At FF and SS
all time axes scale by the median reduced clock delay relative to TT720.

The target needs only its own reduced clock and TX simulation. The optional
`--anchor` additionally shifts each predicted Q endpoint by its observed
error on a **full run at a different period** on the same route, corner,
ladder and six words. The [640 ps reference](tile680_coupled_anchor.json)
for the TX2 tile has valid Q transitions despite failing rail reset. This
correction estimates Q timing only.

The [comparison](results.json) includes the TT720 calibration row, period
controls, generated cells and alternate transmitter layouts. Auto, tight,
split and TX2 edge hashes were fixed before reading their full traces.
These cases reuse the nominal stimulus. They test layout and period
transfer separately from the eight-word holdouts. Raw traces determine
electrical verdicts, even when every predicted Q edge looks usable.

## Output timing

The table reports output rise MAE in ps. The prior column applies the
unrouted edge model to the same probe. The middle column fits the same
TT720 correction with the three capacitance features disabled. Dots have
60 output pulses and tiles have 240.

| Case | Prior | Without wire loads | With wire loads | Maximum with loads |
| --- | ---: | ---: | ---: | ---: |
| Inset TT640 | 28.35 | 6.85 | 4.08 | 12.13 |
| Inset TT620 | 28.63 | 6.92 | 4.27 | 12.96 |
| Auto TT640 | 28.80 | 13.86 | 7.78 | 19.99 |
| Tight TT640 | 30.65 | 9.92 | 11.12 | 27.85 |
| Tight FF460 | 7.58 | 14.19 | 13.13 | 29.49 |
| Tight SS2160 | 208.23 | 127.70 | 140.04 | 241.88 |
| TX2 tile TT640 | 34.84 | 11.38 | 11.33 | 28.14 |
| TX2 tile TT680 | 34.16 | 10.94 | 11.30 | 29.52 |
| Split TX4 TT700 | 42.91 | 24.96 | 8.14 | 54.58 |

On TX2 TT680 the [dot-calibrated prediction](tile680_coupled_forecast.json)
was 1825.76–1984.58 ps. Applying the TT640 residual before observing the
TT680 result moved this to 1890.11–2008.93 ps. Full SPICE measured
1887.75–2007.81 ps by interpolation and 1892.5–2007.5 ps by sampling.
This is one held-out period on the same layout and words. The TT680
probe used 46.48 seconds of ngspice analysis time and the full run
used 357.71 seconds. These log times exclude prior calibration and
occurred under varying machine load.

Across the ten TT auto, tight, TX2 tile and split runs (1,500 pulses),
rise MAE fell from 39.32 ps to 18.28 ps without load terms and 9.61 ps
with load terms. Their largest absolute errors were 147.12, 160.48
and 78.89 ps, respectively. On the Q grid across these same runs,
the three models falsely accepted 253, 70 and 84 of 500 bad read
delays and rejected 48, 29 and 47 of 169 good delays. The load terms
improve mean rise prediction while the simpler correction makes fewer
Q decision mistakes. These counts concern receiver timing alone and
include four runs that failed separate electrical checks.

The capacitance terms help on inset, auto and split TX4. Tight cells can
do better without them. At tight SS2160, the routed estimate puts the
first stable Q 263 ps early. Even the TX2 TT640 rise MAE of 11.33 ps
coexists with a 64.36 ps early Q estimate. The [frozen Q interval](tile640_coupled_forecast.json)
is 1823.72–1944.68 ps against 1888.07–1969.03 ps interpolated. A receiver
delay calibrated only by polarity misses changes in drive and slew.

`reads` checks the 20 ps Q guard every 5 ps from 100 ps before the
outward-rounded measured interval through 100 ps after. The full sampled
interval and all electrical errors remain in `electrical`. On the TX2
tile, 10% excursions on Q8, Q18, Q28 and Q38 during startup precede
any valid receiver transition. The comparison stores extra threshold
crossings under `unmatched_q_edges_ps` and associates each valid change
with its bounding crossings around 50%.

## Reset and timing failures

The [reset diagnostic](reset.py) selects the highest-capacitance gate rail
active on consecutive launches. It simulates the fan-in and first load
cells with grounded wire capacitance. This test was developed on known
TT620 and TT640 results. Its [trough](reset.json) is the lowest sampled
maximum of both rails between the selected pulses. The full column below
gives the worst rail pair anywhere on the circuit. The threshold is 0.18 V.

| Case | Selected pair | Cut, V | Full, V | Full worst pin |
| --- | ---: | ---: | ---: | --- |
| Inset TT640 | 167 | 0.13932 | 0.12981 | t167 |
| Inset TT630 | 167 | 0.18535 | 0.16726 | t167 |
| Inset TT620 | 167 | 0.23832 | 0.21127 | t167 |
| Auto TT640 | 185 | 0.09174 | 0.26939 | n302 |
| TX2 TT640 | 332 | 0.22450 | 0.22177 | n574 |
| TX2 TT680 | 332 | 0.09724 | 0.07627 | n574 |

The cut rejects the passing 630 ps dot and misses the auto reset failure.
The latter has a predicted minimum 50% gap of 94.54 ps. The TX2 cut flags
the right failing burst at a different location. On split TX4 the reduced
probe warns about 95 and 119 weak timing leaves at 690 and 710 ps against
22 and 30 observed. At 700 ps it warns about 64 despite a clean run.
Check the full waveforms before accepting or rejecting a design.

## Predicting a new layout

[Layout transfer](holdout.py) uses a previous full simulation with the
same graph and word sequence. For the guide repair the reference is TX2
TT640. For the matched dot it is the tight dot at TT600. This extra
calibration differs from the dot-only predictions above.

Each predicted driver edge starts with its measured reference delay from
launch. The model adds the change between the routed predictions for
the target and reference. The same rise-time shift moves both receiver
thresholds for that transition. The read proposal rounds the midpoint
of the common interval to a 5 ps grid.

For every gate and adjacent pair, the old active rail's discharge time is
assumed proportional to its wire load plus a nominal 10 fF pin and device
term. Starting at half supply, the projected voltage ratio is the
reference voltage ratio raised to the power
`(new gap / old gap) × (old load / new load)`. The model also simulates
a grounded cut containing the worst projected pair, the worst measured
reference pair and the highest-capacitance repeated target rail. The
larger of the projected and cut maxima must be below 10%. Individual
timing peaks use the previous full value plus the change in reduced
probe peaks. A predicted pass also needs at least 90% timing peaks,
positive widths and gaps, and a guarded read. It does not test every
data peak, sink or D transition.

Use `--freeze` on a new registered case to run the missing probes and
create a plan before measuring the target. It refuses to overwrite an
existing plan. After full SPICE, `--score` reconstructs and checks the
plan before writing the separate measurements. To verify existing
archives, run from `wave-eda` with the matching full and reduced traces.

```sh
python3 -B -m surfing.transfer.routed.holdout guide640_coupled --check
```

If the full run lives outside `wave-physical/build/surfing/compact_rc`,
pass its parent directory with `--full-root`. The comparison includes
copying the original delays unchanged, the dot-only fit, and applying
the modeled delay changes to measured reference edges.

### Layout holdouts

All three forecasts used the six nominal words and were fixed before
reading the target SPICE measurements. The columns compare output rise
mean absolute errors in ps. The maximum is for the transferred estimate.

| Target | Copy reference | Dot fit | Transfer | Maximum | Predicted Q, ps | SPICE Q, ps |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| [Guide 640](guide640_coupled_observed.json) | 6.23 | 10.67 | 2.73 | 10.00 | 1887.61–1967.07 | 1882.02–1970.16 |
| [Matched 600](matched600_coupled_observed.json) | 17.50 | 10.91 | 5.10 | 22.62 | 1843.17–2013.67 | 1842.41–2016.53 |
| [Matched 560](matched560_coupled_observed.json) | 17.25 | 10.65 | 5.64 | 24.67 | 1840.28–1972.47 | 1839.43–1975.24 |

All three proposed reads cleared the full sampled 20 ps guard. Only the
guide passed the separate electrical checks. The estimator rejected all
three, so it falsely rejected the guide and accepted neither failed dot.

The [read grid](read_grid.py) compares the 20 ps guard with the full
sampled Q windows every 5 ps from 1800 to 2100 ps. Across the three
layout holdouts, copying the original Q timing accepted 0 of 129 unsafe
delays and rejected 28 of 54 safe delays. The dot fit accepted 27 unsafe
delays and rejected 19 safe delays. Layout transfer accepted none of
the unsafe delays and rejected two safe delays. Run
`python3 -B -m surfing.transfer.routed.read_grid layouts` from
`wave-eda` without raw data. This comparison isolates Q decisions.
Both matched dots still have independent pulse failures.

The [guide forecast](guide640_coupled_plan.json) caught the reset repair.
Wire capacitance on n574 fell from 31.64 to 11.93 fF. Its projected
residual fell from 0.222 to 0.072 V, and SPICE measured 0.019 V. The
worst driver moved to t379 at 0.055 V. The forecast rejected the guide
because it estimated a minimum timing peak of 1.614 V. SPICE measured
1.631 V, just above the 1.62 V limit.

At [600 ps](matched600_coupled_plan.json) the matched dot's predicted
minimum timing peak was 1.569 V and the actual minimum was 1.608 V.
The model missed a second failure. The cut selected pairs 114, 187 and
190 and predicted a maximum of 0.136 V. The discharge estimate reached
0.177 V. Pair 190 actually reached 0.208 V, and n149 was worst at
0.321 V. At [560 ps](matched560_coupled_plan.json) both reset checks
warned. Neither selected n149, which now reached 0.629 V. Selecting
only the longest wires or the previous worst drivers can miss a newly
critical gate.

The `at_worst_reset` rows reconstruct the estimate at the worst gate found
by full SPICE. At n149 the tight reference dipped to −0.65 mV between
two consecutive low values. The projection clipped negative voltages
to zero, so even a shorter gap would still predict zero. The 600 ps
forecast also overestimated this low interval by 38.75 ps. At 560 ps
it overestimated the gap by 63.46 ps.

### Interpolating between measured periods

The [650 ps estimate](tile650_coupled_plan.json) uses full TX2 runs at
640 and 680 ps. It is a retrospective interpolation control. The full
650 ps run had already completed when the interpolation was recorded.
The 650 ps result was excluded from its calculation. Linear Q interpolation
gave 1887.99–1978.72 ps against a [sampled 1892.5–1977.5 ps](../../../../wave-physical/surfing/compact_rc/evidence/tile650_coupled.json).
The worst pin and launch matched in both reference runs. Interpolating
their log voltages gave 0.16983 V on n574. Linear interpolation gave
0.18539 V, on the other side of the 0.18 V limit. The measured 0.17681 V
leaves 3.19 mV. Treat this point as marginal.

For different words on the same hardware, see [continuous replay](stream.md).

## Choosing additional reset probes

The [ranking study](triage.py) uses the existing forecasts without
changing any fitted coefficient. It was developed after seeing the
matched failures. Its [coverage](triage.json) is a retrospective
location check. Inclusion in a probe list is distinct from predicting
that the gate fails.

Across 17 TT cases outside the TT720 calibration, each gate contributes
one observation per case. A gate fails if any sampled joint low is at
least 0.18 V. There are 15 such failures among 9,196 observations.
The original list contains the heaviest repeating rail and, for the
three layout transfers, the previous worst gate and the gate with the
highest projected voltage.

For each gate with a repeated output, compute its smallest predicted
50% gap before the same rail fires again. A per-operation list adds
the two shortest such gaps for each gate type, taking distinct gates.
The two equal-budget alternatives add gates in global order of shortest
gap or highest wire load on a repeated rail. Each retains the original
list. The union row combines the two global lists.

| Selection | Probe targets | Failing gates included | Worst locations included in five failing cases |
| --- | ---: | ---: | ---: |
| Original | 22 | 4 | 1 |
| Per operation | 191 | 8 | 4 |
| Global shortest gaps | 191 | 10 | 4 |
| Largest loads | 191 | 12 | 4 |
| Union | 356 | 14 | 5 |

On both matched cases, n149 is the second-shortest repeated majority
gap. The global lists also selected it. The load list misses the auto
failure and the gap list misses the original tile's n574. Use both
criteria when selecting additional probes. Even their union misses
gate 160 at matched 560 ps.

The optional `--cut` command runs the per-operation list on the
retained fan-in and its first load cells. The reduced netlist keeps
each SPEF coupling capacitor between two retained terminals and grounds
the far end of any capacitor crossing the cut. It verifies the total
capacitance at every retained wire terminal against the grounded deck.
This approximation drops switching on external nets.

The [expanded coupled cut at 600 ps](matched600_coupled_expanded.json)
retains 167 active cells, 148 load cells and 2,633 coupling capacitors
between retained nodes. It finds n149 before launch 3 with a 0.27210 V
joint low. Full SPICE measures 0.32124 V. Both exceed the 0.18 V limit.
This result shows the value of the extra local probe after selecting
the gate. The original forecast missed that failure.

From `wave-eda`, inspect target sets without opening the full target.
Use the audit to compare targets against full traces, passing the parent
directory of the two matched cases if they are outside the default
`wave-physical/build/surfing/matched_place` directory.

```sh
python3 -B -m surfing.transfer.routed.triage --rank matched600_coupled
python3 -B -m surfing.transfer.routed.triage --cut matched600_coupled --simulate
python3 -B -m surfing.transfer.routed.triage --audit
```
