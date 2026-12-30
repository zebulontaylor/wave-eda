# Bound local delay variation on a routed tile

Use [bounds.py](bounds.py) to check how far a data path can speed up or
slow down after [clock selection](../calibration/README.md). The 2×2 tile
launches a fresh word on every edge and captures the result two edges
later. A slow path can miss setup. A fast path can overwrite the older
wave before the receiver captures it. Inside the logic, the faster next
wave can also cancel a pending transition.

## Choose a clock under variation

Each cell in the table gives the calibrated period in ps and the largest
symmetric data variation that passes all checks at that period. The
illustrative budget adds 20 ps of differential clock skew, 5 ps jitter
and 1000 ppm drift to the routed checks. The percentages describe delay
bounds. They do not estimate process spread or silicon yield.

| Wave layout | TT | FF | SS |
| --- | ---: | ---: | ---: |
| [tile_cm2700](results/tile_cm2700_bounds.json) | 2800 ps, ±6.0418% | 1800 ps, ±2.6371% | 10700 ps, ±1.1683% |
| [tile_cm3100](results/tile_cm3100_bounds.json) | 3200 ps, ±9.3837% | 2100 ps, ±6.1457% | 12400 ps, ±4.7460% |
| [tile_area52](results/tile_area52_bounds.json) | 2900 ps, ±5.9550% | 1900 ps, ±1.5298% | 11100 ps, ±0.1405% |
| [tile_compact_robust](results/tile_compact_robust_bounds.json) | 3800 ps, ±8.8096% | 2300 ps, ±8.4369% | 14100 ps, ±5.3377% |
| [tile_joint2](results/tile_joint2_bounds.json) | 4800 ps, ±7.5248% | 3100 ps, ±6.3482% | 18200 ps, ±1.9878% |
| [tile_clone1](results/tile_clone1_bounds.json) | 3700 ps, ±5.4148% | 2400 ps, ±4.3664% | 14000 ps, ±0.7882% |
| [tile_clone_robust](results/tile_clone_robust_bounds.json) | 4500 ps, ±8.0865% | 2900 ps, ±9.1358% | 17300 ps, ±3.2953% |

The sweep tries every 100 ps code from 100 to 25600 ps. For each code,
`symmetric.ppm` is the lowest tolerance over all checks. `best` maximizes
that value, favoring the faster period on ties. `fastest_ps_by_ppm`
instead finds the shortest period that clears a specified bound.

**For ±5% on `tile_cm3100`, only the 12500 ps code passes at SS.**
The [calibrated profile](../../wave-lab/reports/calibration/tile_cm3100/table.json)
maximizes period margin at nominal data delays. Maximizing symmetric
data tolerance instead selects 3200 / 2000 / 12500 ps at TT / FF / SS.
This raises FF tolerance to ±6.7699% and SS tolerance to ±5.0356%.
At SS the falling output scheduled through `wp_delay_135_2/A` must settle
before the next transition can cancel it. The next-wave hold check
on `d11_180_/D:rise` limits how far the period can increase.

| SS period (ps) | Directional slack (ps) | Hold slack (ps) | Result at ±5% |
| ---: | ---: | ---: | --- |
| 12400 | −87.681 | 149.150 | Pulse at risk |
| 12500 | 12.319 | 49.150 | Pass |
| 12600 | 112.319 | −50.850 | Hold fails |

The passing code allows up to 32 ps of differential skew in whole ps,
including the 20 ps already budgeted. The [±5% preset table](../../wave-lab/reports/calibration/tile_cm3100/ocv/table.json)
chooses the fastest surviving periods of 3100 / 2000 / 12500 ps. The
sensor check applies the same percentage to its effective tap arrivals.
The [closed-loop run](../../wave-lab/reports/calibration/tile_cm3100/ocv/measured.json)
passed 10000 launches per corner on nominal SDF at these periods. The
±5% stress belongs to the static checks.

## Compare clock and layout changes

* **Reserve margin at calibration.** At SS the fastest passing code on
  `tile_joint2` is 17700 ps. It leaves just ±0.0423% before setup fails.
  The calibrated 18200 ps code buys ±1.9878% for 500 ps more per launch.
* **Limit differential skew.** At ±2% and 18200 ps, `tile_joint2` has
  27.8 ps of hold slack. The rising transition from `wp_delay_8_13/X`
  through `wp_delay_8_14/A` misses the pulse check by 6.533 ps. Moving to
  18300 ps clears the pulse check but misses hold by 72.2 ps. Keeping
  18200 ps and reducing the extra skew allowance from 20 to 13 ps clears
  both if the clock tree meets that tighter bound. With the full 20 ps
  allowance, a finer 20 ps clock grid reaches a passing code at 18220 ps.
