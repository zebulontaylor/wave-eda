# Bound timing for arbitrary consecutive words

Use this check to find pulse-width and timing budgets for the
[fitted SKY130 cells](../../../wave-physical/surfing/fitted/README.md).
It covers every input word and consecutive word pair in the
[event model](../model.py) at a fixed root period. A pass depends on
that model. Validate the selected circuits with [connected transistor
tests](../../../wave-physical/surfing/) before relying on the margins.

Run from `wave-eda` with Python 3.10+ and the sibling checkouts.

```sh
python3 -B -m surfing.bounds --graph tile --corner ff --profile fanout/1.15 \
    --data-ppm 50000 --timing-ppm 5000 --drivers
python3 -B -m surfing.bounds --graph tile --corner ff --profile fanout/1.15 \
    --data-ppm 50000 --timing-ppm 5000 --widen-ppm 200000
```

The first command exits 1. It cannot establish overlap or receiver
width. `needed_ppm` identifies candidate drivers. The second command
assumes 20% longer `sbuf` and `sxor` outputs. It exits 0 with a 1.17 ps
overlap lower bound. Invalid inputs exit 2.

## Read the margins

[The 43 cases](results.json) include nominal, stressed and hypothetical
width results. Each case hashes its graph, cell table, timing records
and interface parameters. Values below are minimum **overlap margins**
in ps. A negative lower bound is inconclusive. It can come from mixing
incompatible bit patterns, pulse extrema or clock rows.

| Graph and [pulse profile](../../../wave-physical/surfing/pulses/README.md) | Periods TT/FF/SS (ps) | TT | FF | SS |
| --- | --- | ---: | ---: | ---: |
| Two-bit adder, `short` | 1000/700/3000 | 94.75 | 63.82 | 256.59 |
| Two-bit adder, `tapered` | 1000/700/3000 | 94.49 | 63.40 | 256.76 |
| Four-product dot, `short` | 1000/700/3000 | −62.13 | −56.70 | 19.52 |
| Four-product dot, `tapered` | 1000/700/3000 | −6.05 | −18.05 | 41.77 |
| Tile, `short` | 1000/700/3000 | −67.73 | −60.39 | 14.02 |
| Tile, `tapered` | 1000/700/3000 | −10.78 | −21.38 | 38.81 |
| Tile, `regular/1.15` | 1000/700/3000 | 28.87 | 12.17 | 85.56 |
| 14-level dot, `fanout/1.15` | 850/600/2600 | 31.92 | 15.08 | 82.70 |
| 14-level tile, `fanout/1.15` | 850/600/2600 | 33.68 | 16.90 | 61.44 |
| Same tile, faster launch | 800/550/2450 | 33.66 | 16.92 | 61.57 |
| Faster launch, ±0.5% data and timing | 800/550/2450 | 21.56 | 9.27 | 22.83 |
| Faster launch, ±1% data and timing | 800/550/2450 | 9.47 | 1.63 | −15.94 |

All rows with positive overlap here also meet the other modeled guards.
SS at 2300 ps instead misses setup even in a nominal two-word replay.
The faster group uses `cadence` at TT and FF and `fanout/1.15/2450` at SS.
The 1.15 µm profiles retain 0.8 µm NMOS in the first two delay pairs.
The regular `short` chain keeps 0.8 µm throughout. `tapered` uses 0.95 µm
after pair two.

The `short` tile bounds reach outside the measured phase range at
104 TT nodes and 220 FF nodes. The [TT replay](../native/results/fitted.json)
actually misses overlap by 9.38 ps at node 1961 on launch 162.
The [tapered FF replay](../native/results/tapered.json) stays inside
the phase table but misses by 0.39 ps at node 1962 on launch 2987.
The tapered TT replay passes that stream even though its all-word
bound remains inconclusive.

The regular graphs use fixed [TX and RX values](../../../wave-physical/surfing/io/README.md).
The [14-level graphs](../../../wave-array/surfing/OPTIMIZED.md) use the
measured ranges of shared, unextracted [two- and four-output transmitters](../../../wave-physical/surfing/io/FANOUT.md)
without added output wire. The bounds allow delay and width anywhere in
those ranges independently. Replays use their midpoints. Periods match
the launch fixtures, but the 850/600/2600 transmitter fixture uses the
0.95 µm taper even with the 1.15 µm chain. The 1.35 µm comparisons reuse
1.15 µm transmit measurements. A different spine can change launch shape.

## What the check covers

* `--data-ppm` scales logic delay, high time, input width limits, overlap
  requirement, recovery, TX delay and RX timing. `--timing-ppm` scales
  root-to-pin insertions, clock pulse widths and TX high time. Each
  quantity can take either extreme at each site and launch. For example,
  50000 allows factors from 0.95 to 1.05. These are deterministic stress
  budgets with no assumed probability or conversion to threshold voltage.
