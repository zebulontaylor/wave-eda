# Replay a burst of surfing arithmetic

Run from `wave-eda` with Python 3.10+, Make and a C++17 compiler. The
[graphs](../../../wave-array/surfing/) and the
[measured cell tables](../../../wave-physical/surfing/fitted/) come from
the sibling checkouts.

```sh
(cd ../wave-array && python3 -B surfing/graph.py && python3 -B surfing/optimized.py)
make -C surfing/native
python3 -B -m surfing.native \
    --graph ../wave-array/build/surfing/optimized/fanout/tile.json \
    --cells ../wave-physical/surfing/fitted/tt.json \
    --timing ../wave-physical/surfing/pulses/fanout.json --profile tapered \
    --tx ../wave-physical/surfing/io/tapered.json \
    --output build/surfing/tile.json --trace build/surfing/tile_trace.json
```

Expect `10240/10240 words, 409600 bit checks PASS`. Each word supplies
two 32-bit input fields and returns four 10-bit dot products. The test
starts with 160 directed words, then generates 10,080 xorshift64 words
using the same seed as the routed tile bench. Repeated values still
produce a pulse on every rail pair. `--trace` runs a separate 16-word
burst from index 256 to avoid the alternating prefix. The trace stores
rising and falling times on the zero and one rails of each output in ps.

For concurrent builds pass `OUT=/absolute/build/path` to Make and set
`SURFING_NATIVE_DIR` to the same path for Python. The default shared
library goes under `build/surfing/`.

## Check the faster tile

Use the [1.15 µm timing tree](../../../wave-physical/surfing/pulses/)
and transmitters measured at the same period. At SS, select 2450 ps.

```sh
python3 -B -m surfing.native \
    --graph ../wave-array/build/surfing/optimized/fanout/tile.json \
    --cells ../wave-physical/surfing/fitted/ss.json \
    --timing ../wave-physical/surfing/pulses/fanout_ss_2450_1_15.json \
    --profile fanout/1.15 --tx ../wave-physical/surfing/io/ss2450.json \
    --output build/surfing/safe.json
```

For TT or FF, select the corresponding cell table and replace the
timing and transmitter filenames with `cadence.json` and
`accelerated.json`. Each of the following settings passes the
10,240-word simulation and a separate 324-word test. The margins
below are minima over the longer run in ps.

| Corner | Period | Enabling inputs overlap | Receiver width | Setup | Hold |
| --- | ---: | ---: | ---: | ---: | ---: |
| TT | 800 | 38.58 | 27.28 | 89.01 | 535.08 |
| FF | 550 | 20.26 | 9.82 | 146.41 | 280.81 |
| SS | 2450 | 99.30 | 42.30 | 223.54 | 1666.07 |

The 2300 ps SS trial first misses setup on launch 163 and reaches
−76.46 ps at its worst. At 2450 ps the extra 150 ps per period gives
the result about 300 ps more time to settle before its two-cycle sample.

The [wave overlap check](results/flight.json) compares the last input
rise of each new word with the first and last output rises and the
last output fall of its predecessor. At all three settings in the
table, every new word starts on all inputs before any previous output
bit rises, over 10,239 consecutive boundaries. The check counts
partial results and remaining pulse tails separately. It omits
overlap counts for rejected bursts.

## Reproduce a diagnostic

The [original 16-level tile](../../../wave-array/surfing/README.md)
passes all 10,240 TT words with isolated gate tables. The same circuit
and timing fail with [connected-load curves](results/fitted.json).
Run the following command to reproduce the first violation. It writes
a report and returns exit status 1.

```sh
python3 -B -m surfing.native \
    --graph ../wave-array/build/surfing/tile.json \
    --cells ../wave-physical/surfing/fitted/tt.json \
    --output build/surfing/original.json
```

