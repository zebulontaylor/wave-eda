# Map registered arithmetic

Use `--mapper arithmetic` to require a word-level implementation, or
`--mapper auto` to compare it with other mappings. From `wave-eda`, run

```sh
python3 -B -m surfing.lower --mapper auto --scheduler auto \
  frontend/dot4.json ../wave-array/rtl/dot4.sv --out build/arithmetic
python3 -B -m unittest surfing.lower.test_arithmetic
```

The first command writes `build/arithmetic/dot4_wave.json` and a selection
report under `build/arithmetic/reports`. The report identifies the mapper,
scheduler, score and proof. The [registered-region contract](../../frontend/README.md)
defines the input boundaries. The arithmetic mapper reads cell types, widths,
signedness and connections from Yosys before technology mapping. It has no
design-name or path rules.

## Widths and reduction

Each `$mul` forms products of bit pairs in columns of weight 2ⁱ⁺ʲ. Each
`$add` joins columns of equal weight. For signed operations the mapper
replicates both sign bits up to the result width. The low bits then implement
two's-complement arithmetic modulo 2ʷ for a width of w. Mixed signed and
unsigned operands use Yosys's unsigned operation. Arbitrary slices can feed
a later operation through a materialized binary word.

A single-use producer can pass its columns directly into an add if the consumer
only needs its low bits, or if the weighted sum of all possible ones fits the
exposed producer width. Otherwise the mapper reduces the word first. For example,
a three-bit product feeding a four-bit sum loses its fourth bit before the
addition. A shared result is reduced once.

The planner puts the earliest two or three arriving terms through a half or
full adder. An even column needs one half adder. The planner compares up to
eight positions for it and keeps up to eight different carry schedules at
each weight, ranking by depth and estimated alignment relays. The graph
scheduler then enforces two loads per rail and aligns every receiver.
These limits bound the search and can discard a better schedule.

Non-arithmetic operators, nonzero constants, missing pulse sources and
unsupported register boundaries raise `UnsupportedArithmetic`. Automatic
mapping can still choose the generic gate implementation when the frontend
accepts the region.

## Proof

The checker interprets the original arithmetic words as integer polynomials
in launch bits. It separately traverses the scheduled graph backwards from
each capture word. It removes identity relays and groups gates by their
unordered inputs. For a sum output of weight S and a carry of weight C,
the checker moves S to every operand and leaves C−2S on the carry function.
This follows from parity + 2 × carry = sum of the input bits. A remaining
two-input AND of launch bits contributes a product term. The resulting
coefficients must equal the source coefficients modulo the receiver width.

The proof requires complete low-order words, unsigned polynomial bounds
through intermediate extensions and no unaccounted internal carries or
inversions. If the certificate cannot cover a case, the compiler invokes
the full RTL SAT miter. If the coefficients disagree, export stops. Yosys
also checks both settled rails of each primitive. These checks establish
Boolean behavior. Pulse widths, overlap and receiver timing require separate
electrical tests.

## Graph sizes

Each entry gives data cells including relays, then graph depth. Both columns
use `map_region(..., optimize=True, scheduler="auto")` with the smaller
scheduled graph by node count. The generic column uses the gate mapper.
This comparison excludes transmitters, receivers and timing drivers.

| Registered expression | Optimized generic | Arithmetic |
| --- | ---: | ---: |
| Eight-bit add with carry | 100 / 8 | 100 / 8 |
| Four 4 × 4 products | 452 / 13 | 335 / 12 |
| 2 × 2 shared-input tile | 1,792 / 14 | 1,432 / 13 |
| 3 × 5 + 5 × 2 + 3 × 4 | 352 / 17 | 195 / 10 |
| 8 × 8 | 537 / 18 | 486 / 17 |
| 16 × 16 | 2,331 / 35 | 2,099 / 33 |
| 32 × 32 | 8,399 / 32 | 8,716 / 65 |

The unequal-width case in [test_arithmetic.py](test_arithmetic.py) uses
22 distinct input bits and a nine-bit result. Each standalone multiplier
uses the upper and lower halves of one registered unsigned input and keeps
the full product. The final carry chain increases depth with word width.
At 32 × 32 the generic implementation also uses fewer cells.
See the [electrical comparison](../../../wave-physical/surfing/compile_dot/README.md)
for the effect of timing drivers and the measured dot results.
