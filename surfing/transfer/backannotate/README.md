# Back-annotate a registered execution graph

Use a [registered ngspice burst](../../../../wave-physical/surfing/compile_io/README.md)
to build two timing models. The [event profile](../../../../wave-rv32/surfing/exec/TIMING.md)
supplies the integer delays for the uncut HDL. A second model propagates
arrival, release and data history over the same dual-rail graph on CPU or CUDA.
Both models use a fixed period and external data phase.

## Reproduce a run

Run from `wave-eda` with the sibling checkouts, NumPy and PyTorch. Set
`training` and `holdout` to separate registered simulation directories.
Each must contain `run.sp`, `meta.json`, `results.json`, `pins.json` and
`trace.raw`. Use one graph, cell profile, layout, corner, period, data phase
and capture index for both bursts. Save the forecast before scoring.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
rv=../wave-rv32/surfing
graph=$rv/exec/graph.json
out=build/surfing/transfer/backannotate
mkdir -p "$out"
python3 -B -m surfing.transfer.backannotate "$graph" fit "$out/fit.json" \
    "$training" --pooled --out "$out/profile.json"
python3 -B -m surfing.transfer.backannotate "$graph" reference "$out/fit.json" \
    "$training" --out "$out/reference.json"
python3 -B -m surfing.transfer.backannotate "$graph" forecast "$out/fit.json" \
    "$rv/physical/cpu.hex" --out "$out/forecast.json"
python3 -B -m surfing.transfer.backannotate "$graph" score "$out/fit.json" \
    "$holdout" --forecast "$out/forecast.json" --out "$out/observed.json"
```

The vector format is one packed input and one expected result in hex per
line. The forecast appends the same held final words as the registered
bench. The scorer verifies the forecast by recomputing it from the saved
calibration and the measured burst's input words. It rejects changed decks,
sample hashes, graph mismatches and incomplete pulse sequences. A failed
training guard stays in the calibration. Use the physical verdict for
admission, including cases where a missing or wrong pulse prevents alignment.
The `reference` report measures the training burst itself. Only `score`
tests transfer. To predict a different input phase at fixed period, add
`--phase -255` to `forecast` and supply the new burst to `score`. This
exchanges lead and trail one-for-one and holds pulse timing constant.
The scorer marks a repeated input burst at another phase as `phase_only`.

For a CAE execution stream, set `log` to the retrieved
`launch_3_independent.log`. To check the same events on the GPU, add
`--crosscheck-cuda`. The command below uses the saved calibration without
requiring raw samples.

```sh
python3 -B -m surfing.transfer.backannotate "$graph" stream "$out/fit.json" \
    "$log" --out "$out/stream.json"
```

The log parser checks consecutive cycle numbers and signed operation
selection on 32-bit modular arithmetic. The packed word is `{sub,b,a}`.
Every invalid launch injects a zero operand wave. A repeated word still
fires all transmitters and all pulse gates. An unchanged receiver value
creates no D-pin transition. Pulse and output counts include every clock.
Overlap counts require consecutive issued words. Launch indices are
zero-based, so launch 18 denotes cycle 19.

The CUDA check rejects different timing decisions and any edge discrepancy
above 0.0000001 ps. If nearest-femtosecond hashes differ, both values must
lie within 0.0000001 fs of a common rounding boundary. The report keeps
both hashes and the first 16 exceptions as
`[pair, launch, edge, cpu_fs, cuda_fs]`, where edge zero is rise.
If there are more, it also records the total and the digest of all ties.

## Replay a limiting sequence

The FF530 [full stream](pre530_stream.json) points to the hold margin of
bit 2 at cycle 78. Generate a [four-operation burst](hold530.hex) from
the same log. The command checks the log and fit hashes and writes the
vectors, timing prediction and source cycle mapping.

```sh
base=surfing/transfer/backannotate
python3 -B -m surfing.transfer.backannotate.witness "$graph" \
    "$base/pre530_fit.json" "$base/pre530_stream.json" "$log" \
    "$base/pre530_reference.json" "$out/hold530"
