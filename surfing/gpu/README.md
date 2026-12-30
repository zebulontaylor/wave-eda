# Replay overlapping arithmetic pulses on CUDA

From `wave-eda`, build the [native solver](../native/README.md) and CUDA
library, then compare their receiver traces. The default CUDA target is
`sm_89` for the RTX 4060. Set `ARCH` to your GPU's target when building
elsewhere. The benchmark also uses Python 3.10+, the sibling checkouts
and the measured cell, transmitter, timing and receiver tables. Install
NumPy for the vectorized input path and repeated timing comparison.

```sh
export NVCC=/usr/local/cuda-13.0/bin/nvcc
make -C surfing/native
make -C surfing/gpu
python3 -B -m unittest surfing.gpu.test_gpu
python3 -B -m surfing.gpu --quick --output build/surfing/gpu/quick.json
python3 -B -m surfing.gpu --compare surfing/gpu/results.json --output build/surfing/gpu/results.json
python3 -B -m surfing.gpu --fanout tt ff ss --compare surfing/gpu/fanout.json \
  --output build/surfing/gpu/fanout.json
```

The quick run uses 512 launches at FF and includes a failing variation
sample. A matching failure is a successful simulator comparison. The full
run also requires nominal passes and detection of an early receiver.
The `--compare` option checks the saved inputs, counts, trace hashes and
failure details while allowing fresh timing measurements.
Run `python3 -B -m unittest surfing.gpu.test_gpu.SavedResults` to check
the saved summaries against the CPU archives without a GPU.

## Pulse history and capture

