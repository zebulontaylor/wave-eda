# Continuous replay comparisons

Each point uses 10,000 consecutive launches. The CPU and CUDA queues
matched the listed VCS D transitions, capture times, launch IDs, expected
bits and observation ends. No run in this table overflowed. The last
column counts **words** that would disagree if we selected the other
latency on the 9,998 overlapping edges at each point.

| Routed export | Two-cycle periods (ps) | One-cycle control (ps) | D changes | Bit captures | Wrong-index mismatches per point |
| --- | --- | --- | ---: | ---: | ---: |
| [Parity](parity.json) | TT 900, FF 570, SS 3576 | TT 2000 | 28,186 | 40,000 | 5,035 |
| [Carry-save csa2](csa2.json) | TT 3000, FF 2000 | TT 9000 | 191,362 | 300,000 | 9,920 |
| [csa2 at a longer interval](csa2_3050.json) | TT 3050 | — | 65,642 | 100,000 | 9,920 |
| [Carry-save csa4](csa4.json) | TT 3200, FF 2000, SS 12450 | — | 314,960 | 300,000 | 9,920 |
| [Carry-save csa5](csa5.json) | TT 3200, FF 2000, SS 12800 | — | 306,986 | 300,000 | 9,920 |
| [2×2 tile](tiled2_gate.json) | TT 3580, FF 2300 | — | 606,742 | 800,000 | 9,920 |
| [tile_joint2](tile_joint2.json) | TT 4800, FF 3100, SS 18200 | — | 1,347,305 | 1,200,000 | 9,920 |
| [tile_clone1](tile_clone1.json) | TT 3700, FF 2400, SS 14000 | — | 1,281,989 | 1,200,000 | 9,920 |
| [tile_clone_robust](tile_clone_robust.json) | TT 4500, FF 2900, SS 17300 | — | 1,013,417 | 1,200,000 | 9,920 |
| [mix4](mix4.json) | TT 3400, FF 2100, SS 13100 | — | 226,020 | 300,000 | 9,920 |
| [compact_mix1](compact_mix1.json) | TT 2700, FF 1700, SS 10400 | — | 224,002 | 300,000 | 9,920 |
| [tile_cm2700](tile_cm2700.json) | TT 2800, FF 1800, SS 10700 | — | 882,701 | 1,200,000 | 9,920 |
| [tile_skew3_hold](tile_skew3_hold.json) | TT 4800, FF 3200, SS 18000 | — | 863,179 | 1,200,000 | 9,920 |
| [tile_cm3100 fallback](tile_cm3100_fallback.json) | — | TT, FF and SS 24300 | 666,527 | 1,200,000 | 9,920 |
| [tile_area52](tile_area52_fixed.json) | TT 2900, FF 1900 and 1800, SS 11100 | — | 896,326 | 1,600,000 | 9,920 |
| [tile_cskew2 fixed](tile_cskew2_fixed.json) | TT 3500, FF 2220, SS 13330 | — | 871,959 | 1,200,000 | 9,920 |

The two-cycle periods are corner-specific. The manually chosen
`tile_cskew2` FF and SS periods are outside the 100 ps calibration grid.
Input hold slack at 13330 ps is only 3.769 ps under the
[launch timing check](../../../wave-physical/gate/launch.py).
These runs check propagation and sampling for the supplied stimulus. See the
[arithmetic study](../../../wave-lab/reports/arithmetic/README.md)
for the margin checks, the clocking assumptions and the limits of each
layout. The [randomized stress test](../STRESS.md) runs separately.

