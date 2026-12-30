# Stress the 2×2 tile with static delay changes

Every run launches one packed 64-bit word per period and checks all four
10-bit sums. The [pulse replay](../native/README.md) and the
[routed controls](controls.py) get the same 160 directed inputs and
xorshift64 tail. Each instance keeps one delay multiplier for both
polarities, every fanout and all launches. A new run starts from an
empty pipeline. The two-cycle receiver stays on the external clock
while data and pulse timing move.

For the smaller 1,524-cell tile, see the [four-pair transmitter
comparison](TX4.md). It uses the connected-load model, checks a
second input stream covering adjacent operand changes, and separates
receiver changes from timing-spine changes.

## Compare the delayed launch bank and the faster pulse clock

The [matched replay](comparison.json) fixes capture at two periods.
Read each triple as TT / FF / SS. The ten signed fields use 10,000 words
each. Both independent sets use 32 draws at 5% standard deviation and
512 words per draw. The first uses seeds 9421 through 9452. The second
uses [different words](TX4.md) and seeds 9485 through 9516.
Models share the inputs and seed sequence. Their instance inventories
differ. TX4 uses four output pairs per transmitter.

| Tile | Periods in ps | Signed passes out of 10 | First set out of 32 | Second set out of 32 |
| --- | --- | --- | --- | --- |
| Guarded `compact_cut15` | 3200 / 2000 / 13500 | 10 / 10 / 10 | 32 / 32 / 32 | 32 / 32 / 32 |
| `tile_r3` | 3000 / 1900 / 12400 | 10 / 10 / 10 | 32 / 32 / 32 | 32 / 32 / 32 |
| TX4, original receiver | 800 / 550 / 2450 | 10 / 9 / 6 | 30 / 21 / 0 | 27 / 27 / 1 |
| TX4, `sense2` | 800 / 550 / 2450 | 5 / 9 / 4 | 32 / 31 / 2 | 29 / 28 / 4 |

For [`tile_r3`](../../../wave-lab/reports/calibration/robust/validation/README.md),
the three `wp_launch_delay_*` buffers receive the same differential
stress sign as the clock tree. The source changes data half a period
after capture bit zero's local rising edge. Both input polarities
must meet setup and hold at all 64 delayed launch clocks, using the
[routed wire times and constraints](../../../wave-lab/reports/calibration/robust/validation/tile_r3/launch_inputs.json).
The launch screen scales each signed constraint by the launch flop's
factor, rounds up to fs, adds 20 ps and clamps at zero. Minimum input
hold over the ten signed fields is 311.260 / 166.880 / 1281.649 ps.
The cut uses its existing middle and output aperture checks.

The nominal `tile_r3` replay matches the [closed-loop CAE run](../../replay/results/auto_tile_r3_ocv.json)
on 883,681 receiver D changes and 1.2 million captures. The stressed
rows are delay simulations. The comparison reuses the cut's
[guarded signed runs](controls.json) and TX4 cases from
[800 / 550 ps](accelerated.json) and [2450 ps](ss2450.json) where
timing, input and transfer data agree.

TX4 uses 1.15 µm timing inverters after the first two pairs. The
[longer periods](TX4.md) leave more time for the revised receiver.
At 800 ps TT, its longer settling requirement reduces the worst signed
setup margin from +12.16 to −19.34 ps. At 2450 ps SS the margins are
−9.06 and −219.06 ps respectively. Both versions miss internal overlap
at 550 ps FF when timing is slower and arithmetic faster. All phase
lookups for these tests stay inside the measured range.

The SDF screens include 20 ps uncertainty. The TX4 table uses an
exact sample edge. Requiring ±20 ps around that edge gives 7 / 9 / 6
signed passes for the original receiver and 5 / 9 / 3 for `sense2`.
The original independent counts stay unchanged. With `sense2` the
first and second sets pass 29 / 31 / 0 and 27 / 28 / 1 respectively.
The `tx4_sampling` entries test existing margins without moving or
resimulating the internal pulses.

## Compare the fixed clocks

The columns list TT, FF and SS in that order. Each signed case uses
10,000 launches. The ten cases cover both signs of a 5% common shift,
data versus timing shift, x gradient, y gradient and top/bottom split.
Each independent draw uses the first 512 launches with 5% standard
deviation per instance. The nominal 10,000 launches pass on every row.

