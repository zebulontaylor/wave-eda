# Replay the compact inset tile

Use the extracted inset cells and a connected timing tree to look for
launches worth repeating in ngspice. The tile computes four unsigned
10-bit sums per launch. The `cut2` graph has 968 gates after the 256
transmitter pairs. Its first outputs reach storage at level 9, two levels
ahead of the final carry. Reading earlier helps those outputs hold their
value but can catch a late carry before it settles. The
[`tail3` variant](../../../wave-physical/surfing/lean/relays.py) restores
16 output relays on bits 0–2 of each sum.

## Run the checks

From `wave-eda`, use Python 3.10+, NumPy and PyTorch with the sibling
`wave-array` and `wave-physical` checkouts. The replay reads the saved
crossings, so it runs without ngspice.

```sh
python3 -B -m unittest surfing.inset.test_inset
python3 -B -m surfing.inset tt480
python3 -B -m surfing.inset tail480 --cuda
```

Each replay compares with its saved report. A zero exit code means the
results matched, including any warnings and negative controls. Add
`--cuda` to repeat the propagation on a CUDA device and require matching
hashes of all bits, pulse times and margins, plus identical reports.
The CPU fits the coefficients and scores the receivers in either mode.
The archived runs used PyTorch 2.13.0 and a GeForce RTX 4060.

The [sample exporter](samples.py) checks the deck and cell files in
`wave-physical/build/surfing` before reading a completed transient. For
example, `python3 -B -m surfing.inset.samples tt480` compares all crossings
against [tt480.json](tt480.json). Use `--save` on the sample exporter or
the replay command to replace the corresponding archive. Times in the
sample files are integer fs relative to the launch root. The data and timing
rows give 50% crossings. Transmitter guards use 10% crossings, and
receiver transitions record both 10% and 90%. An absent pulse gets `[-1,-1]` and
an explicit failure record. The exporter uses the interval from one
quarter-period before to three quarters after each local timing edge to
associate pulses with launches. It rejects ambiguous matches.

## Interpret the results

Each trial uses the [10,240-word stream](../native/README.md) and a
[324-word stream](../../../wave-array/surfing/transition.py) covering every
ordered adjacent operand pair, including repeats. On `cut2` that gives
33,440 gate-specific transitions. The extra relays on `tail3` bring the
count to 33,504. The replay checks every computed bit
against the independent packed arithmetic reference, then continues
propagating one candidate pulse per launch through any timing warning.
Matching arithmetic cannot establish that the circuit transmitted those
pulses. There is no receiver clock or sampling flop in the transistor deck.

The reports record the previous and current packed inputs, the gate ID
or transmitter bit, and the zero-based launch for each first and worst
warning. Hold warnings name the new launch that threatens the preceding
read. All margins and delays below use ps.

| Replay | Read | Long stream index warnings / 409,600 | Adjacent stream index warnings / 12,960 | Long stream setup | Hold |
| --- | ---: | ---: | ---: | ---: | ---: |
| [TT 480 tail, 0.95 µm](tail480_results.json) | 1500 | 11 | 0 | −14.439 | 61.232 |
| [Same waveform](tail480_results.json) | 1538 | 0 | 0 | 23.561 | 23.232 |
| [Same waveform](tail480_results.json) | 1540 | 0 | 0 | 25.561 | 21.232 |
| [TT 460 tail, 0.95 µm](tail460_results.json) | 1500 | 0 | 0 | 1.284 | 40.526 |
| [Same waveform](tail460_results.json) | 1520 | 0 | 0 | 21.284 | 20.526 |
| [Same waveform](tail460_results.json) | 1540 | 0 | 0 | 41.284 | 0.526 |
| [TT 440 tail, 0.95 µm](tail440_results.json) | 1500 | 0 | 0 | 21.858 | 19.676 |
| [Same waveform](tail440_results.json) | 1499 | 0 | 0 | 20.858 | 20.676 |
| [Same waveform](tail440_results.json) | 1523 | 0 | 0 | 44.858 | −3.324 |
| [TT 520, 0.95 µm](trim520_results.json) | 1510 | 105 | 19 | −30.394 | 33.292 |
| [TT 520](tt520_results.json) | 1500 | 1,368 | 196 | −65.826 | 20.267 |
| [TT 480](tt480_results.json) | 1440 | 5,505 | 445 | −106.318 | 40.848 |
| [TT 440](tt440_results.json) | 1320 | 94,465 | 4,030 | −198.138 | 119.289 |
| [TT 430 tail](tail430_results.json) | 1505 | 0 | 0 | 1.288 | −9.935 |

