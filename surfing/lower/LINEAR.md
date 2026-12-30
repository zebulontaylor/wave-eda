# Compile parity networks

Use `--mapper linear` for a registered region whose outputs are XORs of
launch bits and optional constants. The compiler reads the Yosys netlist,
so the input can be a reduction, a set of overlapping parity equations
or constant multiplication in a binary field. From `wave-eda`, run

```sh
python3 -B -m surfing.lower frontend/parity.json ../wave-array/rtl/parity.sv \
  --mapper linear --scheduler relay --out build/fec/parity
```

The 64-bit parity output takes four levels and 34 XOR cells. The
[constant multiplier](alpha.sv) multiplies a 10-bit symbol by x modulo
x¹⁰ + x³ + 1. Nine bits pass through one relay each, and one XOR forms
bit 3. Use [`--allow-bypass`](README.md#registered-copies) when a launch
bit feeds a capture register directly.

For a larger map, the [syndrome generator](../../../wave-array/surfing/fec/syndrome/generate.py)
produces parallel RS(544,514) partial evaluators. This command compiles
eight symbols across all 30 roots, with no internal registers.

```sh
python3 -B ../wave-array/surfing/fec/syndrome/generate.py --out build/fec/src
dir=build/fec/grouped
python3 -B -m frontend.infer_region build/fec/src/fec8x30.sv \
  --top fec8x30_wave --allow-bypass --out "$dir/manifest.json"
python3 -B -m surfing.lower "$dir/manifest.json" build/fec/src/fec8x30.sv \
  --allow-bypass --mapper linear_grouped --scheduler relay --score cells \
  --duplicate --out "$dir" --report "$dir/mapping.json"
```

Expect `fec8x30_wave.json` and a report selecting
`linear_grouped.groups_10.relay`. To reproduce the two-candidate control,
use `--mapper linear --score area` in a separate directory.
Both mappers are explicit choices in the [lab driver](../../../wave-lab/examples/surf_block/README.md).

## Compare the networks

The [mapper](linear.py) turns each output into a bit mask of its input
coefficients plus a constant bit. Repeated inputs cancel in pairs.
Inversion swaps the output rails. A constant output has no pulse source,
and a launch bit that cancels everywhere has no load. Both stop export.
The accepted internal cells are XOR, XNOR, NOT and buffer.

* **Packed** builds independent balanced trees. Each level takes as many
  three-input XORs as possible, using two-input XORs to avoid lone terms.
* **Shared** searches pairs and triples in a window of eight active wire
  IDs. It prioritizes groups by the product of the number of extra uses and
  the number of inputs saved per use. After assigning a group it removes
  the consumed terms from those rows and packs each row's residual terms.
* **Grouped** searches contiguous launch groups of 2 through 16 bits, up to
  the input width. Each output reduces within groups, then across groups.
  Identical parity subtrees share a gate. A provisional latest-level schedule
  charges relays, transmitters, receivers and timing cells. The lowest
  [site count](launch.py) advances to full scheduling beside packed and shared.

`linear` compares packed and shared. `linear_grouped` includes the extra
candidate on multi-input, multi-output maps. Single-output maps only need
packed. The [scheduler](SCHEDULE.md) limits each rail pair to two loads
and aligns all operands. The selected score ranks scheduled candidates
before launch duplication. The comparisons below separately apply the same
`--scheduler relay --duplicate` policy with strict receiver alignment to
**each** candidate. They include alternatives that lose the initial ranking.

| Map | Variant | Levels | Data cells | Relays included | TX pairs | Timing spines | Core µm² | Registered µm² | Core pJ/launch |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 symbols, root 17 | Packed | 3 | 75 | 0 | 78 | 2 | 6,131 | 8,662 | 26.83 |
| | Shared | 4 | 80 | 18 | 52 | 2 | 5,660 | 8,192 | 26.59 |
| | Groups of 3 | 4 | 126 | 60 | 64 | 2 | 6,952 | 9,483 | 37.13 |
| 8 symbols, root 17 | Packed | 4 | 183 | 0 | 187 | 4 | 14,196 | 18,967 | 63.75 |
| | Shared | 5 | 176 | 32 | 112 | 3 | 11,463 | 16,209 | 55.22 |
| | Groups of 3 | 5 | 315 | 140 | 135 | 3 | 15,643 | 20,388 | 87.04 |
| 8 symbols, 30 roots | Packed | 8 | 12,663 | 8,033 | 269 | 59 | 428,193 | 442,682 | 2,898.23 |
| | Shared | 9 | 7,031 | 4,298 | 132 | 28 | 242,660 | 256,373 | 1,618.81 |
| | Groups of 10 | 8 | 5,708 | 3,429 | 160 | 21 | 199,076 | 212,614 | 1,304.62 |

For four symbols the shared graph adds five data cells and a level, but
removes 26 physical launch pairs and reduces total cell area. The 30-root
map benefits from grouping. It needs 869 fewer relays and seven fewer
timing spines than shared. Grouping loses on both single-root examples.

The [packed and shared inventories](linear_stats.json) and
[grouped inventories](linear_groups.json) give exact counts, hashes and
component totals. Core area includes interface and timing cells.
[Registered area](../../../wave-physical/surfing/compile_io/README.md)
adds the HD boundary hardware. The [TT energy model](../energy/README.md)
includes Folded/Narrow logic, relays, timing, assist, wire and pulse I/O.
It excludes the HD banks. Area excludes routing and placement whitespace.
These estimates do not establish pulse overlap, route feasibility or line rate.

## Check equivalence

The compiler reconstructs every scheduled coefficient and constant bit
from the actual gate pins, rail swaps and capture order. It compares them
to the registered Yosys cone and proves the dual-rail cell equations by SAT.
With `--duplicate` it also checks the transformed launch mapping and
expression graph against the certified graph.

To repeat the inventories and add a registered RTL cross-check, run

```sh
python3 -B -m surfing.lower.linear_stats --basis
python3 -B -m surfing.lower.linear_stats --basis --grouped
```

The first command checks shared graphs and the packed single-output case.
The second checks the extra grouped candidates. Both commands verify
the recorded inventories, including all component costs. Use `--out FILE`
to save an alternate report. The physical inventory needs the sibling
`wave-physical` checkout.

The optional SAT miter checks both registered rails with a symbolic index
selecting zero or any one-hot launch word. Zero establishes the constant
term, and the other words establish every coefficient. This covers the
whole function because both cones are affine. It does not prove that the
initial RTL implements the intended code or polynomial. See the
[independent field reference](../../../wave-array/surfing/fec/reference/rs544.py)
for that comparison.

## Variable field products

For products of **two variable** operands, use the generic mapper and
unrestricted RTL SAT. The [Forney product generator](../../../wave-array/surfing/fec/eval/products/generate.py)
uses the decoder's polynomial product and reduction. For example, the
two-stage expression d → d³ → d¹⁵ can share a single pair of register banks.

```sh
python3 -B ../wave-array/surfing/fec/eval/products/generate.py --out build/fec/src
python3 -B -m frontend.infer_region build/fec/src/fec_pow15.sv \
  --top fec_pow15_wave --out build/fec/pow15/manifest.json
python3 -B -m surfing.lower build/fec/pow15/manifest.json build/fec/src/fec_pow15.sv \
  --mapper generic --scheduler relay --score cells --optimize --duplicate \
  --out build/fec/pow15 --report build/fec/pow15/mapping.json
```

The resulting graph has 17 levels and 761 data cells including 445 relays.
Omitting both `--optimize` and `--duplicate` gives 22 levels and 863 cells.
These are individual feedforward arithmetic regions. A complete decoder
also needs state, sequencing and other arithmetic.