Use the [replay commands](../README.md#compare-routed-signals-with-vcs)
with the matching trial and gate logs. The JSON files include SDF and
per-pin log hashes. Each replay also exercises the delayed-event and
pulse fixtures, excluded from the table. Only entries with
`checked_vcs: true` compare against external logs.

## Check clocks selected by the controller

The [calibrated runs](../README.md#check-the-calibrated-tile) read the
source clock from each VCS calibration trace. CPU and CUDA matched all
recorded D transitions and all 1,200,000 bit captures per tile across
three corners. The first capture times are
absolute, measured from simulation start. They include the observed
startup, two periods and the SDF clock path to each receiver.

| Tile | D changes | TT first captures (fs) | FF first captures (fs) | SS first captures (fs) |
| --- | ---: | ---: | ---: | ---: |
| [tile_joint2](auto_tile_joint2.json) | 1,347,305 | 385752824–385784298 | 379812151–379835990 | 445583318–445710992 |
| [tile_clone_robust](auto_tile_clone_robust.json) | 1,013,417 | 386511045–386553216 | 379216535–379248985 | 439774431–439939758 |
| [tile_cm2700](auto_tile_cm2700.json) | 882,701 | 377542963–377583985 | 373253466–373284378 | 418212178–418373788 |
| [tile_cm3100](auto_tile_cm3100.json) | 666,527 | 378556980–378588503 | 374913123–374937364 | 420319657–420439282 |
| [tile_cskew1](auto_tile_cskew1.json) | 775,337 | 383643819–383661264 | 376740955–376754674 | 441561943–441624407 |
| [tile_cm3100 with OCV presets](auto_tile_cm3100_ocv.json) | 666,527 | 380006980–380038503 | 374563123–374587364 | 421069657–421189282 |
| [tile_r3 with OCV presets](auto_tile_r3_ocv.json) | 883,681 | 378141673–378158920 | 373939171–373952922 | 419806865–419866470 |

Each run checked 64 launch clocks and 40 receivers. The receiver model
matched all 177,286 Q changes per corner, including drain and restart.
Each corner also passed the four restart words, adding 160 bit captures.
The on-chip variation (OCV) constraints changed the `tile_cm3100` TT,
FF and SS periods from 3200, 2100 and 12400 ps to 3100, 2000 and 12500 ps.
Both sets used the same nominal corner delays. The fallback in the
fixed-period table captures after one 24300 ps interval.
The [calibration study](../../../wave-lab/reports/calibration/README.md)
describes the sensor and source assumptions.

The [three additional launch buffers](../../../wave-lab/reports/calibration/robust/validation/README.md)
in `tile_r3` move its launch clocks later than the capture clock of
bit zero by 1079–1118 ps at TT, 711–739 ps at FF and 4442–4585 ps at
SS. The bench still drives the next input half a period after that
capture clock. See the [skew test](../STRESS.md#check-a-delayed-launch-bank)
for the effect on input hold and receiver setup.

## Check smaller calibrated designs

The [custom binary dot product](auto_binary_dot.json) uses 10,000
supplied input and answer pairs per corner. The [Hamming test](auto_hd25cbm.json)
uses the built-in seeded stream. Both matched every D and Q transition
and every captured bit on CPU and CUDA. Each corner repeats four words
after recalibration. The capture counts exclude those four.

| Block | TT / FF / SS periods (ps) | D changes | Bit captures | Q changes | Other latency mismatches per corner |
| --- | --- | ---: | ---: | ---: | ---: |
| Binary dot product | 2900 / 1900 / 11300 | 89,773 | 120,000 | 59,739 | 9,034 |
| Hamming distance | 900 / 500 / 3300 | 123,657 | 240,000 | 119,082 | 9,840 |

The [raw-clock Hamming bridge](raw_hd25cbm_idle.json) also matched
30,052 bus reads across the three corners. These include repeated
final words during drain and four restart reads at each corner.
The idle reload reached every launch flop after its final pre-stop
edge. See the [replay commands](../README.md#check-a-custom-design).

## Replay a spatial delay failure

Follow the [gate export and VCS commands](../../../wave-physical/gate/README.md#reproduce-a-spatial-delay-failure)
and set `TRIAL` to the modified gate directory and `RUN` to its log
directory. For the failed 18,200 ps point, run from `wave-eda/`.

```sh
python3 -B replay/continuous.py --trial "$TRIAL" --logs "$RUN" \
  --cuda --apertures --stopped --output build/continuous/stopped.json
```

Expect exit 1, `reproduced_failure: true` and no trace errors. The
[upper-region speedup](synthetic_ss18200.json) matches all 2,048 D
changes and 5,720 sampled bits through the stop. One bit was wrong.
At [17,650 ps](synthetic_ss17650.json) omit `--stopped` for the successful
run. All 509,561 transitions and 400,000 bit captures matched.

The split field fails at [18,200 ps](split_ss18200.json) and
[18,000 ps](split_ss18000.json). At 18,000 ps the first setup violation
occurs on launch 384. The first wrong bits arrive on launch 1264, with
bit 38 sampled 70 fs before bit 37. CPU and CUDA matched all 59,838 D
changes and 50,600 captures through the stop. See the [delay
study](../VARIATION.md) and [input-only training test](../TRAINING.md)
for what clock adjustment can recover.

Other layouts passed the same split-field test at their own SS
presets. Each checked 400,000 bit captures. The observed slacks in the
table use the original setup and hold budgets.

| Layout | Period (ps) | D changes | Setup / hold (ps) |
| --- | ---: | ---: | ---: |
| [tile_clone_robust](split_clone_ss17300.json) | 17300 | 386,487 | 884.241 / 317.537 |
| [tile_cm2700](split_cm2700_ss10700.json) | 10700 | 333,721 | 384.805 / 179.130 |
| [tile_cm3100](split_cm3100_ss12400.json) | 12400 | 246,649 | 771.569 / 547.217 |
| [tile_cm3100](split_cm3100_ss12500.json) | 12500 | 246,649 | 971.569 / 447.217 |

## Pulse cancellation inside a static window

In the [Hamming-distance counterexample](hdall50.json), the receiver
expected zero at 831,175,309 fs on launch 198. Both engines and the
[VCS probes](../../../wave-physical/gate/README.md#trace-a-filtered-pulse)
showed that `wp_delay_0_0/A` fell at 828,345,750 fs and rose at
829,698,984 fs. Its 1,353,234 fs low pulse ended 132,295 fs before
the cell's 1,485,529 fs falling delay expired. The output stayed high.

The eight traces agree up to the VCS stop, with 648 D changes and 1,592
bit captures. A probe run matched all 340 internal and receiver events.
The prediction of 53 wrong bits over the entire stream comes from the
CPU and CUDA engines. VCS stopped at the first error. To replay the full
stream from the manifest, expect exit 1 from the following command in
`wave-eda/`.

```sh
python3 -B replay/continuous.py --cuda --trial ../wave-physical/build/gate/hdall50_trace \
  --case ss_3900 --output build/continuous/hdall50.json
```

## Replay throughput

For 256 independent carry-save streams of 128 words, CUDA processed
466,617 words/s including packing, transfers and decoding. Eight CPU
threads processed 400,118 words/s. For one long stream, one CPU thread
finished 4.16× faster than CUDA. These numbers describe the replay
software. The routed circuit's clock period sets its hardware throughput.

| Workload | One CPU thread (ms) | Eight threads (ms) | CUDA (ms) | CUDA vs. fastest CPU |
| --- | ---: | ---: | ---: | ---: |
| [csa2, 256 × 128](benchmark_csa2.json) | 196.64 | 81.90 | 70.22 | 1.17× |
| [csa2, 1 × 10,000](benchmark_single.json) | 74.87 | — | 311.62 | 0.24× |
| [Parity, 512 × 256](benchmark_parity.json) | 234.53 | 144.19 | 127.78 | 1.13× |
| [tile_cm2700, 64 × 128](benchmark_tile_cm2700.json) | 245.99 | 132.98 | 91.66 | 1.45× |
| [tile_cm3100, 64 × 128](benchmark_tile_cm3100.json) | 189.10 | 99.64 | 72.99 | 1.37× |

Each time is the median of seven warmed rounds using the same binary
words and full D-pin output. For the batched csa2 case, median packing
took 16.49 ms and CUDA output decoding took 33.54 ms. The median CUDA
call took 16.80 ms including allocation, 2.46 ms host-to-device transfer,
10.53 ms kernels and 0.91 ms device-to-host transfer. Component medians
need not sum to the total median. SDF loading and stimulus generation
are timed separately. Verification is outside the timed calls. The
[benchmark](../benchmark.py) checks every captured bit against the
expected arithmetic and compares pin queues across all backends.

Each compact tile workload checked 327,680 captured bits per round.
For `tile_cm3100`, CUDA replayed 112,236 tile words/s including host
packing, transfer and decoding. The median native call took 19.35 ms,
including 12.95 ms in kernels, 1.57 ms for host-to-device transfer
and 1.24 ms for returning queues. Eight CPU threads replayed 82,218
words/s. The machine was shared with other workloads. Use the same inputs and batch size
to compare timings on your system.

The shared workstation used a Ryzen 7 8845HS, an RTX 4060 Laptop GPU,
G++ 14.4.1, CUDA 13.0 and Python 3.10.13. The importer used GPURTL readers
from checkout `dbf8400`. The CAE runs used VCS `Y-2026.03_Full64`.
Repeat the measurements after `make -C replay cuda` in `wave-eda/`.

```sh
trial=../wave-physical/build/gate/csa2
python3 -B replay/benchmark.py --trial "$trial" --streams 256 --words 128 --repeat 7
python3 -B replay/benchmark.py --trial "$trial" --streams 1 --words 10000 --repeat 7
python3 -B replay/benchmark.py --streams 512 --words 256 --repeat 7
python3 -B replay/benchmark.py --trial ../wave-physical/build/gate/tile_cm2700 \
  --streams 64 --words 128 --capacity 528 --repeat 7
python3 -B replay/benchmark.py --trial ../wave-physical/build/gate/tile_cm3100 \
  --streams 64 --words 128 --capacity 528 --repeat 7
```
