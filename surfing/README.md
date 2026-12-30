# Check pulse timing on an arithmetic graph

Use [the Python model](model.py) to inspect when a pulse reaches each gate,
which two inputs enable a majority, and which launch a receiver would
sample. The [graphs](../../wave-array/surfing/README.md) include a full
adder, a two-bit adder and multiplier, a four-product dot and the 2×2
tile. Each tile launch carries 64 input bits and produces four ten-bit
results. The timing estimates use SKY130 transient measurements. Check
predictions against [connected circuits](../../wave-physical/surfing/tile/)
before changing a design.

Run from `wave-eda` with Python 3.10+ and the sibling `wave-array` and
`wave-physical` checkouts.

```sh
python3 -B -m unittest surfing.test_model
python3 -B -m surfing.model --graph tile --corner tt --launches 64
python3 -B -m surfing.model --graph add2 --launches 3 --trace
```

The tile command should pass 64 launches with the isolated tables.
The short trace includes each node's selected bit, rise and width in ps.
`sampled_ids` lists the launch number seen at each output, starting at
zero. Exit 1 means a timing or arithmetic check failed. Exit 2 means the
inputs could not be modeled. For longer streams, use the
[native runner](native/README.md). For independent or correlated timing
shifts use the [variation experiments](variation/README.md).

## Schedule a burst

[The schedule](operating.py) starts at one root clock and uses the
[loaded chain](../../wave-physical/surfing/pulses/README.md) with one
representative timing pin per level. Tap zero goes to the transmitters.
Taps 1 through 16 assist successive levels of the tile. The dot uses 15
logic taps. The measured tree has 64 load slots per tap. This abstraction
assigns identical timing to all spines. The first four launches use the
actual measured times and widths. Later launches repeat the fourth
waveform at integer periods.

| Corner | Supply and temperature | Period | Launch rate | Tile sample after launch |
| --- | --- | ---: | ---: | ---: |
| TT | 1.80 V, 25 °C | 1000 ps | 1.000 GHz | 2000 ps |
| FF | 1.95 V, −40 °C | 700 ps | 1.429 GHz | 1400 ps |
| SS | 1.40 V, −40 °C | 3000 ps | 0.333 GHz | 6000 ps |

These are test schedules. The [transmitter and receiver
bounds](../../wave-physical/surfing/io/README.md) assume a held source
bit, a fixed TX delay and width, and a static latch at the output. They
exclude source register timing and any downstream sampler requirements.
The dot and tile sample at the root two periods after launch. The smaller
graphs use one period. `--cycles` and `--phase-ps` move the read.
`--period-ps` changes spacing while preserving measured insertions and
widths. It cannot establish whether the analog chain works at a new rate.

* The default `--profile short` uses a short launch pulse and 0.8 µm NMOS
  delay inverters. `--profile tapered` keeps the first two inverter pairs
  and uses 0.95 µm thereafter. `--profile faster` uses 0.95 µm throughout.
  Its representative TX pulse fell below 90% of supply at TT and FF,
  so those schedules reject the source before replay. `--profile repair`
  keeps the first two pairs and uses 1.15 µm thereafter on the
  [regular 17-tap chain](../../wave-physical/surfing/pulses/widths.json).
* `--tables cells` uses [isolated gates](../../wave-physical/surfing/cells/README.md)
  with 6 or 11 fF output loads. `--tables fitted` uses
  [connected buffer loads](../../wave-physical/surfing/fitted/README.md)
  and a clipped correction for early inputs. Both use the fanout-one
  row for a terminal. `--off` disables logic assist while retaining the
  same launch and sample timing.

## Interpret a failure

A bit travels as one pulse on either the true or false rail. The model
selects the conducting branch from this launch's values. XOR and AND
require both inputs. A majority uses the first two agreeing rises.
For each gate, the last required rise triggers evaluation. Its time
minus the intended assist rise gives the phase. Delay and width use
linear interpolation with one curve per operation, pattern and load.
Outside the measured phase span the model uses the disabled-assist
response and increments `outside_table`. A large count means predictions
depend heavily on that approximation.

* `overlap` subtracts the tested minimum from the time that the enabling
  operands are high together. `input_width` checks every input against
  the contiguous passing sweep. Both limits come from isolated gates.
* `separation` compares the first new operand rise with the last old
  operand fall. `recovery` compares the trigger with the previous
  pattern's reset deadline. `output_gap` requires the output to fall
  before its next rise.
