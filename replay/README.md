# Replay continuous gate delays

[continuous.py](continuous.py) predicts receiver D transitions from a routed
SDF and the launch sequence, then checks the sampled word and its launch ID.
The CPU and CUDA backends share the [gate evaluation rules](engine.hpp).
The independent reference is the [VCS gate bench](../../wave-physical/gate/README.md).

## Build and check the event queues

Run from `wave-eda/` with Python 3.10+, Make and a C++17 compiler. The
[build](Makefile) writes shared libraries under `build/continuous/`.
The first two commands need no GPU, routed design or GPURTL binaries.

```sh
make -C replay cpu
python3 -B replay/continuous.py
make -C replay cuda
python3 -B replay/continuous.py --cuda
```

The CUDA commands need `nvcc` and an NVIDIA GPU. The default
`CUDA_ARCH=native` targets the installed GPU. Each command checks a pulse
that cancels across a clock boundary and a 135 ps delay through three stages
at a 64 ps period. Expect two and six D transitions respectively, with no
sample errors. A separate XOR test forces 16 transitions into 15 slots and
requires an explicit overflow. With 16 slots all events must survive.

The CPU regression also checks a [filtered pulse from a routed
design](results/hdall50.json), equal timestamps, unknowns, clock skew and
independent streams. Run `python3 -B -m unittest discover -s replay`.
The importer tests use GPURTL and SKY130HD when those inputs are available.

## Compare routed signals with VCS

Set `GPURTL` to the checkout containing `sdf/sdf.py` and `cells/liberty.py`
(default `../../GPURTL`). Set `SKY130HD` as in the
[lab guide](../../wave-lab/README.md). The importer reads those sources
and the TT Liberty logic functions. All delays come from the selected SDF.

