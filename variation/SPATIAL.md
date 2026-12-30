# Test a tile clock against local variation

[spatial.py](spatial.py) compares clock settings on a routed 2×2 tile
under synthetic, static changes in cell delay. A shared speed monitor
can track a common delay shift. If paths in different parts of the die
move in opposite directions, even a perfect estimate of the average speed
can miss both setup and next-wave hold.

## Locate a collision

In the slow corner of [`tile_joint2`](results/spatial_tile_joint2.json),
the nominal two-cycle period range is 17,660–18,650 ps. Decreasing cell
delays by 5% above the horizontal midline of the 280 µm die
(`upper_fast`) moves that range to **17,597–17,716 ps**. At 17,700 ps
there is only 16 ps to spare at the upper bound. The assumed clock
error is 23 ps. A finer 50 ps grid offers one guarded code, 17,650 ps.

With a further 5% slowdown in the lower half (`split`), setup requires
at least 18,476 ps at `_2134_/D:rise` near the bottom of the die.
Next-wave hold limits the period to 17,716 ps at `_2099_/D:rise` near the
top. No zero-phase period satisfies both. The
[event replay](../replay/VARIATION.md#why-one-period-cannot-always-compensate)
shows a late arrival at bit 38 and an overwrite at bit 16. The tightest
static hold constraint belongs to bit 19. A stream can expose a different
path.

The [`tile_clone_robust` layout](results/spatial_tile_clone_robust.json)
retains a 16,859–17,523 ps range under the same split. Its 17,300 ps
preset clears the source error as well. The JSON gives the limiting
setup and hold pins and their DEF coordinates in `limiting_endpoints`.
The coordinates locate the receivers. Delays along the entire path
contribute to each bound.

The compact layouts show how much margin the repair can buy. On
[`tile_cm2700`](results/spatial_tile_cm2700.json), the SS split pushes
setup to 10,650 ps against a 10,624 ps hold ceiling. The directional
pulse check requires 11,158 ps. On [`tile_cm3100`](results/spatial_tile_cm3100.json)
the split leaves **12,106–12,593 ps**, including four guarded codes
from 12,200 to 12,500 ps. The 12,400 ps preset passes all six gradient
and step tests. Its TT and FF presets also pass all six.
[`tile_compact_robust`](results/spatial_tile_compact_robust.json)
leaves a wider interval under the split (13,367–14,224 ps). Under smooth
regional variation, 80 of its 512 samples lose all guarded codes,
compared with 41 on `tile_cm3100`.

## Compare monitor locations

Each row counts how many of **512 samples passed every static check**
at SS, with one clock choice per sample and one input per period.
The preset assumes the coarse process corner is known. The monitors
have ideal continuous readout and matched sensitivity to the delay field.
These assumptions go beyond the [two-tap sensor](../../wave-physical/sensor/README.md).
The counts describe stress tests. They do not estimate manufacturing yield.

| Layout | Delay variation | Preset | Center | Four monitors, averaged | Any code |
| --- | --- | ---: | ---: | ---: | ---: |
| `tile_joint2` | Common | 213 | 512 | 512 | 512 |
| `tile_joint2` | Independent | 477 | 406 | 440 | 505 |
| `tile_joint2` | Regional | 37 | 17 | 49 | 138 |
| `tile_joint2` | Mixed | 122 | 270 | 414 | 491 |
| `tile_clone_robust` | Common | 275 | 512 | 512 | 512 |
| `tile_clone_robust` | Independent | 509 | 502 | 510 | 512 |
| `tile_clone_robust` | Regional | 205 | 108 | 223 | 383 |
| `tile_clone_robust` | Mixed | 251 | 426 | 507 | 512 |
| `tile_cm2700` | Common | 183 | 512 | 512 | 512 |
| `tile_cm2700` | Independent | 271 | 209 | 244 | 412 |
| `tile_cm2700` | Regional | 79 | 46 | 108 | 203 |
| `tile_cm2700` | Mixed | 136 | 331 | 431 | 496 |
| `tile_cm3100` | Common | 434 | 512 | 512 | 512 |
| `tile_cm3100` | Independent | 511 | 511 | 511 | 512 |
| `tile_cm3100` | Regional | 348 | 219 | 387 | 471 |
| `tile_cm3100` | Mixed | 369 | 506 | 512 | 512 |
| `tile_compact_robust` | Common | 391 | 512 | 512 | 512 |
| `tile_compact_robust` | Independent | 512 | 504 | 511 | 512 |
| `tile_compact_robust` | Regional | 236 | 163 | 249 | 432 |
| `tile_compact_robust` | Mixed | 315 | 484 | 511 | 512 |

* **Center** scales the preset by the delay ratio at the die center.
  **Four monitors** use the average of ratios at the four quadrant centers.
  Both round to the nearest 100 ps code, breaking ties toward the faster
  code. Each monitor models the average of 21 co-located equal-delay
  stages with independent mismatch.
* **Any code** (`oracle_pass`) counts samples for which a full timing
  analysis finds a passing 100 ps code. It sets an upper bound on clock
  selection. For regional variation on `tile_joint2`, 343 samples had
  crossed bounds and another 31 lost all codes to source error or grid
  resolution. A monitor cannot recover these cases with this clock.
* **A veto based on monitor spread** (`four_guard` in the JSON) scales
  nominal lower bounds by the slowest quadrant ratio and the upper bound
  by the fastest. It takes the faster of the middle codes or declines to
  launch if no code remains. On mixed `tile_clone_robust` samples, it
  rejects 49, passes 460 and still misses hold in three. Four averages
  cannot bound every local path. A system using such a veto needs an
  independent fallback for rejected settings.

For each controller, `failed_checks` counts all violated limits.
A single sample can violate several. `rejected_with_code` counts cases
where the monitor declined to launch but a full timing analysis found a
code. No controller reads the perturbed timing bounds.

## Delay and clock model

The [routed graph](../balance/README.md#timing-and-rejection-checks)
supplies separate rise and fall arcs. Each active cell gets one positive
multiplier at its DEF placement origin, reused on all its paths,
transitions, waves and corners. This scales combinational and clock
buffer delays, clock-to-Q, signed setup and hold, and the high and low
clock width requirements. A shared clock segment contributes the same
shift to every leaf below it. Wire delays and nominal slews stay fixed.
There is no time-varying supply noise, slew recalculation or analog
pulse model.

The `+x` and `+y` gradients vary linearly from −5% to +5% across the die.
The negative directions reverse the slope. Random cases use zero-mean
Gaussian fractional changes with seed 9421. Common, independent and
regional each use 5% standard deviation in one term. Mixed adds 5%
common, 2% regional and 2% independent components. The regional field
weights shared samples on a 50 µm square grid by
`exp(−distance² / (50 µm)²)`. Normalizing each weight vector to unit
length keeps variance constant near the die edges. The grid and common
draws repeat across layouts. Independent mismatch follows each layout's
sorted instance list.

The [two-cycle screen](../timing/README.md) retains 20 ps uncertainty
per check and 20 ps guard at internal outputs. The
[directional pulse diagnostic](../../wave-physical/gate/inertial/README.md)
uses the rescaled OpenSTA arcs and requires a positive quiet margin.
For a one-input gate, it pairs each input transition with the opposite
transition of the following wave. For other gates it uses the full
arrival spread and worst input wire spread. These bounds can include
unsensitized transitions. The 50% duty clock must also pass both pulse
checks on every flop.

`bounds_ps` gives minimum periods for every check except hold, which
gives a maximum. `replay_aperture_ps` repeats the endpoint calculation
with negative effective setup or hold requirements clipped to zero as
in replay. The two conventions agree for the SS step examples.
`codes_ps` applies [source guards](../calibration/README.md) of
5 ps plus 1,000 ppm, rounded up on each full and half period, on the
100–25,600 ps grid in 100 ps steps. `fine_codes_ps` repeats the test in
50 ps steps. The spatial model propagates clock perturbations directly.
The [bounded sweep](README.md) uses a separate skew allowance.

## Reproduce the results

From `wave-eda`, check the saved grid choices, controller totals and
fixtures with Python 3.10+. Graph and field fixtures require NumPy.

```sh
python3 -B -m unittest variation.test_spatial
```

For a fresh sweep, set up [OpenSTA and SKY130HD](../../wave-physical/README.md)
and use the completed physical trials with NumPy. Each command prints
JSON including the seed, variation parameters, input hashes and corner
results. Compare `corners` with the linked reports above.

```sh
trials=../wave-physical/build/trials
python3 -B -m variation.spatial "$trials/tile_joint2" --periods 4800 3100 18200
python3 -B -m variation.spatial "$trials/tile_clone_robust" --periods 4500 2900 17300
python3 -B -m variation.spatial "$trials/tile_cm2700" --top tiledcompact_wave --periods 2800 1800 10700
python3 -B -m variation.spatial "$trials/tile_cm3100" --top tiledcompact_wave --periods 3200 2100 12400
python3 -B -m variation.spatial "$trials/tile_compact_robust" --top tiledcompact_wave --periods 3800 2300 14100
```
