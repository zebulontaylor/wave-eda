# Compare launch replication and earlier capture

Run the [lowering pass](../lower/launch.py) from `wave-eda` with the sibling
`wave-array`, `wave-rv32` and `wave-physical` checkouts available. This example
keeps every result at the last level.

```sh
python3 -B -m surfing.lower frontend/dot4.json ../wave-array/rtl/dot4.sv \
    --mapper auto --scheduler auto --duplicate
python3 -B -m unittest surfing.lower.test_launch
python3 -B -m surfing.launch_study --check
```

The dot has 257 arithmetic and relay cells across 11 levels. The study
rebuilds 20 variants with Yosys, checks the settled results and compares
every graph digest, occupied area and energy estimate with
[the report](report.json). Omit `--check` to print a fresh report.
The pass leaves the original graph and registered interface unchanged.

## Choosing transmitter banks

Each logical input drives one to four physical pairs. A pair has two rails,
one for each possible value, and feeds one or two loads. Two adjacent pairs
of the same bit share a dual-output transmitter (`surf_tx2`), with a single
`surf_tx` for an odd tail. For example, six gate pins can use three pairs
driven by one dual and one single transmitter. Both transmitters see
the same held input and each has its own timing connection. A logical
input drives at most two physical transmitters.

After arithmetic selection, the pass collapses relay chains and compares
the original graph with up to six partitions. It tries two and four pairs
as limits, each with three ways to assign sinks.

1. Divide sinks evenly in pin order, using enough pairs to give each pair
   at most two direct loads when the limit allows.
2. Pack the most timing-constrained sinks first. In the reverse
   [relay schedule](../lower/SCHEDULE.md), a sink at age *a* needs
   2<sup>*a*</sup> slots in a binary distribution tree. The per-input capacity
   is the smallest power of two that can hold twice the largest demand and
   at least the total demand divided by the pair limit. Use the maximum
   capacity across inputs to minimize the number of copies at that depth.
3. Use each input's own capacity to expose additional independent trees.

The scheduler rebuilds the distribution trees for each distinct partition.
The pass excludes increases in depth. Its default score counts generated
cell sites, including transmitters, receivers, taps, branch and leaf
buffers and every timing spine. The study checks this count against
the [emitted LEF inventory](../../../wave-physical/surfing/compile/area.py).
The energy score is an [optional alternative](../energy/README.md).

The [graph validator](../lower/prove.py) checks levels, dense IDs, pin
polarity and load counts including receiver loads. For settled equivalence,
the pass follows every relay through its polarity swaps and replaces each
physical launch with its logical bit. It interns ordered gate expressions
across both graphs, then compares both the multiplicity of every expression
and the ordered outputs. Reconverging cones share expression IDs. The
arithmetic certificate or RTL miter also runs through the normal
[lowering pipeline](../lower/README.md).

## Cost of the same arithmetic graph

Each row shows the original automatic selection, strict `--duplicate`, then
`--duplicate --capture-lead 2`. The report also contains the one-level
alternative. Cell area includes the generated timing and interface cells.
It excludes placement whitespace, interconnect, external register banks
and their clock and drive costs.

| Region | Relays | Cell area (µm²) | Estimated pJ per launch |
| --- | ---: | ---: | ---: |
| Add 8 | 84 → 84 → 71 | 4,287 → 4,287 → 3,969 | 27.11 → 27.11 → 24.28 |
| Add 32 | 674 → 613 → 580 | 27,376 → 25,860 → 25,054 | 194.63 → 181.43 → 174.27 |
| Four-product dot | 151 → 73 → 58 | 13,050 → 11,341 → 10,978 | 81.25 → 65.99 → 62.78 |
| 2 × 2 tile | 696 → 292 → 232 | 51,990 → 45,364 → 43,912 | 337.80 → 263.97 → 251.12 |
| RV32 add/subtract region | 925 → 791 → 756 | 35,807 → 32,286 → 31,460 | 260.37 → 230.14 → 222.91 |

The tile uses 128 dual transmitters on 64 logical inputs. The RV32
region uses 64 singles and two dual transmitters. Its estimated relay
energy falls from 171.93 to 147.02 pJ with strict captures and to 140.52 pJ
with two levels of lead. The report's `relay_fj` includes the relay assist
devices. Family subtotals exclude nominal wire energy, which the full
`estimated_fj` includes. These are calibrated pre-route estimates at TT.

## Earlier receivers

`--capture-lead` removes only private relay tails at receiver inputs.
Each deletion replaces a relay load with a receiver load. The first
arithmetic level stays at level one and all gate inputs still come from
the previous level. On the two-level tile, 28 bits terminate at level 9,
four at 10 and eight at 11. This changes the common time available to read
a word and can introduce a hold failure. Settled equivalence cannot
establish a clock period. Check a shared guarded read on held-out data
and on the routed circuit. See the
[pre-route dot experiment](../../../wave-physical/surfing/compile_tx2/README.md).
