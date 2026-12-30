# Test a tile preset with known inputs

An arithmetic self-test caught a next-wave overwrite at 18,200 ps in
[`tile_joint2`](results/training_tile_joint2.json). With the upper half's
cell delays reduced by 5%, requiring four matching clock settings on
each side moved the period to 17,700 ps. All held-out words then matched.
Even so, the [static bound](../../wave-lab/reports/variation/README.md)
ends at 17,716 ps. The source can reach 17,723 ps. Use the test to reject
bad settings. A pass cannot certify timing.

## How the sweep works

[training.py](training.py) emulates startup on the CPU. Hold the sensor
reading at rising `00` and falling `11`, which requests preset 3 in the
[clock table](../calibration/README.md). The SS propagation model changes
between experiments. The selector sees only the preset period and the
arithmetic comparison results.

1. Sweep 41 periods in 100 ps steps from 2 ns below the preset to 2 ns
   above it. Start each test from unknown state. Launch the first 256
   [gate-bench words](cases.py) on consecutive clocks, including full-scale,
   walking-bit, alternating and seeded pseudorandom patterns.
2. Compare all 40 bits on edge `n` with the four sums for launch `n − 2`.
   Replay **infers Q** from receiver D immediately before the local edge.
   Unknown values and exact-edge transitions fail the comparison.
3. Require one contiguous set of passing periods with a failing test on
   each side. Trim the specified number of codes from each end. Keep the
   remaining period nearest the preset. If the bracket is missing, split
   or empty after trimming, keep launches disabled.

The [existing controller](../../wave-array/calibration/README.md) requests
one of three presets. Running this sweep in hardware would need a
programmable clock interface, a pattern generator and a result checker.
Drain the tile before each change, wait for lock and discard test results.
Budget 41 × (256 + 2) clock cycles for the tests, about 192.52 µs for
`tile_joint2`, excluding sensor, switching, lock and handshake time.

## Where training missed a failure

The last three columns give the period in ps and the number of wrong
**held-out bits at that period** for `tile_joint2`. Signs give the change
in cell delay above and below the die center. The [spatial model](variation.py)
keeps wires unchanged. The guard counts matching neighbors required on
**each** side.

| Upper / lower | Passing training codes (ps) | Preset | Guard 1 | Guard 4 |
| --- | ---: | ---: | ---: | ---: |
| Unchanged | 17,000–19,000 | 18,200 / 0 | 18,200 / 0 | 18,200 / 0 |
| −5% / 0 | 17,000–18,100 | 18,200 / 1 | 18,000 / 0 | 17,700 / 0 |
| −5% / +5% | 17,800–18,100 | 18,200 / 2 | 18,000 / 2 | Disabled |
| +5% / −5% | 17,500–18,500 | 18,200 / 5 | 18,200 / 5 | 18,100 / 0 |
| +5% / 0 | 17,500–19,500 | 18,200 / 0 | 18,200 / 0 | 18,200 / 0 |

With no guard, the upper −5% case selects 18,100 ps. The held-out bits
match there, but a hold check fails. At the long limit of 18,124 ps,
one bit is wrong. Even four neighbors can miss errors. On
[`tile_clone1`](results/training_tile_clone1.json) with upper +5%, the
selected 14,100 ps returns a zero instead of a one at `d11_507_/D` on
stream 3, launch 22. Every transition passes the aperture checks there.

On [`tile_clone_robust`](results/training_tile_clone_robust.json), the
17,300 ps preset gave zero held-out sample or aperture errors under all
five fields at 17,277, 17,300 and 17,323 ps. Guard 4 changed only the
upper −5% case, to 17,200 ps.

## Reproduce the comparison

From `wave-eda`, use the [replay setup](README.md) with the original
gate export and the adjacent trial's routed DEF and netlist.

```sh
make -C replay cpu
trial=tile_joint2
python3 -B replay/training.py "../wave-physical/build/gate/$trial" \
  "../wave-lab/reports/calibration/$trial/table.json" > build/continuous/training.json
python3 -B -m unittest replay.test_training
```

The JSON includes failing settings. The command exits successfully when
the experiment completes. A queue overflow aborts the run.
`training_bit_errors` starts at `first_ps` and advances by `step_ps`.
`selected_ps_by_guard` records the choices before validation.

For each distinct choice and the preset, `holdout` records 2,176 fresh
launches at the nominal, short and long periods in separate runs.
The offsets are 5 ps plus 1,000 ppm rounded up. Stream 0 walks a zero
through each active row and column pair with the other pair idle.
Streams 1–16 use [stress patterns](STRESS.md) 0–15 with seed 623017.
Each stream has 128 words. The separate aperture check scales the signed
setup and hold requirements with the receiver cell, rounds up to ps
and includes 20 ps uncertainty. These synthetic tests exclude cycle-to-cycle
jitter, analog pulse rejection and metastability.
