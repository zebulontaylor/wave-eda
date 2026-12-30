# Screen a compiled pulse circuit

Estimate a read delay and select pulse witnesses before a full coupled
simulation. From `wave-eda` with NumPy, PyTorch and sibling checkouts,
start with an [emitter input](../../../../wave-physical/surfing/compile/README.md).

```sh
export OPENBLAS_NUM_THREADS=1
base=build/surf_lower
python3 -B -m surfing.transfer.compiled "$base/add8_wave.json" \
    "$base/add8_wave_holdout.hex" --period 580 --out build/surfing/transfer/compiled/add8.json
```

Expect two reset warnings and an estimated Q window of
1311.734–1693.519 ps. The [coupled-cell experiment](../../../../wave-physical/surfing/compile/evidence/stress/add8_wave_tt_holdout.json)
also failed two drivers. Its worst was n129 before launch 1. The
screen ranked pair 72 highest. Use full SPICE to determine which
physical drivers and sinks fail.

Each vector has unsigned input and expected output in hexadecimal,
least significant bit first in the graph's launch and capture lists.
The [checker](samples.py) verifies the topology and settled values.
Inversion at an input swaps the conducting stack selection. The
upstream wire load remains on the rail that actually fired. Output
inversion changes which Q transition reaches each receiver.

- `--corner tt|ff|ss` selects the 720, 500 or 2400 ps default.
  `--period` changes spacing while retaining the fitted assist
  waveforms. `--read` tests a specific center with 20 ps guards.
  By default the screen rounds the midpoint to the nearest ps.
- `--route DIR` checks the lowered file hash and cell profile.
  Use `--tight` for the Tight cell profile. The base delay fit uses
  Folded cells, so Tight without local calibration is an extrapolation.
  With `rc.json`, the screen uses extracted wire loads. If absent,
  or with `--estimated`, it uses [placement RC](../../../../wave-physical/surfing/compile_rc/).
  `--guide route.guide` adds global routing. The placement fingerprint
  covers the capacitances, excluding diagnostic flags.
- `--training DIR` reads a previous full launch burst on the same graph,
  corner, period, cell profile and wires. Supply its emitter output
  directory with `meta.json`, `run.sp`, `results.json` and `trace.raw`.
  Use a different vector file for prediction. `same_calibration_words`
  marks self-replay. Measured clocks, transmitter histories, gate
  polarity adjustments and receiver delays replace pooled values.
- `--device cuda` moves float64 pulse propagation to CUDA. The CPU
  checks the expected logic and summarizes the timing. The default
  PyTorch CPU path needs no GPU.

A completed estimate exits zero. Bad graphs, inputs and missing
references fail the command. `prediction` is `fail` for modeled faults,
`unknown` without both Q endpoints, and otherwise `pass`. Every
result is advisory. The model checks output stability, joint reset,
pulse width and overlapping gate inputs. It omits analog peak checks,
driver-to-sink waveform distortion, explicit switching aggressors
and latch input aperture. The `settle` and `next_change` arrays
identify the driver and zero-based launch limiting each endpoint.

The standard-library function `surfing.transfer.compiled.graph_score(g)`
returns estimated TT pulse occupancy in ps, latency in ps and number
of pairs. Occupancy is the largest estimated pulse width or span from
first input rise to last input fall at a gate. This static rank uses
typical delays. It makes no pass claim. For changing data, call
`Screen(graph, corner, period).evaluate(rows)` in [screen.py](screen.py)
to obtain the report and a pair × launch × edge array in ps from launch.

## Duplicated transmitters and early capture

Pass the original logical words to the CLI or `Screen.evaluate`.
The screen expands each bit into the output pairs in `input_bits`.
Two pairs on the same TX2 use one timing pin. Each pair retains its
own wire load, pulse edges and fanout. `Screen.replay` takes physical
pair words directly for callers that have already expanded the inputs.
With `capture_lead`, receivers can tap any of the last three levels.
The read window still covers all outputs at a single delay.

The `topology` field reports the pair count, transmitter count, receiver
levels in output order and launch model. `single_tx_per_pair` estimates
each TX2 output with the existing single-transmitter fit. This approximation
also applies with extracted wires. Training on a matching graph replaces it
with local edge delays grouped by prior and current bit values.

For the [Folded dot](../../../../wave-physical/surfing/compile_tx2/README.md),
generate the graph and two bursts using that guide. Keep the same `runs`
directory and run these commands from `wave-eda`.

```sh
python3 -B -m surfing.transfer.compiled "$runs/dot4_wave.json" \
    "$runs/dot4_wave_holdout.hex" --period 720 --read 1792
python3 -B -m surfing.transfer.compiled.tx2 "$runs/dot4_wave.json" \
    "$runs/train" "$runs/holdout"
python3 -B -m unittest surfing.transfer.compiled.test_tx2
```