The timing-chain NMOS width is 1.15 µm unless marked 0.95 µm.
`tail` indicates `tail3`. The 430 ps control illustrates why the index
check alone is insufficient. It misses hold and the connected SPICE
trace lost eleven data pulses.

At 480 ps on the original `cut2` graph, the 30 ps input ramp centered
at root +70 ps cleared the
preceding 10% timing-leaf fall by at least 153.960 ps. It ended at least
79.811 ps before the next rise. Moving only the ramp to root −96 ps
makes the earlier clearance −12.040 ps. These checks use the measured
leaf times for every changing bit. The control leaves the transmitter
output model unchanged.

The [receiver envelope](../../../wave-physical/surfing/io/results.json)
requires a 120 ps pulse and 100 ps low interval. The index check treats
each output rise as settled after 220 ps and compares the last settled
launch with the requested index, even when bits repeat. Hold uses 100 ps
from the following rise to possible contamination. The 2T control selects
a different index or no settled arrival at every sample. A late read
can admit the following word.

`windows` intersects the earliest safe read and latest hold limit at each
output level. A larger left endpoint than right endpoint means no common
read. The guarded interval also subtracts 20 ps on each side and accounts
for the worst observed early and late prediction errors separately at that
level. These empirical errors are a sensitivity test. They do not bound
unseen launches. For TT 480, the long stream gives 1437.177–1443.975 ps
at level 9 and 1590.026–1624.653 ps at level 11 after those allowances.
The shared interval is empty.

For the trimmed 480 ps `tail3` graph, the long replay gives a shared
interval of 1514.439–1561.232 ps. Reserving 20 ps on each side leaves
1534.439–1541.232 ps. At 1538 ps both predicted bursts clear that guard, with no
width or output-gap warnings. The [six-word trace](../../../wave-physical/surfing/lean/traces/tail3_w095_inset_gds_tt_480_d70_s100.json)
leaves 100.5 ps before and 44.5 ps after that read. Across its 240 output
rises the model misses by 5.539 ps on average and up to 24.471 ps.
Applying the directional error allowances leaves no shared interval.
The long run also flags 751,044, 1,120,529 and 2,061,498 recovery checks
using the 3, 6 and 11 fF isolated loads respectively.

At 460 ps, the long replay leaves a 1518.716–1520.526 ps interval
after the 20 ps reservation. Both streams clear that check at 1520 ps.
The shortest predicted long-stream receiver gap is 100.355 ps. The
[six nominal launches](../../../wave-physical/surfing/lean/traces/tail3_w095_inset_gds_tt_460_d70_s120.json)
have up to 21.285 ps of receiver-input rise error. Accounting for
that error again leaves no shared interval. The 11 fF recovery check
flags 2,896,622 events.

At 440 ps, the trimmed `tail3` graph has one long-stream hold warning
within 20 ps at a read of 1500 ps. The 20 ps reservation leaves only
1498.142–1499.676 ps before accounting for model error. Its six nominal
launches have up to 28.526 ps of receiver-input rise error. The long
stream also flags 14,210 receiver gaps at or below 100 ps and 3,667,934
recovery checks at 11 fF. Shifting the read cannot repair those pulses.

`raw_q_ps` instead uses measured 10/90% transitions of stored data in the
six-word burst. Each endpoint records time, driving gate and launch.
The TT 480 shared interval is 1463.524–1495.068 ps by interpolation.
The physical check takes the adjacent samples inside that interval,
1467.5–1492.5 ps. Neither leaves 20 ps on both sides.

## Model and validation

[The model](model.py) fits separate linear regressions with an L2 penalty
for each gate operation. It predicts rise delay from the enabling input
and fall delay from the local assist fall. A single low operand enables
the false AND path. A majority gate needs the first two agreeing inputs.
The predictors include assist phase and width, pin skew, pulse tails,
preceding operand values, reset time and the downstream gate types and
pin positions. Four transmitter copies use separate average delays by
binary transition. An unobserved startup polarity uses the average for
that polarity. The first six timing-leaf waveforms come from the selected
deck. Later launches repeat its final waveform one period apart.

