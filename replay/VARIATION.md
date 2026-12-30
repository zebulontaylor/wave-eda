# When the next wave arrives early

The [routed `tile_joint2` replay](results/variation_tile_joint2.json) shows a
two-cycle failure in the slow corner (SS) at 18,200 ps. Reducing cell delays
by 5% above the die midpoint lets a new launch overwrite the previous
result. A shorter period fixes this case. With the lower half also 5%
slower, two receivers need incompatible periods.

## Isolate the overwrite

Launch `0xbfffffffffffffff` followed by `0x7fffffffffffffff`. The upper
32 bits encode columns and the lower 32 bits rows. Bit 16 of the packed
output should be 1, then 0. Repeating the first input keeps the bit high.
The table gives the time of the second word's falling edge at `_2096_/D`
relative to capture of the first word. The error counts cover the full
10,000-word stream, 400,000 sampled bits per row.

| SS field | Period (ps) | Fall relative to capture (ps) | Wrong bits | Setup or hold violations |
| --- | ---: | ---: | ---: | ---: |
| Nominal | 18,200 | +862.105 | 0 | 0 |
| Upper −5% | 18,200 | −90.859 | 5 | 19 |
| Upper −5% | 17,700 | +409.141 | 0 | 0 |
| Upper −5% | 17,650 | +459.141 | 0 | 0 |
| Upper −5%, lower +5% | 17,650 | +459.141 | 91 | 85 |

At 18,200 ps the [CAE VCS failure](results/synthetic_ss18200.json) agrees
with CPU and CUDA replay through launch 142 on edge 144. D fell at
2,672,878,147 fs, before capture at 2,672,969,006 fs. The bench stopped
on the first wrong Q. At [17,650 ps](results/synthetic_ss17650.json) the
same modified SDF passed, with agreement on all 509,561 D transitions
and 400,000 captures. Each run starts at a fixed period. To change a
setting in use, drain the tile before switching.

The [static screen](../variation/results/spatial_tile_joint2.json) allows
17,597–17,716 ps for the upper-only change. With 5 ps jitter and 1,000 ppm
drift, a 17,700 ps source can reach 17,723 ps. The 100 ps grid has no
guarded setting. A source with 50 ps steps can select 17,650 ps. Both
fixed extremes, 17,627 and 17,673 ps, also passed CPU and CUDA replay.
This tests a finer clock setting with the field known. We kept the
[delay sensor](../calibration/README.md) unchanged. An
[arithmetic self-test](TRAINING.md) can detect some mismatches the sensor
misses.

## Why one period cannot always compensate

For the split field, [18,200 ps](results/split_ss18200.json) fails on
launch 142 and [18,000 ps](results/split_ss18000.json) on launch 1264.
Two isolated input changes explain why. Hold each operand for three
launches to start from settled data. Measure delay from the second
operand's first launch edge, adjusted for the receiver clock insertion.

* Bit 16 falls after 18,109.141 ps with the pair above. Capturing the
  prior operand one period later requires `T < 18109.141 ps`.
* Change from `0x7a734c02f7997401` to `0xfa7c8182f7f966a9`. The second
  result needs bit 38 high. Its D pin `_2134_/D` is low from 28,431.123
  to 36,357.846 ps. Within the nominal SS range of 17,660–18,650 ps,
  two-cycle capture of the new word requires `2T > 36357.846 ps`.

These demands conflict even before setup and hold allowances. The late
bit rises 357.846 ps after its edge at 18,000 ps.

## Compare layouts under the same split

The following three layouts each passed 28 CPU and CUDA tests on the
same 10,000 inputs. The SS preset links to the CAE VCS comparison for
the split field. The last columns show the smallest observed slack at
that preset with the receiver requirements scaled.

| Layout | Split SS static window (ps) | SS preset (ps) | Setup (ps) | Hold (ps) |
| --- | ---: | ---: | ---: | ---: |
| [`tile_cm3100`](results/variation_tile_cm3100.json) | [12,106–12,593](../variation/results/spatial_tile_cm3100.json) | [12,400](results/split_cm3100_ss12400.json) | 738.569 | 547.217 |
| [`tile_cm2700`](results/variation_tile_cm2700.json) | [Empty](../variation/results/spatial_tile_cm2700.json) | [10,700](results/split_cm2700_ss10700.json) | 353.805 | 178.130 |
| [`tile_clone_robust`](results/variation_tile_clone_robust.json) | [16,859–17,523](../variation/results/spatial_tile_clone_robust.json) | [17,300](results/split_clone_ss17300.json) | 883.241 | 318.537 |

The 12,400 ps setting on `tile_cm3100` keeps its 12,382–12,418 ps
source range inside the static window. At `tile_cm2700`, setup needs
at least 10,650 ps and hold allows at most 10,624 ps. The directional
pulse screen also needs 11,158 ps. The passing replay uses maximum
SDF delays and specific transitions. It cannot rule out earlier paths
or a pulse lost on a different input sequence.

## Reproduce the experiment

From `wave-eda`, use the [replay setup](README.md) and the original
[routed gate trial](../../wave-physical/gate/README.md). Set `RUN` to
its nominal CAE log directory. The first command checks the saved
observations without a GPU or the physical builds.

```sh
python3 -B -m unittest replay.test_variation
make -C replay cuda
python3 -B replay/variation.py ../wave-physical/build/gate/tile_joint2 \
  --logs "$RUN" --cuda --witnesses --ss-ps 17700 17650 17627 17673 \
  --output build/variation/tile_joint2.json
```

The last command writes all 32 points and exits 1 for the deliberately
failing cases. Exit 2 indicates invalid inputs, overflow or disagreement
between simulators. Omit `--logs` to regenerate the inputs without comparing
nominal traces to VCS, or `--cuda` to run only on CPU. The [separate gate
exports](../../wave-physical/gate/derate.py) use the same SDF transform for
the CAE comparisons. No generated SDF replaces an original.

To replay the compact tile, run the following command. The optional
`--ss-ps` arguments add separate fixed periods for both stepped fields.

```sh
python3 -B replay/variation.py ../wave-physical/build/gate/tile_cm3100 \
  --cuda --ss-ps 12382 12418 --output build/variation/tile_cm3100.json
```

For `tile_cm2700` use `--ss-ps 10684 10716`. For `tile_clone_robust` use
`--ss-ps 17277 17323` and `--logs` with that trial's nominal log directory.
Change the trial and output paths accordingly.

## Delay model

[variation.py](variation.py) scales every cell IOPATH using its DEF
placement origin, including clock buffers and clock-to-Q. A cell keeps one
factor for both polarities, every conditional arc and every launch. The
transform rounds to the nearest fs, with ties up. Interconnect stays fixed.
The `upper` field changes cells above half the die height. The `split` field
adds the opposite change below or on that line. Each `x` or `y` gradient
runs linearly between −5% and +5% at opposite die edges, in either direction.

The replay scales signed setup and hold requirements before rounding up
to ps, then adds 20 ps uncertainty and clamps negative budgets to zero.
The CAE checker uses nominal budgets on the same propagation SDF. The
summary also records `nominal_aperture_errors` where the budgets differ.
In `first_aperture_error`, `bit` is the new logic value. The receiver name
is in `pin`. These synthetic fields test sensitivity on one extracted RC
network per layout. Passing a stream does not bound other inputs, analog
pulse rejection, cycle-to-cycle jitter or manufacturing yield.