| Design | Periods in ps | Signed cases passed out of 10 | Independent draws passed out of 32 |
| --- | --- | --- | --- |
| `compact_cut15`, registered | 3000 / 1900 / 12800 | 4 / 6 / 4 | 21 / 26 / 19 |
| `tile_cm3100`, routed wave | 3200 / 2100 / 12400 | 10 / 10 / 10 | 32 / 32 / 32 |
| `tile_cm2700`, routed wave, TT only | 2800 | 10 | 32 |
| `short`, isolated cells | 1000 / 700 / 3000 | 7 / 7 / 9 | 22 / 11 / 7 |
| `grouped`, isolated cells | 1000 / 700 / 3000 | 9 / 9 / 10 | 27 / 12 / 6 |
| `faster`, isolated cells | 1000 / 700 / 3000 | 9 / 9 / 9 | 30 / 30 / 7 |
| `grouped_faster`, isolated cells | 1000 / 700 / 3000 | 10 / 10 / 10 | 30 / 31 / 7 |
| [Four pairs, 1.15 µm](TX4.md), connected-load fit | 850 / 600 / 2600 | 10 / 9 / 9 | 30 / 21 / 0 |
| Four pairs, same fit with `sense2` | 850 / 600 / 2600 | 10 / 9 / 9 | 32 / 31 / 23 |

The isolated-cell result is sensitive to gate loading. Replacing the
transfer curves with [connected-load fits](../../../wave-physical/surfing/fitted/)
reduces the `grouped_faster` independent passes from 30 / 31 / 7 to
5 / 0 / 0. The four-pair tile uses those fits with its own measured
transmitters and timing pulses. On a second sample with new words and
delay draws, the revised receiver passes 29 / 28 / 17. The remaining
failures first occur inside the arithmetic.

The registered reference passes all ten signs at its static 5% settings
of 3200 / 2000 / 13500 ps. At 3000 ps TT with a 5% common slowdown,
the first midpoint setup violation occurs on launch 229. The first
incorrect output sample follows on launch 328. The routed `tile_cm3100`
also passes all ten signs at its static 5% settings of 3100 / 2000 /
12500 ps. The independent draws above use only the original clocks.

With `grouped_faster`, the smallest input overlap margins over the ten
signs are 11.57 / 8.65 / 71.36 ps. Independent mismatch exposes a
different limit. All 2 / 1 / 25 failed draws first violate the receiver
width check, as recorded in the [CPU and CUDA replay](../gpu/results.json).
At SS the narrowest nominal receiver pulse is 478.40 ps against a
425 ps requirement. A late sample cannot repair a short pulse.

The [SS receiver sweep](receiver.json) divides each pulse width by
the local receiver delay factor to find the largest nominal requirement
that would accept it. For draw 29, launch 189, bit 31, a 416.89 ps pulse
and a factor of 1.12289 limit the requirement to 371.27 ps. All other
checks pass on these draws. A 370 ps requirement would admit all 32.
This projection does not change the receiver circuit or its measured
425 ps envelope.

## Check sensitivity to the gate model

The [connected-load comparison](fitted.json) reuses the same graph,
launch schedule, 512 words, grouping, phase and stress draws. The fits
replace gate delay and width and account for unequal operand arrival
times. Minimum input overlap, recovery and width limits still come
from isolated cells. The checks cover nominal, both signs of 2% and
5% in the five fields, and 32 independent draws.

| Corner | Later inverter width | Nominal launches without flags | Minimum nominal overlap in ps | Signed 5% cases passed out of 10 | Independent draws passed out of 32 |
| --- | ---: | ---: | ---: | ---: | ---: |
| TT | 0.80 µm | 451 | −30.92 | 1 | 0 |
| TT | 0.95 µm | 512 | 13.64 | 9 | 5 |
| FF | 0.80 µm | 162 | −34.87 | 1 | 0 |
| FF | 0.95 µm | 512 | 0.17 | 6 | 0 |
| SS | 0.80 µm | 512 | 80.91 | 9 | 0 |
| SS | 0.95 µm | 512 | 101.91 | 9 | 0 |

For example, the 0.95 µm taper passes nominal at all corners, but
2% slower timing and 2% faster data already break overlap at TT and FF. A positive
capture margin cannot compensate for this internal failure.

On that taper every nominal TT and FF gate event fits inside the measured phase
range. With 5% slower timing and 5% faster data, 47,706 of 991,232
events at TT and 54,381 at FF fall outside it. The solver uses the
unassisted response there. `outside_table` counts these events separately
from failed checks. The resulting negative margins depend on that
fallback and the extrapolation limits in the fit.

Requiring every event to stay in the measured phase range would leave
the signed pass counts unchanged for both grouped designs in the
isolated-cell table. For `short`, only 5 / 5 / 8 cases pass this stricter
screen. For `faster`, 8 / 8 / 8 pass.

## How to read the measurements