* **Rebalance the data paths.** The [alternate repair](../../wave-lab/reports/calibration/plans/tile_clone_robust.json)
  raises SS tolerance to ±3.2953% at 17300 ps, limited by hold on
  `d01_510_/D:fall`. Changing only the SS code to 17200 ps raises it to
  ±3.4032%, limited by setup on `d01_511_/D:fall`. This is a static
  candidate. The [calibration table](../../wave-lab/reports/calibration/tile_clone_robust/table.json)
  requests 17300 ps.

For a matched comparison, each entry below gives the **fastest passing
TT / FF / SS periods in ps** at the stated stress. A dash means the grid
contains no passing code for that corner. The registered tile checks both
one-cycle stages at the same period and has no next-wave upper bound.

| Layout | ±2% | ±3% | ±5% |
| --- | ---: | ---: | ---: |
| [Compact registered cut](results/compact_cut15_bounds.json) | 3100 / 2000 / 13100 | 3100 / 2000 / 13200 | 3200 / 2000 / 13500 |
| tile_cm2700 | 2700 / 1700 / — | 2800 / — / — | 2800 / — / — |
| tile_cm3100 | 3000 / 2000 / 11800 | 3000 / 2000 / 12000 | 3100 / 2000 / 12500 |
| tile_area52 | 2800 / — / — | 2800 / — / — | 2900 / — / — |
| tile_compact_robust | 3500 / 2200 / 13600 | 3500 / 2200 / 13800 | 3600 / 2300 / 14000 |
| [Original registered tile](results/tiled_pipe_bounds.json) | 4100 / 2500 / 18600 | 4200 / 2500 / 18800 | 4200 / 2600 / 19200 |
| tile_joint2 | 4600 / 2900 / — | 4600 / 3000 / — | 4700 / 3000 / — |
| tile_clone1 | 3600 / 2300 / — | 3700 / 2300 / — | 3700 / — / — |
| tile_clone_robust | 4300 / 2700 / 17000 | 4300 / 2800 / 17200 | 4400 / 2800 / — |

At ±5%, `tile_cm3100` can launch 100 ps sooner than the compact cut at TT
and 1000 ps sooner at SS. Both admit 2000 ps at FF. The wave uses
[12075 µm² versus 10453 µm²](../../wave-lab/reports/calibration/README.md)
before fillers and calibration circuitry. The larger `tile_compact_robust`
passes ±5% at all three original presets, with slower launches.
Sharing delay branches in `tile_area52` reduces routed area to 11292 µm².
At SS only 16 ps of hold slack remain at the guarded preset before data
variation. No SS code passes ±1%.

## What the bound covers

Each corner uses its own Liberty file and the layout's single extracted
RC network. The model changes data delay from the launch clock pin through
clock-to-Q, cells and wires. It allows every early path to shorten by a
fraction `e` and every late path to lengthen by `l`, even on shared logic.
`fast_only` sets `l = 0`, `slow_only` sets `e = 0`, and `symmetric`
sets them equal. For example, at SS 18200 ps `tile_joint2` allows 2.1470%
fast-only or 2.8612% slow-only. Applying both extremes at once tightens
the pulse bound because the delay changes subtract from the same quiet
interval.