```

The [context](hold530_context.json) records three predecessor operations
plus cycle 78 and four copies of the last input for drain. The short and
continuous replays give the same −5.790 ps estimate. The state model
retains only adjacent-cycle history. A physical burst starting at cycle
75 can have different latch, charge and coupling conditions from the full
program. Varying the estimate by the largest absolute contamination error
on training plus one sample step gives −31.593 to +20.013 ps. This range
shows sensitivity to fitting error and carries no statistical guarantee.

The [connected replay](hold530_observed.json) passed. D2 did limit hold
at the predicted transition, but contamination began at 1244.072 ps,
10.541 ps later than the estimate. The measured 90% to 10% interval
ended at 1279.450 ps. Using the bracketing samples, hold was +3.180 ps.
The warning was a false rejection. Check the actual D and clock edges
before excluding settings near a predicted limit.

## Timing and limits

- Levels start at TX. Each observed edge and width summary is
  `[min, median, max]` in ps from the external rising edge. The HDL uses
  rounded median rail crossings at half supply. Some paths start evaluating
  before the assist reaches half supply. At each level, clip the effective
  assist endpoints to give positive inertial delays and exclude earlier and
  later waves. The measured data medians must remain representable. Keep
  the raw assist spread in the calibration. The receiver uses the median
  10/90% settling time on changing D pins.
- The [compiled pulse library](../compiled/README.md) supplies the state,
  stack, fanout and phase terms. For a new layout, estimate one clock
  correction per stage for startup and one for later pulses. Use measured
  predecessors during calibration to fit a shared rise and fall residual
  for each stage. Pool TX delays by previous and current bit, including
  startup, and pool receiver offsets by polarity. Replay depends only on
  the graph, library, calibration and new words. With `--pooled`, refine
  residuals in propagation order against predicted predecessor pulses.
  Group by stage, operation and fanout. For groups smaller than four
  gates, share the correction across fanouts at the same stage. Skip the
  correction if even that group has fewer than four gates.
- The launch screen uses the weakest training lead and trail for each
  exercised transition polarity. It checks local TX data against both 10%
  timing boundaries. The capture screen uses the measured clock delay
  range and cell limits at the training slews. For latency `k`, word
  `j` must settle by edge `j+k` and leave the prior word valid through
  `j+k-1`. These are estimates of local pin margins. The simulated
  registered-port read and latch checks remain separate.
- Joint reset measures the smallest simultaneous maximum of the two rails
  between pulses. From each measured gap `g` and minimum `v`, infer a decay
  time `-g / log(2v/VDD)` after clipping the ratio to 0.00001–0.99999.
  Predict with the slowest observed decay per cell type and flag residuals
  at or above 10% of supply. This proxy omits crosstalk, degraded peaks
  and sink distortion. A positive half-supply gap alone cannot verify reset.
- Edge errors use `[count, mean absolute error, maximum absolute error]`
  in ps for rise, fall, width and low gap, in that order. D errors cover
  contamination and settling. The simultaneous test samples at the latest
  TX rise of word `j`. It requires all current transmitters, an active
  gate from `j-1` and an active final rail from `j-2` at that instant.

## RV32 execution evidence

The [physical summary](../../../../wave-rv32/surfing/physical/summary.json)
identifies the connected training bursts and the original CPU stream. The
TT760 and FF530 calibrations below use estimated core wires and HD boundary
cells. A clock period is a stimulus setting. HDL arithmetic success alone
cannot establish a processor clock limit.

| Calibration | Electrical training result | TX pulse | Final pulse | Receiver update | Training setup / hold |
|---|---|---:|---:|---:|---:|
| [TT760, −152](pre760_profile.json) | TX lead −1.292 | 509–782 | 1874–2203 | 2116 | +132.815 / +185.184 |
| [TT760, −255](phase760_profile.json) | Pass | 509–782 | 1874–2203 | 2116 | +132.815 / +185.184 |
| [FF530, −106](pre530_profile.json) | Pass | 327–496 | 1190–1403 | 1341 | +225.320 / +6.180 |

Times are in ps. TX and final pulses are HDL medians, while setup and hold
come from the actual registered ngspice checks. The TT and FF profiles
project 12 of 15 assist starts earlier by up to 116.147 and 71.839 ps,
respectively. The model enforces one-hot level timing with an effective
assist intersection. Its integer delay cannot reproduce the continuous
clock-dependent acceleration of each transistor stack.

The [TT phase projection](shift760_forecast.json) at −255 ps predicted
TX lead and trail margins of +101.708 and +105.078 ps. The
[rerun](shift760_observed.json) measured +64.401 and +133.155 ps.
The lead prediction overstated the gain by 37.307 ps. The external
phase moved 103 ps, but the median TX input crossing moved only 62 ps.
After moving the phase, refit the interface before assessing later words.

In the two consecutive three-word windows of the [TT training burst](pre760_reference.json),
all 65 new TX pulses were high with at least 404 middle gates and all 32
oldest output rails. [FF training](pre530_reference.json) gave at least
459 middle gates and all 32 oldest outputs. The simultaneous counts use
actual half-supply crossings. The same test on the
[TT continuous replay](pre760_stream.json) and [FF replay](pre530_stream.json)
is model evidence only. Each replay covers 10,240 issued operations, 23
zero bubbles and 11,884,554 driver pulses. Both predict three active waves
for all 10,238 valid triples.

The [corrected TT replay](phase760_stream.json) predicts +107.204 ps
setup and +160.307 ps hold. The three waves overlap in all 10,238
triples with at least 399 active middle gates. The
[calibration burst](phase760_reference.json) directly shows two such
windows with at least 404 active middle gates. Pooled correction lowered
rise error on that burst from 18.872 to 11.275 ps on average.

### Independent CPU bursts

Each trace contains operations from cycles 19–24 and four held drain
clocks. The input words differ from the training words. Both traces
pass all four simultaneous three-wave checks and all 10,422 joint
driver resets. These runs exercise no failing reset examples.

| Setting | Forecast setup / hold | Measured setup / hold | Smallest lead over prior output | Minimum active middle gates |
|---|---:|---:|---:|---:|
| [TT760, −255](phase760_observed.json) | [+107.204 / +174.411](phase760_forecast.json) | +132.816 / +185.198 | 520.547 | 405 |
| [FF530, −106](pre530_observed.json) | [+216.782 / +1.101](pre530_forecast.json) | +225.320 / +6.186 | 285.437 | 457 |

The errors below use all 11,580 driver pulses, including drain.
The nominal estimate uses the bare compiled library with no HD
boundary calibration. The event model uses one median per level.
Stage-only propagation fits a shared shift for each level. The pooled
model also distinguishes the operation and load class.

| Model | Mean absolute TT rise / fall | Mean absolute FF rise / fall |
|---|---:|---:|
| Nominal | 190.783 / 204.314 | 122.618 / 132.061 |
| Event model | 33.300 / 12.207 | 19.058 / 8.327 |
| Stage only | 18.114 / 4.372 | 10.633 / 2.965 |
| Pooled | 11.469 / 3.070 | 6.893 / 1.898 |

The pooled maximum rise error is 98.433 ps at TT and 63.958 ps at FF.
For 95 changing D pins the maximum contamination error is 39.469 ps
at TT and 25.914 ps at FF. A positive estimated hold of 1.101 ps needs
a physical check. The `observed_pin_min_ps` field gives the available
time at the predicted limiting pin before subtracting the cell budget.
The [cross-phase prediction](shift760_cpu_observed.json) uses the same
TT CPU observations with the original −152 ps fit.

FF530's single HDL receiver update at +1341 ps applies to the whole bank.
The clocked HD flops instead see individual D-pin transitions and delayed
local clocks. On cycle 78 the next D2 transition must preserve the previous
value through 2 × 530 + 141.321 + 38 = 1239.321 ps. The model predicts
contamination at 1233.531 ps. A correct HDL trace cannot settle this guard.
Both numerical backends agree on the warning. The [FF report](pre530_stream.json)
keeps the two femtosecond hashes because pair 278, launch 34 arrives at
534734.5 fs on CPU and 534734.5000000001 fs on CUDA. The largest raw timing
difference over all edges was 1.37 × 10⁻¹² ps or less.

### Single-wave control

The [8 ns profile](slow8000_profile.json) uses one capture cycle with
a 380 ps high pulse and the same −255 ps data phase. Its two-operation
[training burst](slow8000_reference.json) holds the final word for one
drain clock. In the [K1 stream](slow8000_stream.json), all 10,239
adjacent issued pairs allow the earlier rail pulses to finish before
the newer transmitters rise. The estimate uses two operations with only
rising D transitions, so falling transitions use the library prior.
The K1 model times changing pins. The physical check also includes
startup from zero, which limits measured setup to 253.29 ps.

The [6.2 ns profile](late6200_profile.json) uses the same late phase.
Measured setup and hold on the [training burst](late6200_reference.json)
were +255.290 and +1741.192 ps. The [early case](early6200_reference.json)
puts the inputs 500 ps after the preceding edge to check hold.
Its measured latch output precedes the current edge by 5192 ps. The
[event profile](early6200_profile.json) places that input at +1 ps
because the HDL issue event occurs on the current edge. This projection
cannot test when controller data becomes ready.

Use `--drain 1` on the two-word single-wave tests. To reproduce the
[4.6 ns forecast](slow4600_forecast.json), supply the first two lines
of `cpu.hex` with `--period 4600 --drain 1` and `slow8000_fit.json`.
The spacing projection keeps the 380 ps high width, pulse model and
input lead unchanged. The low duration changes the trailing margin
one-for-one. This assumes the latch is already transparent as data arrives.

### Replay a new execution graph

Use the [logic graph](../../../../wave-rv32/surfing/ops/LOGIC.md) and
retrieved CAE logs. The input pack is `{b,a,op}` with a 5-bit opcode.
Set `logs` to the run directory. Omit `--crosscheck-cuda` for CPU only.

```sh
logic=../wave-rv32/build/surf_ops/rv32_surf_logic.json
python3 -B -m surfing.transfer.backannotate.generic "$logic" \
    "$base/slow8000_fit.json" "$out/logic.json" "$out/estimate.json" \
    --period 6200 --logic-log "$logs/logic_shadow.log" --crosscheck-cuda
