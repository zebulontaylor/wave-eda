# Forecasting compact tile timing

For new lowered circuits, start with the [compiled graph screen](compiled/README.md).
It estimates pulse timing and ranks candidate reads from a graph and vectors.

Use a short loaded clock simulation to estimate data pulses and choose read
delays for a connected SPICE run. The CPU model uses NumPy and PyTorch.
Run these commands in `wave-eda` with the sibling `wave-physical` checkout.

```sh
export OPENBLAS_NUM_THREADS=1
python3 -B -m surfing.transfer.predict tail480 --witness
python3 -B -m surfing.transfer.predict tail480 --words 0 ffffffffffffffff 1009200b30034007 --read 1520 1540
python3 -B -m surfing.transfer.predict tail480 --period 470 --read 1520 1540
python3 -B -m surfing.transfer.study
python3 -B -m unittest surfing.transfer.test_transfer
```

The first two commands use [archived clock replicas](probes.json). The third
runs ngspice on one spine for a different period, caching the checked deck
and raw trace under `build/surfing/transfer/tail480_period470`. With no
`--words`, the six nominal words apply. Choose the base topology and timing
inverter width using the [case list](../inset/samples.py). D changes at +70 ps.
See [routed timing](routed/README.md) for SPEF and two-pair transmitters.
The [portable fit](routed/stream.md) screens new sequences on three routed
tile configurations without the original SPICE traces. It includes a
continuous CPU and CUDA comparison and selected SPICE challenges.
Use the [registered model](routed/registered.md) for the routed tile with
64 input latches and 40 output flops at a 624 ps period.

`q_ps` gives the predicted intersection of stable receiver intervals in ps from
each root edge. `q_guard` checks only whether the requested delay leaves at
least 20 ps on each side. A missing endpoint makes that check fail.
`warnings` counts pulses with less assist time remaining at the predicted
rise than any calibration replay of that operation. A warning calls for
checking the burst and all downstream gates. Zero warnings cannot establish
reset. Use full SPICE to check rail levels, stored bits and timing guards.

## Evidence available before a target run

[Training](model.py) uses the [TT480 cut2 tile](../inset/tt480.json) with six
launches and the [isolated TT sweep](../../../wave-physical/surfing/lean_fitted/tt.json)
at 3, 6 and 11 fF. Valid isolated samples have one quarter of the aggregate
weight of connected samples per operation. The fit separates rising and falling
edges. It models input skew, the conducting stack, prior pin states, fanout,
time free after preceding controls and remaining assist time. Fall features
include the last branch to stop conducting. A false AND with both inputs low
can stay active after the first branch releases.

The [clock replica](clock.py) drives 10 fF per TX4 input and 7 fF per logic
assist. The connected TT480 minus replica error is averaged over quadrants,
separating startup from subsequent launches. Longer bursts reuse the last
clock cycle. The [previous model](../inset/model.py) and new model get
identical clocks, word order and transmitter calibration. Both use the same
per-polarity median receiver delay on **changing** outputs for edge-model
comparisons. The original all-output receiver envelope is scored separately.

[Results](results.json) distinguish three clock sources.

| Key | Information used |
| --- | --- |
| `probe` | Loaded replica for the requested timing tree, no target tile measurements |
| `prior_burst` | Measured six-word target clocks, repeating the final leaf timing |
| `measured` | Same-run target clocks, a diagnostic of data-path error |

For TT480 itself, only the last two launches are scored after fitting the first
four. Other six-word tests vary the circuit or period while sharing the nominal
stimulus. [Witness inputs](../inset/README.md) were selected independently of
this fit. The [520 and 480](forecast.json), [440](tail440_forecast.json) and
[460](tail460_forecast.json) forecasts preceded reading the corresponding
eight-word measurements. All three tail periods use the same words.
`study` verifies hashes of the predicted edges and assist margins in fs,
then compares against the archived samples.

## Eight-word results with replica clocks

Each row covers 320 output pulses. Rise and width columns show mean absolute
errors in ps, and the maximum column gives the largest absolute rise error.
Each pair lists the previous model followed by the transfer model.

| Case | Rise | Maximum | Width | Predicted Q, ps | SPICE Q, ps |
| --- | ---: | ---: | ---: | --- | --- |
| Trim 520 | 9.71 → 5.12 | 51.59 → 18.33 | 20.40 → 6.47 | 1490.89–1559.57 | 1477.08–1555.80 |
| Tail 480 | 6.18 → 4.71 | 41.75 → 21.52 | 13.36 → 4.68 | 1492.50–1585.81 | 1492.91–1588.45 |
| Tail 460 | 6.02 → 4.85 | 36.89 → 22.97 | 9.91 → 4.84 | 1495.07–1565.78 | 1511.00–1568.97, reset failed |
| Tail 440 | 9.07 → 5.83 | 87.94 → 39.35 | 12.04 → 6.18 | 1500.81–1546.10 | Wrong Q18, reset failed |

