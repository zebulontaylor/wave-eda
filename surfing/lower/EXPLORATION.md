# Rank pulse graphs before placement

Use the [lab driver](../../../wave-lab/examples/surf_block/README.md) with
`--explore --budget N` to compile a fixed set of candidates and promote up
to N distinct feasible graphs. The default budget is two. The compiler's
[ordinary mapping choices](README.md#choose-a-mapping) stay available for a
single run. To inspect the configurations without running any physical
experiments, start in `wave-eda` and run

```sh
python3 -B -m surfing.lower.explore --plan
```

Each row adds flags to the driver's `--auto` run. The plan includes the
baseline, an energy-ranked mapping with launch replication, carry-increment
adders and a Dadda reduction with a prefix sum. Some configurations allow
two levels of early capture. An unsupported word mapper can reject a
configuration before ranking. The lab driver records those diagnostics and
groups equivalent graph digests before spending the budget.

Add `--weak` to the lab search or this ranker for Weak arithmetic cell
widths and the [matching probes](../energy/README.md#weak-arithmetic).
Use `--plan --weak` to inspect the launch rewrite choices.

## Select the search from the gates

The lab driver freezes both configuration lists before reading the RTL.
For XOR, XNOR, inverter and buffer cones, it uses the [affine mappers](LINEAR.md).
To see the alternate plan and classify a region, run from `wave-eda`

```sh
python3 -B -m surfing.lower.explore --plan --affine
python3 -B -m surfing.lower.explore --region frontend/parity.json ../wave-array/rtl/parity.sv
```

The classifier reports the selected gate counts and a digest of the
ordered coefficient masks. An affine output is a parity of input bits
with an optional inversion. The ranker can repeat this check on the
final rail connections after duplication. Pass the graph files first,
then `--require-proof --region MANIFEST RTL...`. This path checks the
coefficients against the RTL and the stored proof records. It does
not run a full-input SAT miter. Other gate types keep the original
mapping choices. See the [lab examples](../../../wave-lab/examples/surf_block/STREAMING.md#prove-a-linear-syndrome-update)
for both single-root and 30-root syndrome maps.

## Apply limits

The [ranker](explore.py) compares graphs with one top name and the same
ordered logical launch and capture bits. It only reads graphs, optional
proof records, physical libraries and model data. It has no training or
holdout input.

| Limit | Quantity compared |
| --- | --- |
| `--max-area-um2` | [SKY130 cell footprint](../../../wave-physical/surfing/compile/area.py) including transmitters, receivers and timing cells. `--registered` also counts [HD boundary cells](../../../wave-physical/surfing/compile_io/inventory.py). |
| `--max-energy-fj` | [Estimated supply energy per launch](../energy/README.md) of the selected core at the typical corner, with nominal wire loads. This excludes the HD banks even with `--registered`. |
| `--max-depth` | Maximum data level after scheduling and launch replication. Earlier receiver taps do not shorten the longest path. |

Limits are inclusive. A graph over a limit stays in `candidates` with its
measured quantities and `reasons`. Only feasible digests appear in `ranking`.
An empty ranking means the driver has nothing to promote.

The score is `area_um2 × estimated_fj × (depth + 1)`, lower first. The extra
level counts the transmitter bank. A percentage reduction in any one
factor has the same relative effect on the score. Ties prefer less actual
capture lead, smaller area, lower energy and finally the canonical graph
digest. These are pre-placement estimates. The score cannot establish
routing feasibility, pulse timing or registered setup and hold margins.

## Reproduce a constrained comparison

From `wave-eda` with the sibling `wave-physical` checkout, compare two
implementations of the [32-bit adder](add32.sv). Each invocation proves
the selected graph before exporting it.

```sh
dir=build/surf_lower/explore
for mode in prefix increment; do
  dest="$dir/$mode"
  mkdir -p "$dest"
  cp surfing/lower/add32.json "$dest/manifest.json"
  python3 -B -m surfing.lower "$dest/manifest.json" surfing/lower/add32.sv \
    --mapper "$mode" --scheduler relay --duplicate --capture-lead 2 \
    --out "$dest/logic" --report "$dest/mapping.json"
done
python3 -B -m surfing.lower.explore --registered --require-proof \
  --max-area-um2 28000 "$dir"/*/logic/*.json > "$dir/ranking.json"
```

Both graphs have ten data levels. The carry-increment graph uses
25,170.3904 µm² including 4,515.5808 µm² of HD boundary cells. The prefix
graph uses 29,569.6096 µm², so only the carry-increment graph fits this
limit.

`--require-proof` checks the graph digest against the sibling
`mapping.json`, the selected candidate, the proof method and any launch
rewrite. It requires byte-identical manifests. This checks the records of
a prior proof. It does not rerun Yosys or compare the RTL source files.
Keep the sources fixed across runs. The lab driver manages that compilation
and the subsequent trial inputs.

### Larger multiplication

The [multiplier](mul32.sv) consumes a packed pair of unsigned 32-bit
operands and returns all 64 product bits. To compare compression strategies
under a depth limit, run from `wave-eda`

```sh
dir=build/surf_lower/multiplier
for mode in arithmetic prefix_product; do
  dest="$dir/$mode"
  mkdir -p "$dest"
  cp surfing/lower/mul32.json "$dest/manifest.json"
  python3 -B -m surfing.lower "$dest/manifest.json" surfing/lower/mul32.sv \
    --mapper "$mode" --scheduler auto --optimize --score cells \
    --out "$dest/logic" --report "$dest/mapping.json"
done
python3 -B -m surfing.lower.explore --registered --require-proof \
  --max-depth 32 "$dir"/*/logic/*.json > "$dir/ranking.json"
```

The arithmetic graph has 8,716 data cells over 65 levels. The prefix-product
graph has 7,062 over 25 levels and meets the depth limit. Its
[compositional proof](README.md#proof-scope) checks the partial-product
reduction, the prefix adder and both settled rails.