Prepare the [routed arithmetic trial](../../wave-physical/gate/README.md#run-a-routed-arithmetic-trial)
and the [two fixtures](../../wave-physical/gate/fixtures/README.md) on CAE.
Set `RUN` and `FIXTURES` to the respective local log directories printed by
the launcher. From `wave-eda/`, compare the carry-save dot product and save
the replayed traces.

```sh
python3 -B replay/continuous.py --cuda --trial ../wave-physical/build/gate/csa2 \
  --logs "$RUN" --fixture-logs "$FIXTURES" --traces build/continuous/pins \
  --output build/continuous/csa2.json
```

Omit `--cuda` for CPU only. To run the [original parity
control](../../wave-physical/gate/README.md#reproduce-the-original-parity-control),
omit `--trial` and give `--logs` its four-case parity directory. Supply
`--case tt_3000` to select a single entry from a trial. Without `--logs`,
`--trial` generates the manifest's seeded stimulus or reads the supplied
vectors. The JSON records `checked_vcs` separately for each case.

* [cases.py](cases.py) reconstructs the launch stream, checks available
  `W` records, and places each change at its launch flop's rising clock
  before clock-to-Q delay. A drive arriving at or beyond the launch edge
  fails the check.
* For every receiver, `D` records give the observed changes, `C` gives the
  edge, zero-based launch ID and expected bit, and `E` closes the log.
  Times are absolute integer femtoseconds. The D value immediately before
  each capture must match the expected bit. A change at the exact edge
  fails. The other latency must disagree on at least one overlapping word.
* `sample_errors` counts wrong bit captures. `trace_errors` counts differing
  D, C and E records by position. The first discrepancy includes the
  pin and time. Incomplete logs fail. With `--cuda` the CPU and GPU must
  also agree on every receiver event and aggregate cancellation and
  transition counts.
* Add `--apertures` for arithmetic trials to check receiver D transitions
  against the polarity-specific setup and hold requirements in the
  hashed `timing.json`. The check includes clock uncertainty. A correct
  sample can still fail a margin. For trials with launch monitors, replay
  checks every launch flop's first and last local clock and edge count.
* The command exits nonzero on any failed comparison or overflow.
  `--capacity` sets the event budget per signal per stream for the entire
  run. Increase it if a signal overflows. CUDA allocates eight bytes per
  event slot plus queue metadata and staging buffers. Reduce the stream
  count before reducing capacity when memory is tight.

If VCS stops on an incorrect Q value while launches are active, select
that fixed-period case with `--case` and add `--stopped`. This mode
requires the fatal error and its exact observation time. It checks all
drives and D and capture records through that time, including drives
still awaiting their launch clock. Expect exit 1. Inspect
`reproduced_failure` for agreement with the fatal error and
`first_aperture_error` for an earlier timing violation. See the
[measured comparisons](results/README.md).

## Check the calibrated tile

Run the [combined sensor and tile bench](../../wave-physical/closedloop/README.md).
From `wave-eda/`, point `RUN` at its CAE log directory and use the
corresponding combined export. Omit `--case` for all corners or pass
`--case ss` to check SS alone.

```sh
python3 -B replay/continuous.py --closed-loop --cuda --apertures \
  --trial ../wave-physical/build/gate/auto_example --logs "$RUN" \
  --output build/continuous/calibrated.json
```

Replay reads the clock request and actual root edges from the calibration
log. It checks the initial 10,000 consecutive launches against the recorded
drives, receiver D changes and captures. It keeps the same queues across
the drain and clock stop, then checks four more words after restart.
Expect zero Q errors. The comparison covers the time and value of every
output change, including warm-up and restart. The separate
[closed-loop checker](../../wave-physical/closedloop/check_run.py)
verifies the sensor response, clock selection and control sequence.

For the bridge bench, [raw.py](raw.py) also follows every `RAW` edge
during reset, lock acquisition and drain. It checks `read_valid` against
the launches accepted three cycles earlier. Each `READ` compares the
expected word, the logged result and the replayed Q bus just before
receiver zero's local edge. The bench reloads word zero in the idle gap.
If that drive reaches a launch flop before the last clock edge from the
previous burst, `relaunch_before_lock` records the pin and both arrival
times. The setup and hold checks apply to active receiver samples.

## Check a custom design

Prepare a [custom gate export](../../wave-physical/gate/custom/README.md)
with its independent input and answer pairs. Set `TRIAL` to the calibrated
gate directory and `RUN` to the local CAE logs. From `wave-eda/` run

```sh
make -C replay cuda
python3 -B replay/continuous.py --closed-loop --cuda --apertures \
  --trial "$TRIAL" --logs "$RUN" --output build/continuous/custom.json
```

For a fixed-period trial with `cases.json`, omit `--closed-loop`.
To use only the CPU, build `make -C replay cpu` and omit `--cuda`.
The [binary dot product](results/auto_binary_dot.json) has 19 input bits
and four output bits. Expect 40,000 captures and zero sample, trace,
aperture, Q and restart errors at each calibrated corner.

Replay reads the two ordered port banks from `manifest.json`, checks
the SHA-256 digest of `vectors.hex`, and compares each VCS `W` record
with that file. It takes the low bits of each row as input and the
remaining bits as the expected result. Those supplied answers are the
reference for the custom circuit. Random stress and timing benchmarks
require a built-in arithmetic reference for newly generated inputs.

## Propagation model

[routed.py](routed.py) accepts the lab's flat propagation-only exports with
one non-inverting clock tree, a launch bank, an acyclic region and receiver
flops. It selects maximum rise and fall delays, including conditional paths,
and keeps interconnect as separate delay elements. The logic table supports
one output and up to six inputs per gate. Both engines produce receiver D
queues. For calibrated runs, Python samples those queues at the routed
leaf clocks and applies each capture flop's SDF rise or fall clock-to-Q
delay. The fixed-period bench checks Q separately. SDF timing checks,
analog effects and arbitrary sequential netlists fall outside this model.

The [CPU](cpu.cpp) processes the entire chronologically ordered input queue
for each gate in topological order. Its current value and pending transition
survive across any number of launch periods. An input that reverses the
requested output before the event is due cancels that event. At equal times,
the pending event commits first. Simultaneous input changes use the shortest
matching arc. [CUDA](cuda.cu) runs independent gate and stream pairs in
parallel, synchronizing after each graph level.

Each signal starts at X. The trace reader distinguishes `x` and `z`.
The binary logic model treats both as unknown and produces a known value
only when every binary assignment agrees. A missing condition bit indexes
the delay table as zero. Transitions to X use the smaller rise or fall
delay. These conventions limit comparisons involving unknowns.

## Measure replay throughput

[benchmark.py](benchmark.py) times independent random word streams at the
first point in a trial's `cases.json`, or routed TT parity at 900 ps when
`--trial` is absent. It checks every sample against the expected arithmetic,
then requires identical pin queues and event counts from each run.

```sh
python3 -B replay/benchmark.py --trial ../wave-physical/build/gate/csa2 \
  --streams 256 --words 128 --output build/continuous/benchmark.json
python3 -B replay/benchmark.py --trial ../wave-physical/build/gate/tile_cm2700 \
  --streams 64 --words 128 --capacity 528 --repeat 7
```

One full warm-up precedes five measured rounds. Each round packs the
same inputs once, then alternates backend order. Compare `total_ms` for
packing, execution and decoding. The call duration `wall_ms` already
includes allocation, kernel work and both transfers. CUDA reports
`kernel_ms` including queue transposition and pin gathering, with
`h2d_ms` and `d2h_ms` separately. Input generation, SDF loading and
correctness checks are outside the replay total. Use the
[stress test](STRESS.md) to try longer arithmetic workloads.
The benchmark keeps the whole batch in memory. Use fewer streams for
a larger graph or longer queues.

## Check a quantized waveform

[aperture.py](aperture.py) checks one scalar net in a GPURTL v1 `.qwav`.
It reports changes near a sample and checks the bit against an optional
expected sequence. Use it to locate a suspect event in the original waveform.

### Try a pulse across a cycle boundary

From `wave-eda/`, point `G` at a GPURTL checkout. The reducer and checker use
Python 3.10+ and the standard library. [pulse.vcd](pulse.vcd) starts low, rises
at 65 ps, falls at 66 ps and rises again at 68 ps.

```sh
G=../../GPURTL
out=$(mktemp -d)
python3 -B -m unittest discover -s replay
python3 -B "$G/golden/reduce.py" replay/pulse.vcd --strip dut \
  --cycle-fs 64000 --t0 2000 --cycles 2 --bins 64 \
  --dump "$out/pulse.qwav" -o "$out/pulse.diff.json"
python3 replay/aperture.py "$out/pulse.qwav" --net D \
  --at-ps 66 --setup-ps 1 --hold-ps 2 --expect 0
```

The sample matches `0`, but the command exits 1. All three transitions lie
in the inclusive 65–68 ps window, at cycle/bin `0/63`, `1/0` and `1/2`.
An edge flagged with `in_window: false` lies within half a bin of the window.
Rounding could put the original event inside, so that also exits 1. A wrong
bit exits 1 even on a quiet net. Exit 0 means no visible issue in these
samples. Exit 2 indicates invalid input, a missing or ambiguous net, or
insufficient history or tail.

For a CPU replay, use GPURTL's built `gpurtl-ref` with its packed fixture.

```sh
"$G/build/gpurtl-ref" "$G/fixtures/tiny/tiny.img" \
  --stim "$G/fixtures/tiny/tiny.stim.bin" --trace 0 \
  --dump-qwav "$out/tiny.qwav" -o "$out/tiny"
python3 replay/aperture.py "$out/tiny.qwav" --net n4 \
  --at-ps 500 --setup-ps 10 --hold-ps 10 --expect 00110001
```

This checks eight captures 1 ns apart and exits 0. For other traces, verify
`0 <= trace < array.shape[0]` in the matching `gpurtl-ref` output
(`$out/tiny.traces.json` here). This fixture has traces 0–3. A request for
trace 4 produces an all-zero QWAV with a successful exit. The QWAV header
contains no trace count.

`--expect` gives one bit per capture, earliest first. Omit it for one
stability check. The checker uses the last recorded bin at or before each
sample. Use absolute time for `--at-ps`. Override the QWAV period with
`--step-ps`. All time options accept ps with up to three decimal places.

### Check waves in flight

Use a continuous SDF-annotated gate VCD with the actual launch spacing.
Check annotation coverage, clock alignment, dump duration and unknown bits
before reducing it. Use the destination **D pin** including interconnect delay.
For launch zero at `L`, period `T`, latency `k` and phase `p`, start at
`L + k*T + p` and step by `T`. Supply the expected bits in launch order.
Include the [timing model](../timing/README.md) uncertainty in both margins,
rounding any negative combined margin up to zero. For an internal pin,
probe the quiet interval between one wave's latest arrival and the next
wave's earliest arrival. Trace any transition there back to its inputs
in the original VCD. A quiet pin alone cannot identify which wave arrived.

GPURTL's CPU and CUDA engines replay mapped input and flop values from
stimulus. Both carry the last bin's value between cycles and discard events
rounded past the cycle. CPU `--dump-qwav` is useful for single-cycle debugging.
CUDA's `.traces.f32` sums capacitance-weighted toggles and cannot identify pin
values. SDF `TIMINGCHECK` records supply no margins to the engines.

QWAV keeps two-state bins. Reduction can collapse pulses, replace X/Z with
zero and extend held values through the requested time range. Confirm any
candidate against the full-resolution VCD and corner timing reports.