The [kernel](replay.cu) propagates the whole burst one graph level at a
time. Every input and output carries a pulse for each launch, including
repeated words. Two device buffers hold adjacent levels. Each block
evaluates 255 new launches for one gate and one variation sample. Thread
zero evaluates the preceding launch again from its input pulses, so the
first new launch checks the prior operand falls, reset deadline and output
fall. This works because the [pulse model](../native/README.md#interpret-the-checks)
propagates candidate pulses after a violation and rejects the burst.
A failed check cannot predict which pulses survive an analog collision.

At the receiver, the GPU counts arrivals that settled since the preceding
sample and records the latest launch ID. A departure after the final sample
counts as extra. If arrivals change order, the receiver scans by rise time,
breaking ties by launch order. A host reduction combines block minima and
counts in graph order. Both builds disable floating-point contraction to
match absolute times and pulse widths in double-precision ps.

Use `surfing.gpu.replay` with the same graph, cells, timing, inputs and
receiver as `surfing.native.replay`. For multiple samples, pass a list of
these keyword dictionaries to `surfing.gpu.replay_batch`. It returns
the reports in order and one timing record for the batch. Each case needs
the same graph and launch count. Source pulses, timing leaves, scale,
skew and receiver limits can differ. Use `trace=True` to return individual
pulses and sampled launch IDs. A `capacity` below the number of launches
or a batch exceeding `budget_bytes` (default 1.5 GiB) raises
`OverflowError` before any kernel runs. Split independent cases to fit
memory. Splitting a burst would discard its boundary checks.

## Compare nominal and varied timing

The [full comparison](results.json) checks 214,016 launches across 266
cases. CPU and CUDA agree on 368,746,496 gate evaluations, 7,639,040
receiver-bit samples and all reported failures. Each nominal dot and tile
burst passes 10,240 launches at TT, FF and SS. At TT, sampling the tile
one cycle early fails setup on launch 0. Disabling assistance first
loses overlap on launch 84.

The [variation study](../variation/README.md) assigns a timing spine to
each output sum. Each batch runs 512 words under nominal timing, ten
signed 5% fields and 32 independent Gaussian draws with 5% standard
deviation. Entries below count passing draws only. All ten signed fields
pass with the tapered chain. Every failed independent tapered draw first
misses receiver pulse width. The samples describe sensitivity to the
modeled changes and give no silicon yield estimate.

| Timing chain | TT | FF | SS |
| --- | ---: | ---: | ---: |
| Short | 27/32 | 12/32 | 6/32 |
| Tapered | 30/32 | 31/32 | 7/32 |

## Check the shared transmitters

The [fanout comparison](fanout.json) uses [two or four output pairs](../../../wave-physical/surfing/io/FANOUT.md)
per logical operand bit, [fitted gate tables](../../../wave-physical/surfing/fitted/)
and the [measured TX profiles](../../../wave-physical/surfing/io/tapered.json).
Both timing chains keep the first two inverter pairs at 0.80 µm.
The remaining pairs use [0.95 µm](../../../wave-physical/surfing/pulses/fanout.json)
or [1.15 µm](../../../wave-physical/surfing/pulses/widths.json) NMOS widths.
Each corner uses the same launch period for the TX and timing-chain measurements.
The receiver samples two root periods after launch.

Both graphs pass the 10,240-word burst and a separate [324-word sequence](../../../wave-array/surfing/transition.py)
covering all ordered pairs of adjacent input patterns at each cell. The
table gives minimum operand overlap margins in ps for the longer burst.
The 0.26 ps FF dot margin at 0.95 µm leaves little room for timing error.

| Corner | Period (ps) | Dot, 0.95 µm | Dot, 1.15 µm | Tile, 0.95 µm | Tile, 1.15 µm |
| --- | ---: | ---: | ---: | ---: | ---: |
| TT | 850 | 12.62 | 36.98 | 15.36 | 38.59 |
| FF | 600 | 0.26 | 18.60 | 2.20 | 20.24 |
| SS | 2600 | 97.44 | 106.02 | 97.42 | 99.26 |

At TT with the wider chain, disabling assistance first fails setup at
tile node 1749 on launch 1. The pulse rises at 2640.93 ps, leaving
10.93 ps too little time for the receiver to settle. Including this
control, both solvers agree on 3,578,800 receiver-bit samples.

## Check the shorter launch intervals

The [shorter-period comparison](accelerated.json) uses the 1.15 µm
chain and [transmitters](../../../wave-physical/surfing/io/accelerated.json)
measured at the same periods as the [timing taps](../../../wave-physical/surfing/pulses/cadence.json).
The [2450 ps SS trial](ss2450.json) uses separate [transmitter measurements](../../../wave-physical/surfing/io/ss2450.json)
and [tap timestamps](../../../wave-physical/surfing/pulses/fanout_ss_2450_1_15.json).
Each trial links both measurements by deck hash. Run from `wave-eda`.

```sh
python3 -B -m surfing.gpu --accelerated tt ff ss --compare surfing/gpu/accelerated.json \
  --output build/surfing/gpu/accelerated.json
python3 -B -m surfing.gpu --ss2450 --compare surfing/gpu/ss2450.json \
  --output build/surfing/gpu/ss2450.json
```

The table gives minimum setup margin in ps over 10,240 launches.
The receiver checks the intended launch two periods after its root edge.

| Corner | Period (ps) | Dot | Tile |
| --- | ---: | ---: | ---: |
| TT | 800 | 89.18 | 89.01 |
| FF | 550 | 146.44 | 146.41 |
| SS | 2300 | −59.34 | −76.46 |
| SS | 2450 | 240.65 | 223.54 |

At 2300 ps the first dot failure is launch 109. Tile launch 163 first misses
setup at node 1741 by 8.73 ps. The tile has 2,467 misindexed samples
across 409,600 bit checks. The ordered-pair burst exposes a tile failure
at launch 1. At 2450 ps both graphs pass both bursts. At TT, moving
the receiver 100 ps earlier while keeping the launch interval fixed
first fails at node 1740 on launch 82.

## Measure packing, transfers and replay

The [benchmark](__main__.py) packs the same cases independently for each
backend and returns every output pulse. It hashes source and timing
waveforms, receiver limits and gate parameters, then compares pulse
records, valid masks and complete summaries. Each binary output record
stores rise and width as two doubles and rail and selected launch as two
32-bit integers in output-major order. Summary hashes include observed
word hashes, margins, limiting nodes, counts and first failures. The
benchmark hashes the packed trace directly, avoiding conversion to Python
lists of individual pulses.

With NumPy available, [the packer](packing.py) validates large transmitter
arrays in bulk. Cases sharing the same cell table object, timing and
operand sequence reuse the first case's validated graph, tables, taps
and words. The GPU uploads shared arrays once. Independent gain, skew,
source and receiver data travel with each sample. The timings in
[the 266-case archive](results.json) use separate scalar packing for
every sample. Use the [repeated benchmark](benchmark.py) for the shared path.

```sh
OPENBLAS_NUM_THREADS=1 python3 -B -m surfing.gpu.benchmark \
  --numpy-source --output build/surfing/gpu/benchmark_numpy.json
```

The benchmark runs the 43 tapered TT cases with 512 launches each,
alternating CPU and GPU order. Both backends repack the inputs on
every run and compare all four hashes with the original scalar archive.
Use `--numpy-source` for [vectorized generation](benchmark_numpy.json)
or omit it for [Python lists](benchmark.json).

These are medians in milliseconds over three runs with vectorized
generation on a shared Ryzen 7 8845HS host and an RTX 4060 Laptop GPU.
The CPU uses one C++ thread. Solver time includes allocation, transfers,
kernel launches, host reduction and cleanup on CUDA. Upload includes
buffer initialization. CUDA events measure the kernels. Each column
has its own median, so the components need not add up to wall time.

| Backend | Pack | Upload | Kernels | Download | Solve | Unpack and hash | Wall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CPU | 406.7 | — | — | — | 4465.7 | 93.7 | 4933.7 |
| CUDA | 179.9 | 16.6 | 80.9 | 36.4 | 198.1 | 115.9 | 441.1 |

Generating the 43 variation cases took 2185.4 ms once. Warming up both
libraries took 1739.0 ms. These costs are separate from the repeated
wall times. Host contention affected packing and scheduling. Wall times
ranged from 4703.8 to 5988.3 ms on CPU and 396.9 to 726.6 ms on CUDA.
