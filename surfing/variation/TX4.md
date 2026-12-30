# Stress the tile with four output pairs per transmitter

The [fanout graph](../../../wave-array/surfing/OPTIMIZED.md) removes
the copy buffers before the first products. Each of 64 transmitters now
drives four true/false pairs. A launch pin and its delay factor apply
to all four pairs, including the four output inverters. The model
cannot distinguish mismatch between those inverters. All other gates
use the [connected-load curves](../../../wave-physical/surfing/fitted/)
and the [same fields](README.md#delay-fields-and-timing-assumptions)
as the 1,936-cell tile. One spine drives each dot. The first two
inverter pairs in each spine stay at 0.80 µm.

Every triple below lists TT / FF / SS. A signed pass requires all
launches in that field to pass every check. The ten cases are the
positive and negative 5% common, differential, x, y and split fields.
The independent columns count passes in 32 static Gaussian draws at 5%
standard deviation. A second [324-word stream](../../../wave-array/surfing/transition.py)
exercises adjacent operand tuples at the data cells. That coverage
does not exhaust multi-cycle histories or relative arrival times.

## Confirm the 1.15 µm design

For the final comparison, the [transmitter characterization](../../../wave-physical/surfing/io/fixed.json)
and the [spine measurements](../../../wave-physical/surfing/pulses/widths.json)
both use 1.15 µm after the launch shaper. The periods are 850 / 600 /
2600 ps. Each run samples on the unshifted second rising clock edge
after launch. Only the receiver envelope changes between `original`
and `sense2`. The analysis assumes the period has been selected for
the corner before launch.

Both receivers pass all 10,000 nominal launches at each corner. The
[matched results](fixed.json) give the same signed counts on those
10,000 words, the 324 transition words and a separate confirmation
stream. All signed phase lookups stay within the characterized range
over 10,000 launches. The table gives setup margins for `sense2` in ps.
The independent columns show original → revised passes out of 32.

| Corner | Period in ps | Nominal setup | Worst signed setup | Signed passes out of 10 | Independent | Confirmation |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TT | 850 | 159.02 | 80.67 | 10 | 30 → 32 | 27 → 29 |
| FF | 600 | 216.39 | 166.28 | 9 | 21 → 31 | 27 → 28 |
| SS | 2600 | 323.54 | 80.93 | 9 | 0 → 23 | 1 → 17 |

At FF the slower timing and faster data lose overlap on launch 162.
At SS the opposite shift first fails on the same launch. The worst
shortfalls are 8.27 and 99.19 ps over the two bursts. At TT the
minimum overlap is 5.21 ps. Changing the sample phase cannot repair
these internal failures. On the first 512 words with `sense2`, all
ten fields pass at 1%, 2% and 3% in each corner. These discrete tests
leave arbitrary combinations of delay changes unchecked.

The confirmation stream contains 512 new pseudo-random words beginning
at `0x243f6a8885a308d3`. The checks exclude any word from the native
benchmark, transition stream or earlier holdout. Its 32 mismatch
draws use seeds 9485 through 9516. Every failing confirmation draw
with `sense2` first misses internal overlap. These finite samples
cannot establish fabrication yield.

Grounding the assist fails the nominal 512-word test at all three
corners. Holding each gate's lookup phase at its unperturbed value
for each word gives 27 / 24 / 25 independent passes with `sense2`
on the initial draws. Recomputing the phase increases the counts at
TT and FF and lowers the count at SS.

The separate `hypothetical` rows model the [pulse extension targets](../bounds/archive.py)
for buffers and XORs. They scale width by 1.30 / 1.20 / 1.45, hold
the rising edge fixed and add the largest modeled extension per
transfer row to the required recovery time. They retain the receiver
and input limits. Actual transistor resizing can also change rise,
load, slew and reset behavior. This sensitivity test passes all ten
signed fields and all 32 initial draws on 512 words in every corner.

## Compare fixed inverter widths

The [width sweep](sizing.json) holds periods at 1000 / 700 / 3000 ps
on the regular tile and 850 / 600 / 2600 ps on the smaller tile.
All results here use 512 words except the 324-word column. Every row
uses two-cycle capture at zero offset. The smaller tile uses the same
[transmitter measurements](../../../wave-physical/surfing/io/tapered.json)
at every sizing point. Delay and width are the midpoints of the measured
ranges at these periods with 0.95 µm timing inverters. The tap and tree
edges change with each [measured chain](../../../wave-physical/surfing/pulses/widths.json).

| Tile | Later inverter width | Signed passes out of 10 | Signed passes on 324 words | Independent passes out of 32 |
| --- | ---: | --- | --- | --- |
| Regular | 0.95 µm | 9 / 6 / 9 | 9 / 7 / 9 | 5 / 0 / 0 |
| Regular | 0.99 µm | 9 / 7 / 9 | 9 / 9 / 9 | 12 / 0 / 0 |
| Regular | 1.05 µm | 9 / 9 / 10 | 9 / 9 / 10 | 23 / 7 / 0 |
| Regular | 1.15 µm | 10 / 9 / 9 | 10 / 9 / 10 | 27 / 21 / 0 |
| Four pairs | 0.95 µm | 9 / 8 / 9 | 9 / 9 / 9 | 20 / 0 / 1 |
| Four pairs | 0.99 µm | 9 / 9 / 9 | 9 / 9 / 10 | 26 / 3 / 1 |
| Four pairs | 1.05 µm | 9 / 9 / 10 | 9 / 9 / 10 | 29 / 15 / 1 |
| Four pairs | 1.15 µm | 10 / 9 / 9 | 10 / 9 / 9 | 30 / 21 / 0 |

For the [additional tapers](tapers.json), the timing sources run at
800 / 550 / 2450 ps with the previous transmitter table. At 1.35 µm
the 512-word signed counts are 10 / 10 / 2. At SS even the nominal
stream misses overlap. A narrower choice of 1.25 µm at FF gives 10
signed passes and 27 independent passes there. Different inverter
widths describe different hardware.

## Inspect the longer streams

The [10,000-word comparison](cadence.json) pairs the original 0.95 µm
chain at 850 / 600 / 2600 ps with its matching transmitters under
`matched`. The `long` entries use the
[1.15 µm chain](../../../wave-physical/surfing/pulses/cadence.json)
at 800 / 550 / 2300 ps and reuse the previous transmitter table.
This changes both inverter size and launch interval. In both cases
the receiver uses the original width, gap and settling requirements.

The original configuration passes 9 / 8 / 9 signed fields. Its
negative differential case, with timing 5% slower and data 5% faster,
misses overlap in every corner. The FF positive x gradient also fails.
The shorter clock with reused transmitter timing gives 10 / 9 / 1.
At SS the first nominal setup failure occurs on launch 163 with a
worst deficit of 76.55 ps over the burst. At TT the smallest setup
margin in the signed tests is only 12.16 ps.

## Match the transmitter to the faster clock

The [matched run](accelerated.json) replaces the launch-to-data delay
and data width with [measurements at the shorter periods](../../../wave-physical/surfing/io/accelerated.json)
and 1.15 µm timing inverters. The phase lookup stays within its measured
range for every gate in every 10,000-word field. All three test streams
give the same counts of complete signed passes.

| Corner | Period in ps | Nominal launches without flags out of 10,000 | Nominal setup in ps | Signed passes out of 10 | Independent passes out of 32 | Frozen lookup passes out of 32 | Holdout passes out of 32 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| TT | 800 | 10,000 | 89.01 | 10 | 30 | 25 | 29 |
| FF | 550 | 10,000 | 146.41 | 9 | 21 | 14 | 27 |
| SS | 2300 | 6,375 | −76.46 | 1 | 0 | 0 | 0 |

At TT, slowing timing by 5% and speeding up data by 5% leaves
5.21 ps of overlap. The same field at FF misses overlap by 8.24 ps.
At SS the nominal stream fails setup on launch 163. Counts after
the first failure describe model flags only. Grounding the assist
fails the 512-word nominal test at every corner.

The frozen lookup holds the phase argument at the nominal value of
each gate and launch. It uses the same 512 inputs and mismatch draws as
the preceding column. The holdout instead uses 512 distinct words from
xorshift64 starting at `0x7f4a7c159e3779b9`, without a directed prefix.
They are disjoint from the original 10,240-word native benchmark and the
324-word stream. Holdout draws use seeds 9453 through 9484, continuing
after the first 32. The counts measure only these finite samples.

### Account for sample uncertainty

The [phase check](windows.json) uses each full stream's worst setup
and hold margins. A shift is allowed only if all internal and pulse
checks pass and the entire sample uncertainty range fits. The clock
period stays fixed. With zero offset and ±20 ps sample uncertainty, TT
passes seven signed cases. With ±40 ps it passes five. Delaying every
sample by 100 ps restores all ten TT cases even at ±40 ps. The FF
overlap failure remains. This calculation assumes a controllable
sampling edge and excludes any hardware cost for producing it.

### Give the SS receiver more time

At [2450 ps](ss2450.json) both the
[spine](../../../wave-physical/surfing/pulses/fanout_ss_2450_1_15.json)
and the [transmitters](../../../wave-physical/surfing/io/ss2450.json)
have matching measurements. With the original receiver, 10,000 nominal
launches pass and leave 223.54 ps of setup time. Six signed fields pass.
The first setup violation in the 5% common slowdown and negative split
occurs on launch 3903, and in the positive split on launch 6787.
This is why the 512-launch prefix alone can overstate timing margin.

The [alternate receiver](../../../wave-physical/surfing/io/APERTURE.md)
accepts 350 ps pulses at SS but needs a 1200 ps gap and 900 ps to
settle. Changing only its timing requirements leaves 23.54 ps nominal
setup margin and four signed passes at 2450 ps. In the separate
512-word test with a fixed +300 ps sample offset, each receiver passes
nine signed cases. Independent passes improve from 0 to 23 using the
alternate receiver. The transfer model preserves the upstream pulses
when changing the receiver. A physical change in receiver loading
requires a connected-circuit check.

### Isolate the receiver effect at the longer periods

The [receiver comparison](sense2.json) restores 850 / 600 / 2600 ps
at 1.15 µm. It keeps the same transmitter table as the width sweep.
Both receivers pass all three nominal streams and 10 / 9 / 9 signed
cases over 10,000 launches. Every signed run stays in the measured phase
range. The minimum setup margins with `surf_rx_sense2` are 80.67 /
166.28 / 80.85 ps. The remaining failures are internal overlaps.

The alternate receiver increases independent passes from 30 / 21 / 0
to 32 / 31 / 23 over 512 words. Its [measured limits](../../../wave-physical/surfing/io/sense2.json)
assume 6 fF on the stored output. At 9 fF with slower input edges,
the longest measured TT settlement takes 251.87 ps, exceeding the
250 ps limit used here.

### Reproduce individual failures

The [terminal traces](witness.json) give the two SS terminal gates
that first fail in the held-out differential and common cases, plus
the FF terminal XOR. Input and output rises are relative to that
launch's `root_ps`. Widths use crossings at half supply. Bit zero
means the complementary rail is high. A frame contains the measured
nominal assist width and its static estimate under the selected timing
field. The phase lookup still uses a fixed assist shape. The
[Python replay](../model.py) includes adjacent launches around each
target. The checks tie the target nodes and input words to the first
failures in the full native stream. The [terminal circuit
test](../../../wave-physical/surfing/io/LOADED.md) drives a physical
gate and receiver from these model inputs.

At FF, the [extracted XOR replay](../../../wave-physical/surfing/io/witness.json)
reaches only 62.80% of supply on the target pulse with the original
receiver and 62.23% with the alternate receiver. The three static
samples still read `000`, the expected word sequence. The SS XOR
produces valid pulses despite the overlap flag. In these checks the
arrival times and pulse shapes change at the gate inputs. The local
transistors retain their corner parameters. The event study also
scales the final gate and receiver, so the two experiments test
different sources of failure.

A [second transistor test](../../../wave-physical/surfing/io/local.json)
raises threshold magnitudes by 25 mV in the extracted gate and
receiver. In the SS buffer case, changing the preceding input to
force a high-to-low transition gives `xx0` with the original receiver
and the expected `100` with the alternate receiver. The `x` entries
mean the sampled voltage was between valid bands. A threshold shift
in mV and a synthetic delay factor in percent have different units
and no assumed conversion.

## Reproduce

From `wave-eda`, build the [native solver](../native/README.md) and run
the following commands. These studies reuse saved measurements and
the sibling arithmetic graphs.

```sh
make -C surfing/native
for test in sizing tapers cadence accelerated windows witness sense2 fixed
do
    python3 -B -m "surfing.variation.$test" > "build/surfing/$test.json"
    cmp "build/surfing/$test.json" "surfing/variation/$test.json"
done
python3 -B -m surfing.variation.sense2 --ss2450 > build/surfing/ss2450.json
cmp build/surfing/ss2450.json surfing/variation/ss2450.json
```

The `windows` command reads the saved `cadence.json` and `accelerated.json`.
The `cadence`, `accelerated`, `tapers`, `sense2` and `fixed` commands optionally
accept `--gpu` with NumPy and the [CUDA solver](../gpu/README.md).
The archived sweeps used that path for the long streams and selected
short batches. Each accelerated signed batch set checks its negative
5% differential result against a separate CPU run. GPU processing
keeps every launch in the same stream together.