At TT with a 720 ps launch interval, the [held-out simulation](../../../../wave-physical/surfing/compile_tx2/evidence/tt720_holdout.json)
gave a common Q band of 1632.5–1947.5 ps on six new words.
Both [pre-route predictions](tx2.json) cover the fixed read at 1792 ±20 ps.
The table gives mean absolute errors in ps on 384 transmitter pulses
and 60 receiver input pulses. Each archived error row holds the count,
mean absolute error and maximum absolute error.

| Launch model | Q band (ps) | TX rise / fall | Receiver input rise / fall |
| --- | ---: | ---: | ---: |
| Single TX per pair | 1616.627–1952.487 | 13.784 / 21.898 | 18.417 / 32.290 |
| Local training | 1627.045–1950.662 | 0.992 / 1.294 | 6.168 / 2.342 |

## What was calibrated

The [library](fitted.json) uses only the six nominal pre-route simulations
of the adder and small HD graph across TT, FF and SS. These supply a
linear estimate of clock arrival and release by stage, branch occupancy
and preceding timing loads. Gate delays use the [pulse features](../model.py)
with a receiver or one- or two-load output class. Corner normalization
uses 1.00, 0.64 and 3.16. Missing operations use the isolated TT sweep.
The model adds wire delay from the incremental load slopes of the
[routed dot fit](../routed/README.md). Its approximate clock correction
adds each preceding spine's excess capacitance over 1 fF per node,
the current tap, 40% of branch and 55% of leaf capacitance, at 1 ps/fF
before corner scaling. The reset estimate uses the longest observed
decay time per operation. The placement correction scales it by
the load change relative to 18 fF.

[The comparison](observed.json) uses [frozen forecasts](forecast.json).
Among nine held-out stimulus bursts, the pooled model had previously
seen the baseline adder and small HD graphs. The parity graph and two
optimized topologies were outside the pooled library. Each local fit
adds the corresponding same-graph nominal simulation. Across 414
output pulses the following are mean absolute errors, then maxima in ps.

| Metric | Pooled | With local calibration |
| --- | ---: | ---: |
| Rise | 12.855 / 105.531 | 5.760 / 51.523 |
| Fall | 6.003 / 46.151 | 1.939 / 19.462 |
| Width | 12.834 / 97.696 | 6.488 / 44.309 |
| Gap, 345 intervals | 12.774 / 116.115 | 5.999 / 56.459 |

All nine sampled Q windows contained both models' proposed guards.
All nine passed electrically. In three additional period changes the
pooled screen rejected all three, catching the 580 ps held-out failure
and the 540 ps nominal failure while falsely rejecting the 580 ps nominal
burst. Thus the 12 case decisions include 0 of 2 unsafe accepts and
1 of 10 false rejects. The 540 ps trace lacked a complete pulse train,
so no aligned timing errors are reported for it.

The [placement](placement_forecast.json) and [extracted forecasts](extracted_forecast.json)
are separate from that experiment. Both selected reads within all
four [measured baseline routed windows](extracted_observed.json).
For the held-out adder, placement predicted 1363.225–1874.114 ps,
extraction 1362.445–1857.260 ps and SPICE measured 1407.5–1847.5 ps.
The roughly 45 ps setup error makes a center near the leading edge
risky. The nominal and held-out bursts use the same hardware.

## Reproduce the score

The [split manifest](splits.json) maps each case to a graph, vector
file, corner, period and optional local fit. Set `runs` to the parent
of the corresponding emitter output directories. The first command
checks the library and the second compares all CPU and CUDA forecasts,
then reads the target measurements. Drop `--cuda` for a CPU-only check.

```sh
python3 -B -m surfing.transfer.compiled.train \
  --case "$base/add8_wave.json" "$runs/add8_wave_tt" --case "$base/small_hd_wave.json" "$runs/small_hd_wave_tt" \
  --case "$base/add8_wave.json" "$runs/add8_wave_ff" --case "$base/small_hd_wave.json" "$runs/small_hd_wave_ff" \
  --case "$base/add8_wave.json" "$runs/add8_wave_ss" --case "$base/small_hd_wave.json" "$runs/small_hd_wave_ss"
python3 -B -m surfing.transfer.compiled.audit --runs "$runs" --cuda --check
python3 -B -m surfing.transfer.compiled.routes small_hd_wave add8_wave --estimated
python3 -B -m surfing.transfer.compiled.routes small_hd_wave add8_wave \
  --observed ../wave-physical/surfing/compile/evidence/routed
```