* [Clock bounds](clock.py) cover the startup rows and repetition of the
  final row. The default uses independent absolute insertions.
  `--grouped` shares successive backbone hops within each dot and bounds
  tap-to-pin delays separately. A shared hop cancels when times are
  expressed relative to its tap. Converting these times back to the root
  can loosen other checks. Both settings use the same fixed launch period.
* [The solver](solver.py) keeps early and late rise, width and fall for
  each rail. It enumerates input patterns, allowing even inconsistent TX
  aliases. A majority uses the first two agreeing rises, including all
  orders at ties. A third agreeing pin must be no earlier than the second.
  Each active input must remain high long enough after the trigger.
* [The cell transfer](transfer.py) bounds delay, width and their sum.
  At a fixed trigger, extrema of a pin's clipped head start occur at
  its earliest and latest feasible rise. On each segment the bounds
  are affine in trigger and phase. The solver evaluates the corners
  at interval endpoints, clipping thresholds, phase knots and their
  intersections with assist arrival limits. Integer arithmetic rounds
  outward to 10⁻⁶ ps. This handles nonmonotonic delay curves.
* Each adjacent wave may choose its own extrema. The check compares
  the latest prior input fall to the earliest next input rise, prior
  reset to next trigger, and prior output fall to next rise. The trigger
  must be closer to its own assist than either adjacent assist. Receivers
  require high time and a low interval, settlement by the sample, and
  no change from the next wave until strictly after it. Sample time is
  one period for the adder and two for the dot and tile. Arithmetic
  equivalence is checked [separately](../../../wave-array/surfing/).

`table` reports distance to the nearest measured phase boundary.
Out-of-range intervals include the unassisted fallback and both limits
at the jump. They block a pass. `clipped_nodes` counts a different effect.
The fitted model caps the head-start correction at TT/FF/SS 40/27/118 ps.
It still runs beyond that cap. At nominal 800/550/2450 ps, 16/16/128
tile nodes can reach this cap with excess up to 16.41/15.06/121.97 ps.
Even a positive bound depends on the fit there. The model does not
establish pulse amplitude, slew, dynamic reset behavior, routed parasitics,
source register timing or downstream sampler timing.

## Reproduce a failure

[The witness](witness.py) applies `0`, then `0x00007FC300003A13`.
Gate 1649 sees pattern `100` at pins 1603, 1604, 1602. Pin 1604 must
stay high until after 1602 rises. At 850/600/2600 ps, this pair passes
nominal replay. Multiplying the 175 gates feeding and including 1604 by
0.95 and the 129 remaining gates feeding and including 1649 by 1.05
gives first overlap failures of −3.84/−7.76/−52.26 ps. TX, RX and
the clock stay nominal.

[Reduced SS replays](reduced.json) hold the same words. A signed timing
stress shifts one pin by ±5% of its smallest measured absolute insertion
on every launch. The data gain at that gate has the same sign. These
independent shifts need not come from a single physical spine.

| Selected sites in [the fixture](reduced.py) | SS2450 (ps) | SS2600 (ps) |
| --- | ---: | ---: |
| Nominal | 131.63 | 131.58 |
| Three sites including 1604 | −8.40 | −8.46 |
| Seven sites upstream of the 17-gate cut | −4.08 | −4.03 |
| Thirteen sites, data only | −1.94 | −2.02 |
| Full opposing paths outside the cut, `strong` | −113.77 | −113.74 |

Every proper subset of the three or seven fixed stresses passes both
two-word tests. Removing any one of the thirteen also clears that test.
Other words or fields can have different minima. The nonzero word alone
triggers the same failures. All phases remain in range, but SS2450
majority skew is 170 ps nominal, 305 ps for seven sites and 414 ps for
`strong`. Gate 1649 checks overlap before its own response correction.
Its driver 1602 already uses the 118 ps cap at head starts of 138,
224 and 298 ps respectively. See `clipped_head_start_ps` for each
affected gate in the path. The model continues generating events
after a failed guard, so later events are diagnostic only.