**Clock insertion.** Let `M` be the minimum rising insertion over all flop
clocks, rounded down with 1 ps extra for print precision. Let `C` be the
receiver insertion rounded up, or zero at internal nodes. The
[routed arrivals](../../wave-physical/README.md#read-the-timing-evidence)
`E` and `L` already include launch insertion and subtract receiver insertion
at endpoints. A conservative envelope is

```text
early' = E − e × (E + C − M)
late'  = L + l × (L + C − M)
```

For a path with launch insertion `A`, its nominal data delay is the
reported arrival plus receiver insertion minus `A`. Replacing `A` with
the lower bound `M` overestimates the change. For fractions below one,
both transformed arrivals increase with the nominal arrival, so the
envelope still covers paths that become critical after derating. A
constant shift shared by all clock leaves cancels. A shift between leaves
can affect either launch versus capture or two launches feeding the same
gate. The extra 20 ps bounds each pairwise difference once. A common
source period error enters through duration guards instead.

**Clock durations.** For a nominal duration `x` in ps, use
`d(x) = 5 + ceil(x × 1000 / 1000000)`. Put `S = T − d(T)` and
`H = T + d(T)`. The following checks use the original signed setup and
hold requirements, uncertainty `U = 20 ps`, internal guard `G = 20 ps`,
additional skew `K = 20 ps` and zero capture phase. The wave uses `k = 2`
and each registered stage uses `k = 1`.

```text
setup       kS ≥ late' + setup + U + K
hold        early' ≥ (k − 1)H + hold + U + K
internal    S + early' ≥ late' + G + U + K
directional S + early' > late' + U + K
clock pulse T − 2d(T/2) ≥ routed pulse floor
```

The internal and directional checks apply to the wave. The
[directional diagnostic](../../wave-physical/gate/inertial/README.md)
uses the late transition at a mapped output, its wire and the consumer
delay to the pending output. The early term ends after the next wire
transition. Buffers and inverters pair opposite input edges. Multi-input
cells use the widest arrival span, wire spread and worst conditional
delay for each output polarity. Equality flags a possible cancellation.
Other changing inputs, within-wave glitches and analog rejection need
separate tests. The clock pulse floor includes the unequal rising and
falling insertion delays and its own uncertainty. Static leaf skew moves
both edges together.

This screen starts at launch flops. Check the [input aperture](../../wave-physical/gate/launch.py)
separately, especially for an intentionally delayed launch clock.
It holds slew, setup, hold and pulse requirements fixed. It can
combine extremes that cannot occur together. Use the [spatial tests](SPATIAL.md)
for correlated cell and clock variation, the [surfing model](SURFING.md)
for pulse-assisted gates, and the [lab comparison](../../wave-lab/reports/variation/README.md)
for the sensor and alternative capture settings.

## Reproduce the sweep

Run from `wave-eda` with Python 3.10+. The tests recompute the choices from
saved constraints, check the next failing ppm and compare nominal slacks
with the sibling lab's routed timing and directional reports.

```sh
python3 -B -m unittest variation.test_bounds
```

To regenerate the constraints, use OpenSTA 2.7, the matching SKY130 HD
libraries, GPURTL's SDF reader and the sibling
[routed trials and gate exports](../../wave-lab/reports/calibration/).
Set `SKY130HD` and `GPURTL` as in the [lab setup](../../wave-lab/README.md#rebuild-the-arithmetic-experiment).
Each command prints JSON and leaves the route untouched.

```sh
build=../wave-physical/build
python3 -B -m variation.bounds "$build/gate/tile_cm2700" --periods 2800 1800 10700
python3 -B -m variation.bounds "$build/gate/tile_cm3100" --periods 3200 2100 12400
python3 -B -m variation.bounds "$build/gate/tile_area52" --periods 2900 1900 11100
python3 -B -m variation.bounds "$build/gate/tile_compact_robust" --periods 3800 2300 14100
python3 -B -m variation.bounds "$build/gate/tile_joint2" --periods 4800 3100 18200
python3 -B -m variation.bounds "$build/gate/tile_clone1" --periods 3700 2400 14000
python3 -B -m variation.bounds "$build/gate/tile_clone_robust" --periods 4500 2900 17300
python3 -B -m variation.bounds --registered "$build/trials/tiled/route/tiled_pipe" --periods 4000 2400 18300
```

`--periods` lists TT, FF and SS in ps. Change `--skew-ps`, `--jitter-ps`
or `--drift-ppm` to test different assumptions. Exit 0 means all three
supplied periods pass with the clock guards and zero data variation.
Exit 1 means at least one fails. Exit 2 indicates invalid inputs or a
failed extraction.

The compact cut's nominal grid choices leave too little setup margin
for the extra 20 ps of differential skew. This command reproduces the
2 ps TT and 10 ps SS deficits and exits 1. Its `fastest` choices with
the extra skew are 3100 / 1900 / 12900 ps.

```sh
python3 -B -m variation.bounds --registered "$build/trials/compact_cut15/route/tiledcompact_pipe" --periods 3000 1900 12800
```

Use the exact `tile_cm3100` build to check the ±5% preset table. The
[selector](../calibration/README.md) matches the netlist, SPEF, libraries,
timing and SDF hashes before applying the constraints.

```sh
python3 -B calibration/autotune.py "$build/trials/tile_cm3100/route/tiledcompact_wave" \
  --sensor ../wave-physical/sensor/results.json --ocv-ppm 50000 \
  --ocv-bounds variation/results/tile_cm3100_bounds.json \
  --check ../wave-lab/reports/calibration/tile_cm3100/ocv/table.json
```

The reports keep input hashes, coverage counts and each corner's
`rows`. Each row contributes `offset_fs − e × early_fs − l × late_fs`
to its clock budget in fs. A row can be omitted if a retained row of
the same check is at least as restrictive for every pair of fractions
between zero and one. The solver checks equality before rounding reported
slack down to whole fs. A null `max_skew_ps` means even zero additional
skew cannot clear the check at that setting.
