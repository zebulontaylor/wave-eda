# Stress the two-cycle dot product and tile

[stress.py](stress.py) launches a new packed input every clock through the
routed network. Two edges later it checks each ten-bit dot product against
the unsigned sum of four nibble products. A 2×2 tile has 64 input bits and
four row-major sums, so every launch checks 40 D pins. The [csa2 CUDA
run](results/csa2_stress.json) used the same 6,144 streams of 256 consecutive
words at both settings. Each setting covered 1,572,864 launches and
15,728,640 bit captures with zero wrong samples, aperture violations or
queue overflows.

The [csa5 layout](results/csa5_stress.json) passed the first 1,024 streams
at three separate clock settings. Each point covered 262,144 launches
and 2,621,440 bit captures.

| Trial | Corner and period | Minimum observed setup slack | Minimum observed hold slack |
| --- | --- | ---: | ---: |
| csa2 | TT 3000 ps | 231.688 ps | 190.892 ps |
| csa2 | FF 2000 ps | 415.437 ps | 62.204 ps |
| csa5 | TT 3200 ps | 303.350 ps | 573.244 ps |
| csa5 | FF 2000 ps | 202.591 ps | 385.601 ps |
| csa5 | SS 12800 ps | 771.909 ps | 617.406 ps |

Each D transition is checked against the adjacent receiver edges using its
polarity and the pin's clock insertion delay. The aperture adds 20 ps of
uncertainty to each setup and hold requirement and clamps negative margins
to zero. A transition exactly at capture fails even with zero hold margin.
The observed minima apply to these digital traces only. See the separate
[VCS comparisons](results/README.md) for checks against gate simulation on
the original 10,000-word stream.

## Check the clock tolerance