```

For a staged estimated-load deck, replace `--logic-log` and
`--crosscheck-cuda` with `--stage "$deck"` and match its period.
Repeat with `--observed "$out/observed.json"` after the transient. The
scorer checks the saved profile, summary, graph and deck before comparing
the forecast to the new samples.

The [6.2 ns logic profile](logic6200_profile.json) applies the median
registered clock insertion and pooled TX and receiver delays of the
15-level adder to 26 levels and 3,628 gates. It drops all stage and
gate corrections. A basis of 64 words includes all-zero, all-one
and repeated operands. The last level's median pulse runs from 2727
to 3088 ps and the bank updates at 2999 ps. These numbers extrapolate
to a different fanout tree. The forecast omits launch qualification.
For graphs with early outputs, `receiver_ps_by_bit` adds one shared
receiver latency to each output's own capture level.

The three CAE input hashes match the 6.2 ns single-wave replay. All
output bits matched on CPU and CUDA. The table counts every idle clock
and each neighboring pair of issued words.

| Input stream | Cycles | Issued | Adjacent pairs | Bit checks |
|---|---:|---:|---:|---:|
| [Independent arithmetic](late6200_stream.json) | 10,261 | 10,240 | 10,239 | 328,352 |
| [Adversarial control targets](target6200_stream.json) | 142 | 21 | 1 | 4,544 |
| [Shadow workload logic](logic6200_estimate.json) | 8,789 | 4,932 | 3,336 | 281,248 |

Every earlier output pulse had finished before the next TX pulse.
The maximum CPU and CUDA discrepancy was 1.37 × 10⁻¹² ps or less.
These are numerical and functional checks of the estimator.

## Estimate extracted wires before simulation

Use a staged [registered deck](../../../../wave-physical/surfing/compile_io/README.md)
at the calibrated TT clock and phase. Set `target` to that deck's directory.
The commands below read the target's metadata and route. Supply a fresh
output directory so a new run preserves the archived predictions.

```sh
route=../wave-physical/build/surfing/compile_io/rv32_exec
fit=$base/phase760_fit.json
python3 -B -m surfing.transfer.backannotate.route "$graph" "$fit" "$route" \
    "$target" "$out/routed.json"