At launch 162, the operands of node 1961 overlap for 44.625 ps against
a 54 ps requirement. The worst violation occurs at node 1960 on launch
9196. Each `witnesses` entry in the archive includes the packed words
around a failure, the selected operands, pin times and the predicted
output. A negative margin alone does not establish which analog pulse
would be lost. At the FF corner the [connected dot circuit](../../../wave-physical/surfing/tile/dot4_ff.json)
actually lost two pulses. The fitted model flags a width violation and
an overlap violation on the affected launches. The isolated model
accepts both. See the [measured comparison](../README.md#check-against-connected-transients).

At TT the first and worst dot-product warnings occur at node 474
on launches 104 and 3552. The [connected transistor test](../../../wave-physical/surfing/tile/witness/dot4_tt.json)
replays the two four-word windows. The active rail peaks at 0.874
and 0.604 V, below the 0.9 V crossing. The stored results are 505
and 504 instead of 249 and 248. The timing model flags insufficient
overlap in both windows and continues to emit ideal candidate bits.

## Interpret the receiver checks

[The solver](pulses.cpp) processes a complete stream on each wire,
freeing storage at its last consumer. Every gate retains the preceding
wave's operand falls, recovery deadline and output fall across period
boundaries. Its checks use the same
[transfer rules and timing limits](../README.md#interpret-a-failure)
as the Python model. The first four launches use measured timing pulses.
The remaining launches repeat the last measured waveform at the selected
spacing. Each level shares a representative timing leaf unless the
caller supplies per-node timestamps or static skew.

At each receiver sample, the solver counts arrivals that have settled
since the preceding sample and checks the most recent launch index.
`missing`, `extra` and `mixed` detect absent, duplicate and misindexed
arrivals. `wrong` compares a single arrival's rail with the arithmetic
bit for that slot. The one-cycle early control selected the wrong
launch index at all 409,600 tile samples per corner, even when bits
repeated.

A failed check rejects the burst. `first_failure.launch` is the lowest
offending launch index. A hold failure on launch `i` endangers capture
`i-1`, reported as `affected_capture`. The solver keeps propagating
candidate pulses after a violation to localize other hazards. The
`good` count records indices without a local violation. It cannot
establish the number of correct physical words. `latency_ps` measures
data arrival from the rise of source bit zero. The receiver uses the
root clock and the [measured TX/RX limits](../../../wave-physical/surfing/io/).

For [variation experiments](../variation/) call `surfing.native.replay`
with the [Python model's arguments](../README.md#interpret-a-failure).
`freeze(graph, cells, timing, inputs)` stores one reference phase per
gate and launch. Reuse it with `frozen=` on the same graph, tables and
words to fix the phase used for lookup. The solver still checks the
actual phase, operand skew, pulse widths and receiver times.

## Compare the archived experiments

Each long run checks 10,240 packed arithmetic results against the same
word stream for that input width. All timing entries below are periods
in ps, ordered TT, FF and SS.

| Report | Data model and graph | Timing |
| --- | --- | --- |
| [Isolated](results/bursts.json) | Five graphs, assist on and off, early tile capture | 1000 / 700 / 3000, original |
| [Connected](results/fitted.json) | Fitted dot and tile | 1000 / 700 / 3000, original |
| [Tapered](results/tapered.json) | Same graphs and fits | 1000 / 700 / 3000, 0.95 µm taper |
| [Shared transmitters](results/fanout.json) | 14-level fanout dot and tile | 850 / 600 / 2600, 0.95 µm taper |
| [Inverter sizes](results/widths.json) | Both graph families, same launch conditions as their tapered runs | 0.99, 1.05 and 1.15 µm tapers |
| [Shorter periods](results/cadence.json) | Fanout, fixed transmitter approximation | 800 / 550 / 2300, 1.15 µm taper |
| [Matched transmitters](results/accelerated.json) | Fanout, transmitters measured at each period | 800 / 550 / 2300, 1.15 µm taper |
| [Slower SS](results/ss2450.json) | Fanout, matched transmitter | 2450, 1.15 µm taper |
| [Receiver comparison](results/receivers.json) | 14-level tile, matched transmitters, original and `surf_rx_sense2` | 800 / 550 / 2450 and 850 / 600 / 2600, plus SS 2300 |
| [Fused parity](results/keeper.json) | Keeper-equipped XOR3, fixed transmitter approximation | 800 / 550 / 2300, 0.95 µm taper |
| [Faster fused parity](results/keeper115.json) | Keeper-equipped XOR3, period-matched transmitter | 800 / 550 / 2300, 1.15 µm taper |

The taper retains 0.8 µm NMOS in the first two inverter pairs and uses
the indicated width thereafter. The [fanout graphs](../../../wave-array/surfing/OPTIMIZED.md)
feed separately timed physical ports from each source bit. Input words
still contain 32 bits for the dot and 64 for the tile. Each replay uses
the midpoint of the measured launch-to-data delay and output width
ranges from its transmitter table. The size sweep and shorter-period
comparison hold transmitter characteristics fixed at the 0.95 µm
setting. The latter uses the 850/600/2600 ps transmitter table with
[800/550/2300 ps timing pulses](../../../wave-physical/surfing/pulses/cadence.json).

The [supplemental replay](results/transitions.json) uses
[324 words](../../../wave-array/surfing/transition.py) that present
every ordered pair of operand tuples at every cell. This checks the
timing guards on more transitions. The curves still omit internal
charge history. At FF the tapered 16-level tile passes this burst
but flags ten launch indices on the longer sequence. The matched
and fused reports include their own `transitions` entries.

### Check receiver sensitivity

Run `python3 -B -m surfing.native.receivers --output build/surfing/receivers.json`
to compare the [original](../../../wave-physical/surfing/io/results.json)
and [revised](../../../wave-physical/surfing/io/sense2.json) receiver
limits. The comparison holds data pulse arrival times and widths
fixed. Both envelopes pass both bursts at the faster settings in the
table above. The revised receiver accepts shorter pulses and takes
longer to settle. That reduces its minimum setup margins to 59.01,
116.41 and 23.54 ps at TT, FF and SS respectively. At 2300 ps SS,
every launch violates at least one check with the revised receiver.

At 850 / 600 / 2600 ps the revised setup margins increase to 159.03,
216.39 and 323.54 ps. The timing of adjacent waves also changes. At FF
600 ps each new word starts after some old bits have risen, while the
last old bit always rises at least 2.24 ps after launch.

The envelope check cannot detect a partial voltage swing. In the
[extracted FF 550 ps variation test](../../../wave-physical/surfing/io/witness.json),
the second pulse for `w1740_toggle` peaks below 63% of supply with either
receiver. The original samples `1x0` and the revised one samples the
intended `100`. Both fail the pulse-height check.

### Interpret the fused parity trials

Both fused reports combine the fitted gates with
[isolated keeper XOR3 curves](../../../wave-physical/surfing/fused/keeper/)
and a 12-tap timing tree. The 0.95 µm case borrows the 850/600/2600 ps
transmitter data. The 1.15 µm case uses the period-matched transmitter
from the 15-tap fanout test. Each report saves the prior and current
operand pulses at the least overlap in `limits` for local transistor
tests.

Use these trials to find hazards. At TT the 0.95 µm dot passes the
324-word replay by 2.93 ps of overlap, yet the [extracted keeper test](../../../wave-physical/surfing/fused/witness.json)
at that input pair peaks at only 0.776 V. With the 1.15 µm tree both
graphs pass TT and FF in the model and fail SS. See the
[local waveform tests](../../../wave-physical/surfing/fused/witness115.json)
for sensitivity to edge slope. The pulse model cannot predict the
history-dependent charge left in internal nodes.

## Rebuild the evidence

```sh
python3 -B -m unittest discover -s surfing/native
python3 -B -m surfing.native.archive --connected --output build/surfing/archive
diff -r surfing/native/results build/surfing/archive
```

The archive generator retains expected failures and omits wall times
so deterministic runs compare directly. A single-run summary reports
`pack_ms` for validation, allocation and loading the library, and
`solve_ms` for the native call. Neither includes formatting the report.
For the isolated runs, archive generation also compares all short-trace
outputs, pulse times, widths, launch IDs and minimum margins with the
[Python model](../model.py). The [lab checker](../../../wave-lab/reports/surfing/check/)
independently decodes the saved rail transitions.
