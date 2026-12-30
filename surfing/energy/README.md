# Rank compiled graphs by energy

Use `--score energy` to minimize estimated supply energy per useful launch.
The estimate assumes every launch completes at TT, 1.80 V, 25 °C, a
720 ps period and a 360 ps high pulse. The RTL proof checks the selected
graph's arithmetic. Run the [electrical check](../../../wave-physical/surfing/compile/README.md)
to reject graphs with missing pulses or bad receiver reads.

From `wave-eda` with Python 3.10+ and Yosys, run

```sh
out=$(mktemp -d)
python3 -B -m surfing.lower frontend/parity.json ../wave-array/rtl/parity.sv \
  --mapper auto --scheduler auto --score energy --out "$out"
python3 -B -m surfing.energy "$out/parity_wave.json"
python3 -B -m unittest surfing.energy.test_energy
python3 -B -m surfing.energy.compare
```

The compiler writes candidate costs and the selected graph hash to
`$out/reports/parity_wave.json`. Energy ranking also tries a
[packed XOR tree](parity.py). For each single-use parity cone it uses
`ceil(inputs/3)` gates per level, splitting four inputs into two pairs
instead of leaving a single input for a relay. The scheduler handles
unequal input levels. The 64-bit example uses 34 cells across four levels.

With [launch duplication](../lower/README.md#launch-and-receiver-options),
the compiler scores the legal transmitter partitions after choosing
the arithmetic. See the report's `duplication` entry for the final energy.
On the [four-product example](../../../wave-physical/surfing/compile_energy/README.md#combine-launch-sharing-and-library-selection)
it predicted 62.780 pJ per launch for Folded cells with 32 two-output
transmitters. The [separate holdout](../../../wave-physical/surfing/compile_tx2/evidence/tt720_holdout.json)
measured 64.632 pJ. This graph uses early output taps and sits outside
the comparison of uniform-depth graphs below.

## What the estimate counts

[Supply probes](probes.json) measure average fJ per launch for each cell
family on the original and optimized eight-bit adder. A separate bank
measures only the two-output transmitter coefficient. The model pools
cell launches, including repeated words. It subtracts the nominal
wire charge from the corresponding driver family before adding the
chosen wires once as `C × VDD²`. Receiver costs include the external
6 fF loads. The assist column separates the assist NMOS current from
the remaining arithmetic and relay currents. It does not predict the
savings from removing those devices, which changes gate timing and reset.

The [inventory](./__init__.py) counts transmitters, receivers, each
arithmetic operation, relays, full timing chains, pruned branches and
leaf drivers. An empty tap still switches. Data wires charge on one rail
per pair. The [placement model](wires.py) averages the two wire loads
and assumes one rising event per four words on a held Q output.
It charges all timing nets once and excludes ideal root, clear and data
sources. Pin loads, changing short-circuit current and slew effects
enter only through the training averages.

For a [compiled placement](../../../wave-physical/surfing/compile_route/README.md)
with both standard routes present, run

```sh
routes=../wave-physical/build/surfing/compile_route
python3 -B -m surfing.energy build/surf_lower/add8_wave.json --placed "$routes/add8_wave"
python3 -B -m surfing.energy.compare --routes "$routes"
```

Add `--guide route.guide` to the first command to include the global routing
guide. Both options replace the nominal loads using the physical
[RC estimator](../../../wave-physical/surfing/compile_rc/). The placement
estimate gave 37.899 pJ for the original adder and 12.172 pJ for Hamming
distance. The corresponding [routed holdouts](../../../wave-physical/surfing/compile/evidence/routed/)
used 38.941 and 12.236 pJ per result.

## Held-out results

The [comparison](compare.py) requires passing electrical checks and a fixed
read on six independent test words per graph. Values below are pre-route
pJ per completed word with Folded logic and Narrow timing and I/O cells.

| Graph | Estimate | SPICE | Cell area (µm²) | Read (ps) |
|---|---:|---:|---:|---:|
| Hamming distance | 11.780 | 11.951 | 2,713 | 1,158.75 |
| Hamming distance, optimized | 8.849 | 9.108 | 2,322 | 1,091.25 |
| Parity | 26.165 | 25.645 | 5,956 | 1,406.25 |
| Parity, optimized | 19.065 | 18.760 | 4,767 | 1,257 |
| Parity, packed | 18.686 | 18.516 | 4,742 | 1,262 |
| Four products, optimized | 109.543 | 113.539 | 16,784 | 2,081.25 |
| Four products, automatic | 81.251 | 84.735 | 13,050 | 1,980 |

Across the seven graphs outside calibration the mean absolute percentage
error is 2.35%, with a maximum of 4.11%. Area and estimated energy both
ordered all five within-design pairs correctly. The [timing score](../transfer/compiled/)
ordered two by energy. It prioritizes pulse span. Packing parity reduced
measured energy by 1.30% and cell area by 0.52% at the same launch period.
The read moved 5 ps later. For supply traces, a library search and
calibration instructions see the [physical experiments](../../../wave-physical/surfing/compile_energy/README.md).

## Weak arithmetic

Use `--score weak-energy` when planning to emit
[Weak arithmetic](../../../wave-physical/surfing/boost_power/README.md).
The compiler uses [separate probe data](weak_probes.json) for every
family, including timing leaves and transmitters. The Weak AND and relay
cells have no assist NMOS. Their measured costs exclude this contribution.
The default `--score energy` continues to use the Folded measurements.

From `wave-eda`, rank the Hamming-distance mappings and evaluate the
selected graph with the same library.

```sh
out=$(mktemp -d)
python3 -B -m surfing.lower frontend/small_hd.json ../wave-array/rtl/small_hd.sv \
  --mapper auto --scheduler auto --score weak-energy --out "$out"
python3 -B -m surfing.energy "$out/small_hd_wave.json" --weak
python3 -B -m surfing.energy.compare --weak
```

Expect a 20-gate graph with an estimate of 7,761 fJ per result. Pass
`--weak` again to the [physical compiler](../../../wave-physical/surfing/compile_energy/ROUTED.md).
Graph files record logical connections. The selected physical library
determines pin geometry and device sizes. With `--duplicate`, the report's
`duplication` entry records the final estimate, including the TX2 bank,
and the number of sites using Weak cell widths. The estimate covers the
pulse core and omits registered HD boundary cells and ideal sources.

The model used six training words on each of two adder graphs and the
TX2 probe. The four graphs below were absent from calibration. Each
[holdout](../../../wave-physical/surfing/compile_energy/evidence/) used
six disjoint test words with a read selected on the training burst.

| Graph | Predicted pJ/result | Measured pJ/result | Read (ps) |
| --- | ---: | ---: | ---: |
| Hamming distance, original | 9.585 | 9.966 | 1,150 |
| Hamming distance, selected | 7.761 | 8.139 | 1,082 |
| Dot product, TX2 with early capture | 44.378 | 45.226 | 1,787 |
| Parity, packed | 16.644 | 16.787 | 1,262 |

Mean absolute percentage error was 2.80% and the largest error was 4.64%.
The selected Hamming implementation used 18.33% less measured energy than
the original. This was the only within-design pair outside calibration.
The optimized adder's separate words used 16.847 pJ against a 17.050 pJ
estimate. Its graph was part of calibration, so it is excluded from
the error summary.

To check a placement with the two adder routes available, run

```sh
python3 -B -m surfing.energy.compare --weak --routes ../wave-physical/build/surfing/compile_route
```

For the 143-gate adder, the estimate using placed wires was 23.257 pJ,
5.04% below the [routed measurement](../../../wave-physical/surfing/compile_energy/evidence/routed/add_test.json)
of 24.491 pJ. This comparison uses the six standard holdout words at
720 ps and 50% duty. Reducing the high time changes the electrical
and energy results. The fitted model has no duty-cycle term.