python3 -B -m surfing.transfer.backannotate.pins "$graph" "$fit" "$route" \
    "$target" "$out/routed.json" "$out/pins.json"
python3 -B -m surfing.transfer.backannotate.policy "$graph" "$fit" "$route" \
    "$target" "$out/policy.json" --periods 760 820 860 900 --ceilings 30 20 15 10
```

After simulation repeat the `pins` command with
`--score "$out/pins_observed.json"`. It also writes a gzip CSV of errors
by driver and sink rail. A missing, wrong or extra pulse excludes that
pair from numeric timing error. The separate pair and peak counters retain
those failures. If all pairs and D transitions align, the `route` command
with `--score "$out/routed_observed.json"` compares the D window and
per-level errors.

The [frozen forecast](rc760_forecast.json) uses extracted total net
capacitance including coupling. It treats aggressors as static. It adds
the compiled data-load slope above 1 fF on internal rails or 3 fF on
final rails. The clock estimate charges cumulative spine excess at
1 ps/fF, local tap excess at 1 ps/fF, branch at 0.4 ps/fF and leaf at
0.55 ps/fF. It adds HD load corrections against the estimated 2 fF per
connection. The [HD slopes](route.py) use the TT Liberty 10–40 fF
secant at 40 ps input slew. Receiver load sensitivity uses the buffer
rise slope. Each [sink projection](rc760_pin_plan.json) uses
`ln(2) R (C/2 + 3 fF)` for the wire contribution. The reset estimate
scales the cell decay constant by the more heavily loaded rail, using
18 fF as the effective internal capacitance.

The [clock and wire sweep](rc760_policy.json) varies launch spacing
with the 380 ps high width and fitted clock pulses held fixed. It
balances the smaller input lead and trail on a 5 ps phase grid. The
capacitance ceilings cap data-rail loads in the model while keeping
clock and receiver loads unchanged. They quantify sensitivity without
predicting a legal placement. At 860 ps the model gives +106 ps setup
and +116 ps hold but still reports two nonpositive pulse widths.
Treat these widths as lost-pulse warnings. Capping the six rails above
30 fF raises the narrowest pulse to just 20.5 ps. Check the full rail
and receiver waveforms even if the estimated clock window is open.

### First extracted route

The nominal model admitted TT760. The SPEF model flagged it. The
[transient](rc760_pins_observed.json) failed. Four driver pairs
816 → 899 → 974 → 1044 and their five sink pairs had incomplete
sequences. The [rail table](rc760_pins_observed.csv.gz) reports zero
aligned events for those pairs. All 67 changing D-pin edges aligned.

| Mean absolute error in ps | Estimated wires | SPEF |
|---|---:|---:|
| Driver rise, 9,232 pulses | 191.652 | 69.398 |
| Driver width | 31.818 | 44.405 |
| Sink rise, 11,168 pulses | 194.242 | 70.001 |
| Sink width | 31.045 | 43.082 |
| D contamination | 269.796 | 68.394 |
| D settling | 288.140 | 80.837 |

The SPEF model predicted D23 settling at 2525.119 ps on launch 1.
The observed edge was at 2524.800 ps. Width error increased, and
neither model found the four missing driver pairs or four bad joint
resets among the aligned drivers. A positive estimated TX trail of
13.651 ps also missed a measured −80.067 ps. The transient had 284
assist peaks below 1.62 V, including 1.1914 V at f841. A half-supply
crossing cannot establish full voltage swing.

### Estimate clock peaks and launch aperture

Fit the [clock model](assist_fit.json) on one extracted registered
TT route. Set `route` and `target` to that route and its simulation.
Set `guided` to a second routed directory for the same graph.

```sh
python3 -B -m surfing.transfer.backannotate.assist "$graph" "$route" \
    "$out/clock.json" --train "$target"