The observed windows use interpolated 10% and 90% crossings. The physical
checker samples voltages, so its endpoints can differ by a timestep. Across the
two electrically clean witnesses, 19 of 242 read delays (1200–1800 ps every
5 ps) met the interpolated guard. The original envelope falsely accepted 0 of
223 bad delays and rejected 17 of 19 good delays. The previous edges with
the shared receiver falsely accepted 1 and rejected 8. The transfer model
falsely accepted 0 and rejected 3. It rejected 1510 ps at trim 520 by 0.892 ps.
At tail 480 it correctly rejected 1500 and accepted 1538 and 1540 ps.

At tail 460 the new predictor accepted three unsafe delays on the same
Q-only grid, including 1520 ps. It gave no pulse warning. SPICE found
[17 failed low intervals on four relays](../inset/tail460_witness.json).
At 440 it warned at gate 1055 on launch 2 but missed the actual 1.335 V
runt at 1231 on that launch. This counts as one false alarm and one missed
fault. Propagating warnings to all downstream gates on that launch catches
1231 with nine false alarms. This extra check was added after the miss.

The [relay diagnostic](relay.py) also followed these failures. It keeps the
first late double-fanout relay, its 28-gate cone, 108 first loads, relevant
transmitters and timing trees. The worst sampled joint low on pair 1202
was [0.070, 0.368 and 0.743 V](relay.json) at 480, 460 and 440 ps. The
0.18 V threshold separates the passing burst from both failures. This
limited cone does not check every gate.

## Pulse failures, reset and corners

The six-word TT440 cut2 and TT430 tail controls contain 39 missing or
sub-90% pulses across 11,712 gate launches. The prior weak-or-reset flags
missed four and falsely flagged 3,448. The new direct warning missed none
and falsely flagged 175. Missing edges contribute no timing error sample.
Both neighboring gap errors are excluded. Each stage in the archive gives
count, mean absolute and maximum absolute errors for rise, fall, width and
the 50% gap from previous fall to current rise.

[Isolated recovery](recovery.py) uses the 95th percentile delay from the
predicted fall to joint readiness, interpolated by load. Readiness requires
both rails below 10% and both internal drains above 90%. Holding out entire
trials 7, 11 and 14 at every load isolates all 367 observed misses among
1,476 intervals. The prior rule missed none and rejected 1,097 good
intervals. The new rule missed three and rejected 20. Adding 5 ps reserve
missed none and rejected 131. On 1,640 valid intervals at unseen 4.5 and
8.5 fF, false rejections fell from 608 to zero with either new rule. These
are isolated cell tests with driven inputs.

[Corner results](corners.json) use [independent ±25 mV evaluation-device
shifts](../../../wave-physical/surfing/lean_ocv/screen.json) by row. The
direct warning caught 13 of 14 weak or missing pulses on TT480 inset and
strong cells. At inset gate 1219 on launch 4, the predicted rise was
1263.59 ps with 9.63 ps positive margin. The measured rise was 1288.45 ps
and the peak was 1.604 V. Gate 1204 already arrived 17.91 ps late.
Substituting measured inputs and timing only at 1219 moves its predicted
rise to 1286.04 ps, implicating accumulated upstream error. The
[frozen TT460 split](split460_forecast.json) predicted 1455.03–1562.98 ps
against 1452.67–1563.92 ps measured.

Nominal strong-cell rise error worsened from 6.34 to 6.45 ps. FF330 and
SS2040 use **measured target clocks** to normalize delays. SS output rise
error increased from 177.55 to 291.97 ps and the first valid Q estimate
was 542 ps early. A single time scale cannot establish corner safety.

## Rechecking raw probes

From `wave-eda`, run the following against existing ngspice build directories.
Add `--simulate` only for fresh clock and relay directories. The corner
comparison needs the original full traces in `wave-physical/build/surfing`.

```sh
python3 -B -m surfing.transfer.clock tt480 tt520 trim520 tt440 tail480 tail430 tail440 tail460
cmp surfing/transfer/probes.json build/surfing/transfer/probes.json
python3 -B -m surfing.transfer.relay
python3 -B -m surfing.transfer.corners
```