The training set combines all 5,808 connected TT 480 gate pulses with
7,048 valid [isolated observations](../../../wave-physical/surfing/lean_fitted/tt.json).
For each operation the isolated data get one quarter the aggregate weight
of the connected data. Both use the same extracted cell file. A separate
fit excludes the last two connected launches for a diagnostic, including
the repeated final word. Their 80 receiver-input rises have 7.121 ps mean
and 39.225 ps maximum absolute error. The remaining periods reuse the
full TT 480 fit with the selected graph and its measured timing leaves.
The model omits distributed wire RC, supply noise and device variation.

For each ordered transition, the reset check compares time from the
previous latest input or assist fall to the next earliest rise with the
longest isolated time to both rails below 10% and both drains above
90%. If a trial never reset, the available interval supplies a lower
bound on the requirement. The 3, 6 and 11 fF columns apply each load's
limit everywhere to show sensitivity. The combined check takes their
maximum. It warns 608 times on 1,690 valid
[held-out observations](../../../wave-physical/surfing/lean_fitted/holdout.json).
The weak-pulse check compares conducting overlap with the largest
overlap seen on an absent or sub-90% output for that transition.

The connected 440 ps `cut2` control lost five pulses and had seven more data
pulses below 90% supply. The reset check flags all twelve but also
1,653 other events. The weak-pulse check misses all twelve. All five
absent pulses have predicted widths above 135 ps. Their rise and fall
errors are undefined, so they are listed separately and excluded from
the error statistics. There is no common Q result reported for this
damaged trace. The [local recovery study](../../../wave-physical/surfing/lean_fitted/README.md)
examines the distinction between incomplete reset and lost pulses.

## Replay the selected inputs in ngspice

The [520 ps](trim520_witness_plan.json) and [480 ps](tail480_witness_plan.json)
plans fix the eight packed inputs, forecast and deck hash for each
trimmed timing chain. Each burst takes the worst setup and hold events
across both streams, with their two predecessors. A final pair toggles
one bit with distinct row and column operands. The short burst can
differ from the original stream because the timing tree starts from
rest and the preceding word history changes. The predictions are for
the short bursts. Both setup cases reach Q18. The 480 ps hold case
repeats Q3, exercising its pulse path without a Q transition. The
[440 ps](tail440_witness_plan.json) and [460 ps](tail460_witness_plan.json)
plans reuse the eight 480 ps inputs in the same order. Their
`selection_case` identifies the source of the stream indices and original
margins. The short-burst predictions use the nominal timing leaves at
each period.

The [520 ps transient](trim520_witness.json) passed all 320 stored
bits at the designated 1510 ps read. Its common sampled Q interval
was 1477.5–1552.5 ps. At 1560 ps, eight bits were unsettled. The
model identified Q18 on launch 2 as the limiting setup event and
predicted a miss of 29.516 ps. Its input rose 1277.093 ps after the
root, 42.423 ps earlier than predicted. Q18 reached 90% at 1477.080 ps.
Across the [320 receiver-input rises](trim520_witness_samples.json)
the mean absolute error was 9.033 ps and the maximum was 50.450 ps.
That exceeds the 36.099 ps maximum on the six nominal launches.

The [480 ps transient](tail480_witness.json) returned the correct 320
bits at 1500 ps but failed the 20 ps guard. Q18 on launch 2 reached
90% at 1492.909 ps. Its input rose at 1293.855 ps, 1.422 ps later
than predicted. The sampled Q interval shrank from 1437.5–1582.5 ps
in the six-word burst to 1495–1587.5 ps. The designated read left
only 5 ps of setup. At 1538 ps, setup and hold were 43 and 49.5 ps.
At 1540 ps, they were 45 and 47.5 ps. Both bursts meet the 20 ps
storage guard between 1515 and 1562.5 ps. The
[receiver-input rises](tail480_witness_samples.json) had 5.875 ps
mean and 40.721 ps maximum absolute error. A timing estimate using
the modeled input rise plus 100 ps overestimated the earliest Q
change by up to 3.870 ps.