* `phase` requires a trigger to lie strictly closer to its own assist
  than either adjacent assist. The first and last comparisons assume a
  period beyond the burst. The [transistor checker](../../wave-physical/surfing/tile/measure.py)
  separately tests the *output rise* against half a period on either
  side of its leaf. A gate can pass one check and fail the other because
  the output follows the trigger by the gate delay.
* `rx_width` and `rx_gap` use the receiver's pulse limits. Setup uses the
  latest settled time and hold uses the next wave's earliest contamination.
  The latest settled pulse at each read must have the intended index,
  even when consecutive words match.

A failed guard rejects the burst. The solver keeps propagating candidate
pulses to locate other hazards. Their values, launch indices and `good`
counts after a violation are diagnostic. They cannot establish whether
the physical gate fires, skips a pulse or resets twice. The lookup checks
pulse widths and spacing but does not solve for changes in slew, assist
height, width-dependent drive, charge sharing or rail coupling.

For custom inputs call `replay(graph, cells, timing, inputs, ...)`.
`inputs` holds one dictionary per launch with packed `word`, `rise_ps` and
`width_ps`. Times can be scalar or one per physical input. Use `expected`
for a graph without a built-in arithmetic reference. `timing` has
`corner`, `period_ps` and `pulses`. Each pulse gives `rise_ps` and
`width_ps` in logic level order. With `per_node=True` they index every
graph ID, including the transmitter placeholders. The optional `scale`
multiplies gate delay, width, recovery and acceptance limits. `skew`
shifts assist arrival in ps. Supply one value or a vector in graph ID
order. `receiver` adds sample checks and requires `capture_ps` for the
first read plus the four [RX limits](../../wave-physical/surfing/io/results.json).

## Check against connected transients

Run `python3 -B -m surfing.compare --connected --project` for the isolated
tables. Append `--tables cells --tables fitted` to include both models.
The [comparison](results/comparison.json) preserves stimulus, chain,
boundary and cell file hashes. A command without `--connected` uses the
six [adder bursts](../../wave-physical/surfing/arithmetic/README.md).
Each includes all 16 input combinations at one corner, with zero or
seven buffer levels inserted.

For a passing transient, [the comparator](compare.py) merges the two
rails of each bit, checks the exact packed input and result of every
launch and measures prediction minus observation in ps. It uses recorded
data arrivals and one actual timing pin per level. `stages` lists the
trigger-minus-assist interval and root-to-output interval at each level.
The physical intervals include all timing pins. `worst_signed_ps` retains
the sign at the largest absolute error. `projected` starts from the root
clock with the separate timing-chain and TX measurements. It can differ
from a replay driven by actual data and assist arrivals. When
`spacing_changed` is true, the projection uses the listed
`measured_period_ps` as its source and changes only the spacing.

The largest absolute output rise errors retain their signs below.
Each pair gives the isolated and fitted predictions relative to SPICE
in ps, using the measured inputs and timing leaf. All 288 adder output
pulses matched their expected rails. The dot results illustrate why
smaller adder errors do not ensure an accurate longer path.

| Circuit | TT | FF | SS |
| --- | ---: | ---: | ---: |
| Three-level adder | +15.5 / −10.6 | +10.5 / −8.2 | +64.1 / +30.2 |
| Ten-level adder | +17.4 / −13.7 | +14.0 / −10.8 | +65.7 / −28.2 |
| Original dot | +69.4 / −71.8 | Missed pulses | +139.4 / −153.3 |

The [FF dot](../../wave-physical/surfing/tile/dot4_ff.json) illustrates why
a positive modeled margin needs a circuit check. Output bit 8 emitted
one low-rail pulse and one high-rail pulse over four launches. The stored
words were 0, 644, 333 and 411 instead of 0, 900, 333 and 155.
[The reader](compare.py) counts rises between successive reads and
decodes the stored latch at half supply. `read_issues` identifies the
missing slots at 2300 and 3700 ps. It retains the rejection and skips
timing-error statistics that would require the missing pulse times.

| FF output XOR, node 474 | Launch 0 | Launch 1 | Launch 2 | Launch 3 |
| --- | ---: | ---: | ---: | ---: |
| SPICE input overlap (ps) | 70.384 | 35.273 | 57.202 | 19.106 |
| Isolated prediction (ps) | 94.280 | 87.470 | 85.273 | 70.756 |
| Connected-load prediction (ps) | 80.733 | 67.763 | 66.774 | 35.818 |