Use a fixed-period [gate export with calibrated presets](../../wave-physical/gate/README.md#check-the-sensors-clock-presets).
From `wave-eda/`, set `trial` to the matching directory and run the
following command after the [CUDA build](README.md).

```sh
trial=../wave-physical/build/gate/tile_joint2
python3 -B replay/stress.py "$trial" --trial-periods \
  --streams 128 --words 128 --batch 32 --capacity 1040 \
  --jitter-ps 5 --drift-ppm 1000 --output build/stress/guards.json
```

The command reads the two-cycle periods from `cases.json`. For a combined
[controller bench](../../wave-physical/closedloop/README.md) it reads the
presets from `table.json` after checking its hash against the manifest. For each
period T in ps, the guard is `5 + ceil(0.001 × T)` ps. The nominal, short
and long tests each use a constant period. They do not vary jitter between
successive edges. Each of the nine settings exercises the same 16,384
launches. That gives 655,360 bit captures per tile setting and 163,840 per
dot-product setting. All settings below passed. The last column gives the
minimum observed setup and hold slack across all nine settings in ps.

| Trial | TT (ps) | FF (ps) | SS (ps) | Setup / hold (ps) |
| --- | ---: | ---: | ---: | ---: |
| [tile_joint2](results/tile_joint2_stress.json) | 4800 ± 10 | 3100 ± 9 | 18200 ± 24 | 589.302 / 274.362 |
| [tile_clone1](results/tile_clone1_stress.json) | 3700 ± 9 | 2400 ± 8 | 14000 ± 19 | 370.077 / 180.689 |
| [tile_clone_robust](results/tile_clone_robust_stress.json) | 4500 ± 10 | 2900 ± 8 | 17300 ± 23 | 549.055 / 326.463 |
| [mix4](results/mix4_stress.json) | 3400 ± 9 | 2100 ± 8 | 13100 ± 19 | 327.615 / 225.210 |
| [compact_mix1](results/compact_mix1_stress.json) | 2700 ± 8 | 1700 ± 7 | 10400 ± 16 | 275.940 / 166.554 |
| [compact_greedy](results/compact_greedy_stress.json) | 2900 ± 8 | 1800 ± 7 | 10800 ± 16 | 352.855 / 235.896 |
| [tile_cm2700](results/tile_cm2700_stress.json) | 2800 ± 8 | 1800 ± 7 | 10700 ± 16 | 302.838 / 129.449 |
| [tile_cm3100](results/tile_cm3100_stress.json) | 3200 ± 9 | 2100 ± 8 | 12400 ± 18 | 467.299 / 203.163 |
| [tile_skew3_hold](results/tile_skew3_hold_stress.json) | 4800 ± 10 | 3200 ± 9 | 18000 ± 23 | 1247.178 / 180.755 |
| [tile_compact_robust](results/tile_compact_robust_stress.json) | 3800 ± 9 | 2300 ± 8 | 14100 ± 20 | 378.548 / 324.003 |
| [tile_cskew1](results/tile_cskew1_stress.json) | 4000 ± 9 | 2500 ± 8 | 15300 ± 21 | 539.947 / 348.638 |
| [tile_area52](results/tile_area52_stress.json) | 2900 ± 8 | 1900 ± 7 | 11100 ± 17 | 289.321 / 108.345 |
| [tile_cskew2_fixed](results/tile_cskew2_fixed_stress.json) | 3500 ± 9 | 2220 ± 8 | 13330 ± 19 | 633.089 / 65.275 |
| [tile_cm3100 with OCV presets](results/auto_tile_cm3100_ocv_stress.json) | 3100 ± 9 | 2000 ± 7 | 12500 ± 18 | 269.299 / 304.163 |

The OCV row uses the periods selected under on-chip variation
constraints in `auto_tile_cm3100_ocv/table.json` with the nominal corner
SDFs. See the [spatial delay tests](results/README.md#replay-a-spatial-delay-failure)
for runs that also change cell delays.

These streams supply words at the launch registers. Use the separate
[input timing check](../../wave-physical/gate/launch.py) to verify the
bench's half-period input drives against a skewed launch clock tree.
The `tile_skew3_hold` and `tile_cskew2_fixed` periods were set manually
to accommodate those drives. In particular, 2220 and 13330 ps require
finer steps than the 100 ps calibration grid.

## Reproduce the run

From `wave-eda/`, use the [CUDA and importer setup](README.md) and the
[gate export](../../wave-physical/gate/README.md#run-a-routed-arithmetic-trial)
for each selected trial. No VCS log is needed for these new streams.

```sh
make -C replay cuda
python3 -B replay/stress.py ../wave-physical/build/gate/csa2 \
  --output build/stress/csa2_stress.json
python3 -B replay/stress.py ../wave-physical/build/gate/csa5 \
  --streams 1024 --tt-ps 3200 --ff-ps 2000 --ss-ps 12800 \
  --output build/stress/csa5_stress.json
```

Stream `i` uses Python's `Random(239817 + i)` by default. In each group of
eight streams, six use independent 32-bit dot-product or 64-bit tile inputs.
The seventh complements every even-indexed word on the next launch. The eighth alternates all
operand nibbles between values in {0, 1} and {14, 15}. Each stream starts
from unknown state and drains after its last word. The default GPU buffer
budget is 2,048 MiB. Reduce `--batch` or `--memory-mib` to limit concurrent
streams without changing the stimulus. The per-signal event capacity
defaults to `8 × words + 16` for tiles and `4 × words + 16` for dot products.
Some tile signals overflowed 528 slots for 128 words. The tolerance tests
use 1,040 slots and reject any overflow.

The command exits nonzero on a wrong capture, aperture violation or queue
overflow. To exercise the wrong launch index on `csa2`, append
`--streams 11 --words 32 --batch 8 --tt-ps 9000` and choose a separate
output file. TT gives 1,516 wrong bit samples with no aperture errors.
Inspect `first_sample_error` for the stream, launch, pin and nearby events
in femtoseconds. On a sample or aperture error the checker also runs the
first failing stream on CPU and compares its full receiver queues with CUDA.

## Check a delayed launch bank

[The paired experiment](skew.py) uses the same 2,048 distinct words on
[tile_cm3100](results/skew_tile_cm3100.json) and [tile_r3](results/skew_tile_r3.json).
None of the words occurs in the 10,000-word VCS stream. Each operating
point uses eight 256-word streams in batches of four. CPU and CUDA must
agree on every pin transition and the transition and cancellation counts.

The table gives the smallest receiver setup and hold margins and the
smallest launch input hold margin, in ps, over two simulations per entry.
Both layouts passed at both settings. The periods are the
[calibrated presets](results/README.md#check-clocks-selected-by-the-controller).

| Layout | Corner | Period (ps) | ±2% setup / hold | ±5% setup / hold | ±5% input hold |
| --- | --- | ---: | ---: | ---: | ---: |
| tile_cm3100 | TT | 3100 | 423.227 / 484.554 | 256.192 / 373.304 | 1485.188 |
| tile_r3 | TT | 3000 | 267.163 / 657.864 | 101.197 / 544.285 | 286.253 |
| tile_cm3100 | FF | 2000 | 175.751 / 301.844 | 65.429 / 230.050 | 958.106 |
| tile_r3 | FF | 1900 | 125.588 / 390.402 | 19.794 / 319.027 | 143.008 |
| tile_cm3100 | SS | 12500 | 1591.105 / 817.017 | 916.980 / 406.339 | 6016.013 |
| tile_r3 | SS | 12400 | 1424.383 / 1144.936 | 740.420 / 729.073 | 1253.335 |

Each late case lengthens the launch clock path above a common insertion
floor, clock-to-Q, logic and wire delays by the listed percentage. The
floor is the earliest nominal clock insertion rounded down to whole ps
minus 1 ps. Launch clocks move another 20 ps later and the source runs
at its shortest period. Early cases reverse these changes and use the
longest period. Each source error is 5 ps plus 1000 ppm rounded up to
whole ps. External input wires move against the internal change.
Each input check covers both D polarities, using the half-period drive
from capture bit zero. These synthetic runs use constant periods and
nominal setup and hold requirements with 20 ps uncertainty. The
[static checks](../../wave-lab/reports/calibration/robust/validation/README.md)
cover independent source errors and more paths.

### Probe additional clock skew

The `extra` cases repeat the ±5% simulations with a further shift of
5% of the largest absolute launch offset from capture bit zero. This
deliberately counts some clock variation twice. At FF on `tile_r3` the
extra 36.965 ps of late skew produces **two setup violations** at
`d00_184_/D` while every sampled bit still matches. On stream 4,
launch 99, bit 7 rises 28.829 ps before capture. Its 46 ps requirement
leaves −17.171 ps. Both failing waveforms are in `witnesses`.
Using the next 100 ps code, 2000 ps at FF, restores 182.829 ps of
observed setup margin at the short extreme. SS passes this stimulus
despite a negative static setup bound under the extra shift.

To reproduce, keep the matching combined exports in
`../wave-physical/build/gate/auto_<layout>_ocv` and run from `wave-eda`.

```sh
make -C replay cuda
for layout in tile_cm3100 tile_r3; do
    python3 -B -m replay.skew --layout "$layout" \
        --output "build/continuous/skew_$layout.json"
    cmp "replay/results/skew_$layout.json" "build/continuous/skew_$layout.json"
done
python3 -B -m unittest replay.test_skew
```

The command returns nonzero on a failed ordinary or fallback case.
The extra-shift diagnostic records failures without rejecting a preset.
The offline tests bind the archived inputs, corner SDFs, pin logs,
calibration times and the two FF witnesses.