python3 -B -m surfing.transfer.backannotate.assist "$graph" "$guided" \
    "$out/clock.json" --period 880 --phase -215 --forecast "$out/leaves.json"
```

Pass `--assist "$out/leaves.json"` to both `route` and `pins` to
propagate the predicted assists. To score the clock model, repeat
the second command with `--score "$guided_deck" --out "$out/clock_score.json"`.
Keep the original high width and extend only the clock low time.

Each clock leaf contributes the weakest peak and the earliest rise
and latest fall at 10% of supply. The model fits a normalized charge
time `−1 / log(1 − peak / VDD)` with the voltage ratio clipped to
0.01–0.995. Ridge regression uses the extracted leaf, parent, tap,
trunk and spine capacitances, leaf coupling, level and fanout.
Separate 50% crossings model startup and later launches. The leaf
array stores nominal and guarded peaks in V, then 10% rise and fall,
startup rise and fall, and steady rise and fall in ps.

The first route has 170 leaves, six with a weak peak. Holding a whole
branch out at a time gave 28 mV mean absolute peak error. The point
estimate missed three leaves. Adding the 95th percentile absolute
charge-time error detected all six with 15 extra flags. The guard
uses these same residuals, so this is a training diagnostic.

For TX aperture, the model fits D arrival and settling by polarity
and load, leaving a whole transmitter out at a time to estimate error.
It evaluates both polarities at every TX. It assigns the phase change
directly to D and extends trail by the change in period. A conservative
screen subtracts the 95th percentile errors for the clock edge and
the data boundary. The fit on the first route estimated −95.696 ps at
`p1_0_l2`, the same leaf as the measured failure. A different period
can improve trail while leaving weak clock peaks. Check peak swing
before using a phase or spacing change as a remedy.