The [pulse results](results.json) use 1000 / 700 / 3000 ps at TT / FF / SS,
with 2T capture. The [operating schedule](../operating.py) uses the
[loaded timing chain](../../../wave-physical/surfing/pulses/README.md),
[launch and receiver measurements](../../../wave-physical/surfing/io/) and
[6 and 11 fF cell tables](../../../wave-physical/surfing/cells/).
The first four pulses use measured timestamps. The rest repeat the
last insertion and width. The model checks every gate for input
overlap, width, recovery, spacing and alignment to its intended pulse.
At the receiver it also checks width, low time, latest settling,
earliest contamination, launch index and value.

The `long` runs use 10,000 words per field. A negative internal margin
rejects a run even when its candidate output bits still match. Propagation
continues to find other exposed launches. The `good` count means launches
with no flags. Once pulses collide, the model cannot predict which
analog events survive. The `short` sweeps use the first 512 words. Each
entry gives the first failing launch index, starting at zero, or
`null` for a pass. The TT `short` design passes this prefix under a
negative 5% y gradient, then misses overlap on launch 641.

### Change the pulse distribution

The four [network variants](network.py) use the same 1,936 cells
at 16 logic levels. Four timing spines have a transmitter tree at tap
zero and a tree at each of the other 16 taps. Each branch drives four
leaves. A leaf serves up to eight dual-rail gates or four transmitters.
The [spine groups](../../../wave-array/surfing/levels.py) and leaf order
follow the [connected tile](../../../wave-physical/surfing/tile/run.py).

| Variant | Inverter NMOS width | Gate assignment |
| --- | --- | --- |
| `short` | 0.80 µm | Consecutive quarters of each level |
| `grouped` | 0.80 µm | One spine per output sum |
| `faster` | First two pairs 0.80 µm, remaining pairs 0.95 µm | Consecutive quarters |
| `grouped_faster` | Same taper | One spine per output sum |

All variants share the transmitters in packed input order. Grouping
keeps every subsequent gate on the spine feeding its result. Both
timing profiles shorten the transmitter pulse. The
[sizing measurements](../../../wave-physical/surfing/pulses/sizing.json)
distinguish the taper from using 0.95 µm everywhere.

A tap inherits errors on its upstream spine segments. Each tree also
inherits the errors on the branch and leaf that serve it. The model
takes hop lengths from the first measured pulse and divides mean tree
insertion equally between the two inverter stages. The characterization
uses one explicit pin wire and capacitor loads representing the other
63 slots. Actual gates and transmitters have different loading and slew.
The [full tile circuit](../../../wave-physical/surfing/tile/) tests those
interactions on a shorter sequence.

### Separate timing correction from assignment and sizing

On the original TT network, the negative 5% split first breaks overlap
on launch 99. Its worst overlap margin is −74.04 ps. Reassigning gates
by output brings that margin to +33.55 ps. Slowing all timing by 5%
while speeding up data by 5% still causes a −38.76 ps margin even
after grouping. The taper brings that margin to +11.57 ps.

The grounded-assist control on the grouped taper fails on launch 84
at TT and FF, then on launch 1 at SS. Grounding the assist also
changes nominal latency. A second control freezes the phase used for
delay and width lookup at each gate and launch to that event's nominal
value. It keeps the original nominal stream exactly. Actual pulse
alignment, scaled delays and receiver checks still apply.

With grouping alone, restoring phase feedback increases independent
passes from 4 / 0 / 5 to 27 / 12 / 6. With the taper, the change is
from 26 / 26 / 6 to 30 / 31 / 7. Correction can hurt under a coherent
shift. The TT grouped network with a 5% slower spine and 5% faster
data passes all 512 launches when frozen and fails with feedback.

### Delay fields and timing assumptions

* **Common** scales transmitter delay, cell delay, output width, recovery,
  input requirements, receiver requirements and the timing network
  together. A gate uses the actual perturbed phase and skew in ps to
  look up the transfer, then scales the resulting delay and width.
  The phase axis and skew limits stay fixed. A positive **differential**
  value slows data while speeding up timing by the same fraction.
  The routed controls treat clock buffers as timing and the other cells
  as data.
* **Spatial** x and y gradients run from the negative to the positive
  stress at opposite edges. A negative split speeds up the upper half
  and slows down the lower half. Routed circuits use DEF placement origins.
  The pulse model uses level along x and four equal spine bands along y.
  Within each band, cell coordinates follow pin order. This is a proposed
  arrangement without routed coordinates.
* **Independent** applies Gaussian fractional mismatch with 5% standard
  deviation. Each of the first 32 draws uses seed `9421 + draw` and sorted
  instance names. A hop represents an inverter pair. Each branch, leaf, gate,
  transmitter or receiver gets one factor. Every corner reuses the
  same draw for a given design. Different layouts share the distribution
  and seed, with no one-to-one correspondence between cells. These
  synthetic fields have no associated yield estimate.
