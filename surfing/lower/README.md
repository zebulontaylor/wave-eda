# Compile a registered region to a pulse graph

Start with the [registered SystemVerilog contract](../../frontend/README.md).
The [eight-bit adder](add8.sv) and its [port manifest](add8.json) are a
standalone example. From `wave-eda` with Python 3.10+ and Yosys on PATH, run

```sh
python3 -B -m surfing.lower surfing/lower/add8.json surfing/lower/add8.sv \
  --mapper auto --scheduler auto --out build/surf_lower/add8 \
  --emit-rtl build/surf_lower/add8/check.sv
```

A successful run prints the proof method, pulse depth and data cell counts.
The output directory contains `add8_wave.json`, the selection report
`reports/add8_wave.json` and a verification miter in `check.sv`. The miter
instantiates the original RTL and models settled dual-rail values. Use
[graph-derived vectors](../vectors/README.md) to exercise new regions and
the [SKY130 flow](../../../wave-physical/surfing/compile/README.md) to
evaluate pulse timing.

To compare proved graphs under area, energy and depth limits, see
[offline exploration](EXPLORATION.md). The lab driver's `--explore`
option promotes a bounded shortlist to physical evaluation.

## Choose a mapping

The frontend checks the launch and capture registers, clock and internal
combinational cone before mapping. Use `--merge` for identical launch
registers that the region checker can merge. Pass every RTL dependency
after the manifest, including submodules. For example, from `wave-eda` run

```sh
python3 -B -m surfing.lower frontend/tiled.json \
  ../wave-array/rtl/dot4.sv ../wave-array/rtl/tiled.sv \
  --mapper auto --scheduler auto --out build/surf_lower/tile
```