The [460 ps transient](tail460_witness.json) failed the return-to-zero
check on 17 gaps across buffers 1202, 1206, 1210 and 1214. At buffer
1214 the rails never got below 0.499291 V together before launch 6.
Q18 was unsettled at 1500 ps. Its input rose 36.838 ps later than
predicted, and Q18 reached 90% at 1511 ps. All 320 bits were correct
at 1520 ps with only 7.5 ps of setup. At 1540 ps both margins were
27.5 ps. The six- and eight-word bursts share a sampled Q interval of 1512.5–1562.5 ps,
leaving 1532.5–1542.5 ps after the 20 ps reservation. No read shift
repairs the reset failures. Twelve of the 280
[receiver gaps](tail460_witness_samples.json) fell below 100 ps,
with a minimum of 85.020 ps.

The [440 ps transient](tail440_witness.json) lost Q18 on launch 2.
Every read tested between 1480 and 1540 ps returned 319 correct bits
and one wrong bit, including 1499 ps and the [separate timing
forecast's](../transfer/tail440_forecast.json) 1523 ps candidate. The
stored bit never rose for this launch. Moving the read cannot recover
it. The transmitter met the 10% guards on all 222 changed inputs.
All timing leaves reached 90% supply. The weakest was `f1024` on
launch 4, only 0.35 mV above that limit.

For the same inputs at the same launch index, the last enabling path
to Q18 started with transmitter 217 on bit 54. The carry arrived
later and the timing leaf fell earlier at the shorter period. Times are
relative to launch 2, in ps. `measured_paths.setup` in the score below
traces these 50% crossings using the conducting branches.

| Period | TX 217 rise | XOR 1002 rise | Carry 1204 rise | Timing leaf 1231 fall | Overlap | XOR 1231 rise | Width |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 480 | 297.993 | 912.820 | 1198.640 | 1322.976 | 124.336 | 1293.855 | 159.027 |
| 460 | 297.825 | 917.268 | 1213.140 | 1315.003 | 101.863 | 1312.591 | 128.272 |
| 440 | 297.568 | 923.521 | 1236.669 | 1305.194 | 68.525 | 1342.661 | 63.732 |

Gate 1231 peaked at 1.33475 V at 440 ps. Its predicted rise was
87.171 ps early and its predicted width was 181.560 ps. A reset
warning at that gate did not predict the lost stored bit. The
[crossing archive](tail440_witness_samples.json) records the first
failed return to zero on each of six rail pairs. The transient report
counts 24 such gaps on buffers and four on majority gates. Because
the Q18 transitions are missing, the archive leaves `rx_fs` empty
and reports the expected and observed counts in `q_transitions`.

To compare the independent pulse times with the preselected forecast,
run `python3 -B -m surfing.inset.witness trim520 --score`. The score
uses the six nominal timing-leaf waveforms, repeating the last one for
launches 6 and 7. The fit never sees the eight-word measurements.
`measured_receiver_inputs` compares pulse widths and low intervals on
the two data rails at 50% of supply against the isolated receiver
limits. In the eight-word trials the shortest low intervals were
136.869 ps at 520 ps and 100.214 ps at 480 ps. On the
[six nominal launches at 440 ps](tail440.json), 28 of 200 intervals
were shorter than 100 ps. Gate 1239 had a gap of 90.941 ps before
launch 5. In the eight-word test, 45 of 280 low intervals fell below
100 ps and four widths were shorter than 120 ps. The six-word stored
Q measurements remain usable, but the isolated receiver model does
not cover this part of the waveform.

With the [transistor prerequisites](../../../wave-physical/surfing/README.md)
installed, run from `wave-eda`. Use a fresh build directory for each
case. The simulation creates `build/surfing/inset/tail480_witness/`
and refuses to replace it. The second command remeasures the raw
waveform and compares with the archive. Substitute `trim520`,
`tail460` or `tail440` for the other cases.

```sh
nice -n 15 python3 -B -m surfing.inset.witness tail480 --simulate
python3 -B -m surfing.inset.witness tail480
```

The simulator returns a nonzero status when the designated primary
read or a pulse check fails. Expect exit code 1 for `tail480`, `tail460`
and `tail440`. The report retains other read offsets,
including 2T and 3T, on the same samples. The `--freeze` option writes a
new plan only when none exists. Use `--save` after remeasurement to
archive a completed trial.