Both tables require 36 ps. The isolated projection accepts the burst.
The fitted projection rejects launch 1 through its 79.878 ps output
width against an 80 ps limit and launch 3 through its overlap check.
It still overestimates both failing overlaps. The correspondence of
failed slots does not make these small margins accurate.
The [gate-level diagnosis](../../wave-physical/surfing/fitted/README.md#diagnose-a-missing-dot-product-bit)
separates timing-leaf errors from data-path loading and operand skew.

[The repaired FF dot](../../wave-physical/surfing/tile/repair/dot4_ff.json)
repeats the four inputs at the same 700 ps period with the 1.15 µm
profile. All 40 bit pulses arrived and the latch stored 0, 900, 333
and 155. The fitted root-clock projection also passed. Its largest
signed rise error was −20.02 ps. The shortest measured output pulse
was 89.668 ps. The physical word was stable at least 416.5 ps before
capture and 203.5 ps after it. The latter excludes the final drain,
where there is no following word. Some previous pulses were high when
new operands arrived, but all prior output rises had already occurred.

The [0.95 µm taper](../../wave-physical/surfing/tile/tapered/dot4_ff.json)
used six FF words at 700 ps. The latch held 0, 900, 123, 552, 471 and
471 at the scheduled reads, with at least 380.5 ps before each read
and 205.5 ps after it. Both models identified all 60 launch indices,
including the repeated final word. The fitted root-clock prediction
had a 10.94 ps mean absolute rise error and a −32.87 ps worst error.

[Two TT stress windows](../../wave-physical/surfing/tile/witness/dot4_tt.json)
also lost bit 8 on the original chain. These were chosen from the
fitted model's first and worst warnings, so they test predicted
failures rather than estimate a failure rate. At burst slots 2 and 6
the XOR received 44.886 and 39.930 ps of overlap against a 54 ps
requirement. The fitted projection flagged both slots at 48.611 and
23.048 ps. The isolated projection accepted both.

## Compare assist settings

[The directed experiment](directed.py) checks all 1,596 dot and 6,640
tile combinations of gate ID and input values. It replays the same
[20 dot and 29 tile words](../../wave-array/surfing/patterns.py) with
assist on and off. Each run verifies coverage in its own trace. This
covers every per-cell pattern, with only a sample of the possible
transitions between patterns. Reproduce the [results](results/directed.json)
from `wave-eda`.

```sh
python3 -B -m surfing.directed --tables cells --tables fitted \
    --profile short --profile tapered
```

The original chain with isolated loads passed all 29 tile words at each
corner. Disabling assist made the worst operand overlap margin negative
at all three corners. The table shows words without a local violation and
the minimum operand overlap margin in ps for the same assisted tile.

| Corner | Isolated, original chain | Fitted, original chain | Fitted, tapered chain |
| --- | ---: | ---: | ---: |
| TT | 29, +40.18 | 21, −17.46 | 29, +20.06 |
| FF | 29, +18.38 | 9, −25.19 | 29, +2.73 |
| SS | 29, +204.01 | 29, +80.98 | 29, +100.66 |

The fitted tapered cases stayed inside the sampled phase range and
matched all 1,160 output launch indices per corner. At FF the 2.73 ps
overlap margin is smaller than the tap-to-output prediction errors.
In a [longer burst](native/results/tapered.json) ten of 10,240 FF words
violated overlap. A few passing launches are insufficient to set a
production rate.

## Separate pulse delivery from arithmetic timing

[The pin audit](proxy.py) uses the TT
[clock-only extraction](../../wave-physical/surfing/tree/README.md)
with two root edges. It verifies all 68 taps and 2,000 receiving pins for
pulse count, causal order, low time at half supply and 90% peak. Only
a clean source can drive a replay. The [results](results/proxy.json) retain pin-level
failure reasons. For a valid source, `replay` uses isolated data loads
and `fitted` uses connected-load curves. Both try two- and three-period
capture on zero followed by all ones. `extended` repeats the last
measured timing row through the 29-word directed stream at two-period
capture.

```sh
python3 -B -m surfing.proxy --directed \
    ../wave-physical/surfing/tree/grouped.json \
    ../wave-physical/surfing/tree/spines.json \
    ../wave-physical/surfing/tree/spines_boost.json \
    ../wave-physical/surfing/tree/spines_boost65.json \
    ../wave-physical/surfing/tree/spines_boost65_layout.json \
    ../wave-physical/surfing/tree/spines_boost65_double.json \
    ../wave-physical/surfing/tree/spines_boost65_layout_double.json
```

| Timing route | Invalid pins | Fitted phase warnings on two launches | Fitted minimum overlap on 29 words |
| --- | ---: | ---: | ---: |
| `grouped` | 0 | 927 | −81.18 ps |
| `spines` | 72 | No replay | No replay |
| `spines_boost` | 0 | 6 | −73.69 ps |
| `spines_boost65` | 0 | 0 | −44.72 ps |
| `spines_boost65_layout` | 0 | 131 | −77.03 ps |
| `spines_boost65_double` | 245 | No replay | No replay |
| `spines_boost65_layout_double` | 91 | No replay | No replay |

The fixed spine placement lost both pulses at 32 transmitter pins and
produced peaks below 90% of supply on 40 other pins. Driver sizing
restored delivery. The `spines_boost65` version clears the phase guard
but still has an operand overlap hazard. Including the timing cells'
layout parasitics on the same wires moves final assists from
1732–1833 ps to 2012–2138 ps after launch. This replay combines
extracted timing edges with nominal data loads and fixed TX pulse
shapes. It cannot validate a routed arithmetic circuit or account for
contention when two waves interact.

## Set a timing target

The [advance sweep](advance.py) asks how much earlier the assists would
have to arrive if the pulse shapes stayed unchanged. It starts from
`spines_boost65` with schematic timing cells. Keep the transmitter and
the first two hops fixed. For each later level, shorten that hop by a
common amount unless this would make the assist arrive before or at
one of its predecessors. A 17.35 ps gap between pins `f1136` and
`f1308` keeps hop 6 unchanged in the 20 and 24 ps trials.

From `wave-eda`, run `make -C surfing/native` then
`python3 -B -m surfing.advance` to repeat the [sweep](results/advance.json).
The longer burst repeats the last measured pulse insertion and width
after two launches. It uses the same 10,240 words as the native replay.

| Advance per eligible hop | Final advance | Fitted words without a violation | Fitted worst overlap |
| ---: | ---: | ---: | ---: |
| 0 ps | 0 ps | 2,732 | −77.73 ps |
| 14 ps | 196 ps | 9,902 | −34.66 ps |
| 16 ps | 224 ps | 10,175 | −19.62 ps |
| 20 ps | 260 ps | 10,237 | −4.23 ps |
| 24 ps | 312 ps | 10,240 | +17.62 ps |

Both data models passed at 24 ps with every trigger inside the sampled
phase range. This is a **hypothetical timing target**. In the circuit,
changing drive strength also changes pulse width and height. Doubling
spine drive in [the schematic trial](../../wave-physical/surfing/tree/spines_boost65_double.json)
left 245 receiving pins and six taps below 90% of supply. A circuit
targeting earlier arrival needs enough delay in each local shaper to
retain pulse width.

## Replay the stretched pulses

The [pulse-width repair](../../wave-physical/surfing/tree/spines_boost65_double_stretch.json)
added two inverters to delay each logic shaper's falling edge. All
pins then reached 90% of supply. To replay the [measured timings](results/stretch.json)
without shifting any tap, run from `wave-eda` after building the native solver.

```sh
python3 -B -m surfing.advance --unshifted \
    ../wave-physical/surfing/tree/spines_boost65_double_stretch.json
```

With the last measured timing row repeated after launch two, both
models passed all 409,600 output checks at a 1 ns period. The smallest
overlap margins were 34.68 ps for isolated data loads and 14.44 ps
for fitted loads. All phases stayed inside the sampled curves.

The extracted timing wires still gave 12 negative hops. In one case
`f1308` rose 15.512 ps before its predecessor `f1136`. The data model
checks each trigger against its own pin, so these inversions remain
visible in `negative_hops` without automatically rejecting the burst.
Assist widths span 229–325 ps against the TT table's 244 ps stimulus.
The source uses schematic timing cells.

Repeat with `spines_boost65_layout_double_stretch.json` for
[the same network with extracted timing cells](results/stretch_layout.json).
All timing pins passed the source audit. Only 5,141 of 10,240 launches
cleared the fitted data model. Its 7,605 overlap warnings reached
−48.89 ps despite positive phase and receiver setup margins. The
isolated model flagged three launches. Both models still use nominal
data loads, so this comparison identifies sensitivity to timing-cell
parasitics without predicting the error rate of a routed tile.