| Mapper | Candidate logic |
| --- | --- |
| `generic` (default) | Mapped Yosys gates, including majority recognition, AND, XOR, multiplexers and polarity swaps |
| `arithmetic` | [Word-level sums and products](ARITHMETIC.md) reduced with half and full adders |
| `prefix` | Two-bit carry groups joined by a Brent–Kung tree for sums, differences and bitwise-masked operands |
| `increment` | [Carry-increment adder](#carry-increment-adders) with local partial sums and a prefix tree |
| `prefix_product` | [Dadda reduction](prefix_product.py) of unsigned partial products to two rows, then a prefix sum |
| `linear` | [Affine maps](LINEAR.md) with independent or shared two- and three-input parity trees |
| `linear_grouped` | Both linear options plus [local parity sharing](LINEAR.md#compare-the-networks) across groups of adjacent input bits |
| `auto` | Generic with alternative parity and carry rewrites, arithmetic and prefix candidates |

The generic mapper implements NOT by swapping rails. OR uses AND on swapped
operands with the result swapped. A tied zero or one on a multiplexer arm
can remove a product or leave the select pulse. Residual constants without
a pulsed source, unsupported gate types and unused launch bits stop export.
A mapper that requires a narrower word-level subset reports unsupported
structures during automatic selection. Requesting it explicitly makes the
same condition an error.

`--scheduler balanced` builds binary fanout trees and aligns early inputs.
`--optimize` compares the generic parity and carry alternatives and shares
alignment relays in this scheduler. `--scheduler relay` runs the
[depth and relay search](SCHEDULE.md). `--scheduler auto` compares both.
Automatic mapping enables the generic rewrites and sharing regardless of
`--optimize`.

The default score is node count followed by depth. If either choice is
automatic, the compiler prefers the sibling SKY130 inventory when available.
Use an explicit score to keep the ranking independent of checkout discovery.

| Score | Ranked quantities, in order |
| --- | --- |
| `cells` | Data cells including relays, depth |
| `area` | SKY130 cell footprint including launch, receiver and timing cells, depth, data cells |
| `timing` | [Estimated typical-corner](../transfer/compiled/README.md) maximum occupied interval, output latency in ps, pair count |
| `energy` | [Estimated fJ per launch](../energy/README.md) with Folded arithmetic, depth, data cells |
| `weak-energy` | The same ranking using the [Weak library](../energy/README.md#weak-arithmetic) |

Both energy scores include packed parity as a candidate with automatic mapping.

The area estimate excludes routing and placement whitespace. The timing and
energy models guide selection before electrical tests. Ties use generation
order. Automatic runs write a report by default. Use `--report FILE` for
any mapping. The report lists candidate costs, unsupported reasons, selected
key, proof and graph digest. The digest uses SHA-256 of compact JSON with
sorted keys. Only the selected candidate proceeds to proof. A failed proof
stops export and records the rejection in the requested report.

### Registered copies

For a registered sum such as `x + (y << 1) + (z << 2)`, synthesis can wire
the low bit of the launch register for `x` directly to the low capture bit.
Pass `--allow-bypass` to the [block driver](../../../wave-lab/examples/surf_block/README.md#search-from-rtl)
or `surfing.lower` to schedule these bits through pulse relays. The Python
entry point accepts `compile_region(..., allow_bypass=True)`.

The scheduler inserts one `sbuf` per level up to the receiver, including
at least one when early capture is enabled. Each `bypasses` entry in the
selection report gives the capture label, launch label, physical input
ID and ordered relay IDs. The compiler checks the chain and its polarity
after any transmitter duplication and includes these bits in the proof.
The option still requires two register banks and at least one output
with combinational logic. Raw input paths and intermediate state fail.

### Launch and receiver options

`--duplicate` searches for a cheaper implementation of the selected graph
by duplicating launch drivers and rescheduling fanout trees without increasing
depth. It minimizes occupied cell sites, or estimated energy with
`--score energy` or `--score weak-energy`. A structural comparison checks
that every arithmetic
expression, polarity and output still refers to the same logical operands.
The report's `duplication` entry gives the old graph digest and both sizes.
The top-level `graph_sha256` identifies the final graph.
See the [launch study](../launch_study/README.md) for the partition choices,
physical inventory and commands to reproduce the comparison.

The default keeps every capture at the last level. With `--duplicate`,
`--capture-lead 1` or `--capture-lead 2` permits removing up to that many
private output relays. Early outputs can reach storage before other bits
of the same word. Check receiver timing and the common valid window before
using this option in a circuit.

### Carry-increment adders

The [prefix mapper](prefix.py) computes the carry out of each two-bit group
for both zero and one carry-in. The prefix tree uses these endpoints to find
the true carry into each group. In `increment` mode, the zero-carry case also
supplies a partial sum. Only that sum needs to wait for the prefix carry.
Half adders then increment the group if needed. The first group already knows
its carry-in, and the final group can form its sum directly. Odd widths leave
a one-bit final group. An operand mask such as a subtraction control still
travels through the graph's transmitters, fanout relays and XOR cells.

From `wave-eda`, compare the two implementations of the
[registered RV32 arithmetic expression](../../../wave-rv32/surfing/exec/operation.sv)
with

```sh
src=../wave-rv32/surfing/exec
for mode in prefix increment; do
  python3 -B -m surfing.lower "$src/operation.json" "$src/operation.sv" \
    --mapper "$mode" --scheduler auto --optimize --duplicate \
    --score area --out "build/surf_lower/compare/$mode"
done
```

The table gives data cells including relays, then the relay subset. The
last column gives the depth shared by both mappings. For the unsigned sum,
substitute [add32.json](add32.json) and [add32.sv](add32.sv) for the RV32
sources. Use a separate output directory for each configuration.

| Region | Launch and capture options | Prefix cells / relays | Increment cells / relays | Levels |
| --- | --- | ---: | ---: | ---: |
| 32-bit add or subtract | Default | 1,093 / 925 | 909 / 712 | 15 |
| 32-bit add or subtract | `--duplicate` | 959 / 791 | 781 / 584 | 13 |
| 32-bit add or subtract | `--duplicate --capture-lead 2` | 924 / 756 | 745 / 548 | 13 |
| 32-bit unsigned sum with carry out | Default | 811 / 674 | 627 / 461 | 11 |
| 32-bit unsigned sum with carry out | `--duplicate` | 750 / 613 | 571 / 405 | 10 |
| 32-bit unsigned sum with carry out | `--duplicate --capture-lead 2` | 717 / 580 | 535 / 369 | 10 |

The aligned, duplicated RV32 case uses 68 physical inputs for 65 logical
bits in both mappings. Including transmitters, receivers and timing cells,
the estimated occupied footprint falls from 32,285.9648 to 28,179.5264 µm².
These figures describe the scheduled graph before placement.

## Read the graph

- `name` is the RTL top. `launch` and `capture` list logical bits in manifest
  port order, least significant bit first within each port.
- `inputs` lists dense physical IDs starting at zero and driven at level zero.
  Optional `input_bits[i]` gives the logical bit driving physical input `i`.
  Each bit has one to four consecutive copies. The default is one each.
- `nodes` continues the dense IDs in level order. Each node has an `id`,
  `level`, `op`, `args` and an `invert` Boolean per argument. Operations are
  `sbuf` (relay), `sand`, `sxor`, `sxor3` and `smaj` (three-input majority).
  Each argument comes from the preceding level. A true polarity flag swaps
  the incoming pair. Every pair feeds one or two pins, counting receivers.
- `outputs` and `output_invert` select the source and polarity in capture
  order. The maximum level is `depth`. Optional `capture_lead` bounds how
  many levels earlier a receiver can tap a pair, always at level one or later.

For the adder, launch bits 0–7 are `a` and bits 8–15 are `b`. An input of
`01ff` produces `100` in hex. To regenerate independent six-word reference
bursts for the adder, small Hamming distance, parity and dot product, run
`python3 -B -m surfing.lower.examples` from `wave-eda`. It writes
`build/surf_lower/TOP.hex` and `TOP_holdout.hex` using Python arithmetic.

## Proof scope

The [validator and miter](prove.py) check both settled rails for one-hot
inputs. Direct Yosys SAT compares the captured true rail with the registered
RTL output and the false rail with its complement. Step three is the first
step with both banks filled by an unconstrained launch word. The structural
check excludes other state inside the region. The SAT timeout is 30 seconds.

The [weighted arithmetic proof](ARITHMETIC.md#proof) instead compares integer
coefficients modulo each capture width and proves the dual-rail primitives
with SAT. The prefix-product proof checks the scheduled expression graph
against a witness, verifies both carry-save rows by coefficient substitution
and proves their prefix sum with symbolic row bits in SAT. Direct RTL SAT
covers arithmetic cases outside the certificate when the mapper accepts
them. A coefficient mismatch is a proof failure. With duplicated launches,
the arithmetic certificate applies before the structural comparison.
`--emit-rtl` writes the final miter for inspection even when the proof uses
a certificate. The report names which proof ran.

The [affine proof](LINEAR.md#check-equivalence) compares every launch
coefficient and constant bit at each receiver. It uses the same primitive
SAT checks and structural launch comparison as the arithmetic proof.

None of these checks models pulse shape, relative arrival time or a stream
of overlapping words.

## Extend and test

Use `compile_region(manifest_path, sources, mapper=..., scheduler=..., score=...)`
for the verified Python entry point. A custom mapper takes a `Region` and
returns `Netlist(gates, outputs)`. Each gate maps its dense ID to
`(operation, [Rail(wire, invert), ...])` in topological order. Outputs are
an ordered list of rails. A scheduler takes `(region, netlist)` and returns
the graph above. A score function takes the graph and returns a nonempty
sequence of finite costs to minimize. `map_region` runs structural checks
and selects by cells and depth without invoking the proof.

From `wave-eda`, run the compiler and stimulus regressions with

```sh
python3 -B -m unittest surfing/lower/test*.py surfing/vectors/test*.py
```

The suite includes independent SAT comparisons, mutations of gates and
polarities, scheduler checks and disjoint stimulus tests. Keep Yosys on
PATH to include the formal tests.