* **Pulse widths** follow the mean speed of the three inverters shaping
  launch or five shaping the assist pulse. The estimated assist width
  must leave a low interval on each tap. The transfer table still uses
  its characterized assist width. Changing this estimate cannot predict
  analog amplitude, noise margin or width-dependent gate response.
  The separate transmitter-width sweep changes actual data pulses in
  replay. The skew sweep shifts even and odd leaves in opposite directions,
  including the transmitter leaves.

On the grouped taper, all corners pass the 512-word prefix with transmitter
widths set to 70%, 90%, 110% or 130% of nominal. Opposing leaf shifts of
±20 ps also pass both polarities. At 40 ps one polarity fails TT and both
fail FF. SS passes both.

### Check capture placement

The `calibration` rows vary the period by ±(5 ps + 0.1% rounded up),
leaving source insertion and pulse shape fixed. They intersect the
512-word setup and hold windows at the two extreme periods, allow 40 ps
of sample uncertainty on each side, and restrict the phase to ±T/2.
Any internal failure removes that run's window. The intersection over
nominal and all ten 5% fields is [−116, +452] / [−190, +200] /
[−351, +1500] ps rounded to 1 ps. All include phase zero on the
100 ps grid. These calculations use the grouped taper with isolated
cells. They assume the corner is known before choosing the period.
The main runs always use phase zero.

The `same_rate` rows use the registered static 5% periods. Only the
spacing between launches changes in the model. On the 512-word prefix,
the grouped taper passes nominal and all ten signs at all three corners
with one-cycle capture. Two-cycle capture violates hold and selects the
wrong launch index. A system requiring two cycles here would need to
store the earlier result.

### Compare the routed references

The [SDF controls](controls.json) keep wire delays fixed, scale clock
buffer and data IOPATH delays once per instance, and scale signed setup
and hold requirements before adding 20 ps uncertainty. The registered
case checks all 60 middle flop apertures and relaunches the sampled
bits at their own clock edges with the routed clock-to-Q delays. The
[CAE comparisons](verify.json) match 681,003 receiver D changes and
1.2 million captures for the cut across the three corners, plus TT
`tile_cm2700` and split-field SS `tile_cm3100`. The other perturbed
streams are CPU replay only.

The [static bounds](../../variation/README.md) cover simultaneous early
and late path changes. The finite SDF runs here use one shared multiplier
per cell and a specific input stream. The pulse runs additionally check
internal overlap and recovery but rely on measured building blocks
without a routed arithmetic layout. The two screens cannot certify the
same physical margin.

## Reproduce the comparison

From `wave-eda`, run the saved evidence checks with Python 3.10+ and
the sibling checkouts. To regenerate the pulse sweep, build the native
replay library with Make and a C++17 compiler. A complete run needs
several minutes on one CPU.

```sh
python3 -B -m unittest discover -s surfing/variation
make -C surfing/native
python3 -B -m surfing.variation > build/surfing/stress.json
cmp build/surfing/stress.json surfing/variation/results.json
python3 -B -m surfing.variation.receiver > build/surfing/receiver.json
cmp build/surfing/receiver.json surfing/variation/receiver.json
python3 -B -m surfing.variation.fitted > build/surfing/fitted_stress.json
cmp build/surfing/fitted_stress.json surfing/variation/fitted.json
```

For one profile, add `--corner tt --variant grouped_faster`. This omits
the extra controls and calibration search. To rerun the SDF controls,
use the [replay prerequisites](../../replay/README.md) and the nominal
gate exports for `tile_cm2700`, `tile_cm3100` and `compact_cut15` under
`../wave-physical/build/gate/`. The comparison reads the existing routes.

```sh
make -C replay cpu
python3 -B -m surfing.variation.controls > build/surfing/controls.json
cmp build/surfing/controls.json surfing/variation/controls.json
```

To compare all receiver events with the CAE runs, set `CUT` to the
registered run directory, `FAST` to the fixed-period `tile_cm2700` run
and `SPLIT` to the SS `tile_cm3100` split-field run at 12,400 ps.

```sh
python3 -B -m surfing.variation.verify "$CUT" "$FAST" "$SPLIT" > build/surfing/verify.json
cmp build/surfing/verify.json surfing/variation/verify.json
```

For the faster clock comparison, add the gate export for `tile_r3`.
Set `R3` to the archived `auto_tile_r3_ocv` closed-loop CAE log
directory. The [comparison script](comparison.py) checks the
calibration clock, input words and hashes of all 40 receiver traces.
It reuses matching entries in `controls.json`, `accelerated.json` and
`ss2450.json`. With [CUDA](../gpu/README.md), add `--gpu` to accelerate
the new TX4 runs.

```sh
python3 -B -m surfing.variation.comparison "$R3" > build/surfing/comparison.json
cmp build/surfing/comparison.json surfing/variation/comparison.json
```