The [17-gate transistor test](../../../wave-physical/surfing/cells/width/README.md#vary-only-gates-upstream-of-the-slice)
uses six modeled boundary signals at SS2450. The `seven` schematic
passes despite the model warning. In `strong`, the schematic loses
pulse 1649 and holds the wrong bit on launch 3. Widening 1604 alone
restores all 15 reads. With the original extracted cells, overlap is
449.25 ps on launch 1 but three reads are late. Widening ten extracted
gates leaves the same three reads late and adds six reset warnings.

## Size the pulse

[The sensitivity sweep](sensitivity.json) shifts the logic assists
and scales hops after tap two, keeping measured widths and fitted
responses fixed. The best tested overlap at ±5% data was 0.97 ps TT,
2.86 ps FF and −129.39 ps SS. Adding independent ±5% timing on the
same opposing paths gives a replay failure at node 1648 on launch
zero at each of those three points. These schedules test sensitivity.
They have no measured transistor implementation.

[Width targets](results.json) instead hold all rises fixed and charge
each extended high interval against reset time. At ±5% data alone,
lengthening every `sbuf` and `sxor` output by 10/20/30% gives FF600
overlap margins of −4.11/5.55/15.22 ps and SS2600 margins of
−144.81/−96.15/−47.50 ps. SS2600 reaches 1.16 ps at 40%.

The `drivers` list combines every overlap or RX-width deficit at the
two 1.15 µm schedules for ±5% data with zero or ±0.5% timing, plus
±2% on both. Only 116 buffers and 40 XORs out of 1,524 gates receive
the hypothetical TT/FF/SS 30/20/45% extension. The `selective` checks
give at least 15.30/1.17/1.00 ps overlap at ±5% data and ±0.5% timing.
SS2450 setup has only 5.46 ps left. A change in rise time, recovery or
neighboring gates can consume that margin. Recheck it with [the live
gate fixture](../../../wave-physical/surfing/cells/width/).

### Allow rise and reset changes

[The interval study](intervals.json) varies each selected driver's
high time independently. The 232 neighboring gates include the
drivers of selected gates, the gates they feed and the other inputs
of those loads. These stresses explore the scale of changes seen in
the 17-gate fixture. They assume the same ranges on untested sites.

| Corner | Selected gain | Neighbor gain | Rise shift, selected / neighbor | Extra neighbor reset |
| --- | --- | --- | --- | ---: |
| TT | +20…50% | −1…+30% | ±2 / ±1 ps | 50 ps |
| FF | +20…50% | −1…+30% | ±1 / ±1 ps | 35 ps |
| SS | +35…65% | −1…+40% | ±12 / ±6 ps | 220 ps |

The twelve SS drivers needing more than 35% in the fixed-rise
calculation use +45…65%. Reset time includes any added high time,
the rise shift allowance and the extra penalty above. With ±2% on
both data and timing, worst overlap across both schedules is
9.25/0.061/8.06 ps. Raising the selected FF allowance to ±1.5 ps
makes the FF bound inconclusive at −0.54 ps. Even 1 ps is small
relative to the [fit errors](../../../wave-physical/surfing/fitted/README.md#validation-circuits).
At ±5% data and ±0.5% timing these shifts leave FF and SS
overlap unresolved. The SS2450 setup lower bound falls to −47.46 ps.

[The controls](controls.json) check these ranges on the same 408
schematic gate events used to choose them. [The comparison](controls.py)
uses both the raw changes and the changes remaining after subtracting
the fitted shift from altered input arrivals. For high time it divides
the measured width ratio by the fitted ratio. Gain headroom uses
percentage points. All pairs fit the assumed ranges. This comparison
does not cover absolute fitting error, other words or extracted cells.

### Compare reset deadlines

The event model requires each gate to recover by the next trigger.
Use `--quarter-window` to add the [slice's earlier deadline](../../../wave-physical/surfing/cells/width/measure.py).
The trigger must follow its assist minus one quarter period. Output
fall and reset must precede the next assist minus one quarter period.

[Reset lower bounds](windows.json) in ps for TT800/FF550/SS2450 follow.
The trigger and fall checks have positive margins in each row.

| Width and variation assumptions | TT | FF | SS |
| --- | ---: | ---: | ---: |
| Original, ±0.5% data and timing | 177.8 | 145.5 | 368.8 |
| Fixed extensions, ±5% data and ±0.5% timing | 133.8 | 129.5 | 121.5 |
| Interval extensions and neighbors with rise shifts, ±2% both | 66.9 | 68.8 | −245.3 |

The last row allows 220 ps of extra neighbor reset **in addition to**
any added high time at SS. That assumption leaves the earlier deadline
unresolved at 92 gates. Even at SS2600 the lower bound is −133.0 ps.

## Regenerate the records

Run these commands from `wave-eda`. Each `cmp` should exit silently.

```sh
python3 -B -m unittest discover -s surfing/bounds
mkdir -p build/surfing/bounds
python3 -B -m surfing.bounds.archive > build/surfing/bounds/results.json
python3 -B -m surfing.bounds.sensitivity > build/surfing/bounds/sensitivity.json
python3 -B -m surfing.bounds.reduced > build/surfing/bounds/reduced.json
python3 -B -m surfing.bounds.intervals > build/surfing/bounds/intervals.json
python3 -B -m surfing.bounds.controls > build/surfing/bounds/controls.json
python3 -B -m surfing.bounds.windows > build/surfing/bounds/windows.json
for name in results sensitivity reduced intervals controls windows; do
    cmp "build/surfing/bounds/$name.json" "surfing/bounds/$name.json"
done
```
