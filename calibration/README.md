# Select a clock for continuous launches

Use [autotune.py](autotune.py) to turn routed measurements into three
external clock presets. At startup the [controller](../../wave-array/calibration/wave_clock.sv)
selects a preset from the [delay sensor](../../wave-physical/sensor/delay_sensor_wave.v)
without a corner input. For a fixed divider or a comparison using known
corners, see [the divider sweep](#sweep-even-divisors).

## Select a period and a capture delay

Use [programmable.py](programmable.py) after a gate `--preflight` export.
It tests each measured code from the [routed strobe](../../wave-physical/strobe/results.json)
at each source period, choosing the shortest passing period in each corner.
At that period it chooses the largest minimum slack, then the lowest code.
Use `--sample-at-edge` for gate simulation. This clamps the
combined library requirement and uncertainty to zero when negative,
so the next wave cannot change D before the sampling edge.
[Waveflow](../../wave-lab/reports/waveflow/README.md) applies this rule to
both fixed and programmable candidates.
Run from `wave-eda` with Python 3.10+ and substitute the trial name and top
of your routed design.

```sh
trial=tile_r3
route=../wave-physical/build/trials/$trial/route/tiledcompact_wave
gate=../wave-physical/build/gate/$trial
strobe=../wave-physical/strobe/results.json
sensor=../wave-physical/sensor/results.json
mkdir -p build
python3 -B -m calibration.programmable "$route" --gate "$gate" --strobe "$strobe" --sensor "$sensor" > build/programmable.json
python3 -B -m calibration.programmable "$route" --gate "$gate" --strobe "$strobe" --sensor "$sensor" --check build/programmable.json
```

Use `--capture-cycles 3` to screen a three-cycle receiver. The default
is two cycles. The period grid and duration guards match
[the preset generator](#generate-and-verify-the-sensor-table).
The external drive stays half a cycle after the original capture bit zero
clock in the launch domain. Both launch checks therefore depend on the
period alone. The strobe adds its measured capture rise minus launch rise
to the existing clock skew. Positive phase helps setup and spends hold.
The shortest period must keep the guarded offset in
`[−T/2, T/2)` so that each edge has a unique index.

The selector reserves 1 ps for rounding two clock edges. It shortens each
half-period by the largest rise-to-fall distortion on either strobe
output before checking the routed pulse floor. It also checks the strobe's
own source widths. With `--ocv-ppm 50000` and [matching bounds](#reserve-margin-for-on-chip-variation),
the model adds 5% of the sum of the two relevant clock path delays to
the rounding allowance. The data, launch and sensor checks use the same
stress policy as the launch-aware presets.

To screen a fresh route with ±5% local variation and 25 ps of reserve,
run the same selector with the following options. Omit `--strobe` to
select only zero added phase. Under variation the reserve also applies
to each clock half-cycle and to sensor capture and pulse timing.

```sh
python3 -B -m calibration.programmable "$route" --gate "$gate" --strobe "$strobe" \
  --sensor "$sensor" --sample-at-edge --ocv-ppm 50000 --margin-ps 25 --step-ps 10 \
  > build/guarded.json
```

The selector uses `--ocv-bounds` when supplied, then checks for
`bounds.json` in the gate export or a matching report in
[`variation/results`](../variation/results/). For a new route it runs
[the variation extraction](../variation/README.md#reproduce-the-sweep)
with OpenSTA, the matching SKY130 HD libraries and the GPURTL readers.
To reuse the extraction, save the JSON from `python3 -B -m variation.bounds
"$gate" --periods 1000 1000 1000` and pass it with `--ocv-bounds`.
The reference periods only affect the diagnostic sweep. An exit code of
1 means at least one reference period failed, and the extracted bounds
still cover the full grid.

With both options the selector clamps each setup or hold requirement
plus uncertainty before adding 20 ps of differential skew and the
data variation allowance. A pin omitted from the signed timing envelope
can limit edge sampling. For these pins the selector uses the verified
SDF clock insertion to bound the path delay. The 25 ps reserve applies
to the candidate's checks. The sensor has its own reference window and
must retain its tap readings under the same variation.

Read `scenarios[tag].point` for the selected setting and `fixed` for the
fastest zero-phase setting without a strobe. Omitting `--strobe` selects
the latter. The minimum of `margins_fs` gives `margin_fs` after subtracting
1 fs from each strict launch and directional check. Use `--margin-ps`
to require additional reserve on every check. A null point means the grid
failed. Inspect `closest` for the highest minimum slack, the limiting
check and the remaining deficit. `fixed_closest` gives the same diagnostic
for zero added phase.

With `--sensor`, the program contains an entry for each distinct reading
only if all three corners pass and periods increase from FF to TT to SS.
Each entry binds a period and a strobe code to the two taps. Without a
sensor the report gives per-corner settings and leaves `entries` empty.
Exit 1 retains a rejected table. Exit 2 indicates invalid or inconsistent
inputs.

### Compare the archived wave layouts

Reproduce the [432 settings](phase_sweep.json) for 36 layouts, three
corners, two capture indices and two variation budgets.

```sh
python3 -B -m calibration.phase_sweep --check calibration/phase_sweep.json
```

Each row compares the fastest 100 ps grid periods at zero added phase,
with the eight strobe codes and with an unrestricted centered phase.
`free_ps` keeps the drive fixed as in the gate bench. `archive_free_ps`
preserves the [original sweep's drive convention](../variation/pareto/README.md#timing-model).
The archived stress includes an additional launch-bank displacement.
If `strobe_ps` is null, `code`, `phase_ps` and `margin_fs` describe the
closest rejected period in `closest_ps`.

| Capture index | Data variation | Zero phase | Strobe | Free phase with fixed drive |
| --- | --- | ---: | ---: | ---: |
| 2 | Nominal | 23 | 22 | 32 |
| 2 | ±5% | 8 | 5 | 30 |
| 3 | Nominal | 1 | 1 | 3 |
| 3 | ±5% | 0 | 0 | 1 |

The counts require one layout to pass all corners with independent
settings. The strobe reduces the nominal three-wave launch interval on
`tile_k4` from 2300 / 1500 / 9000 ps to 2100 / 1300 / 8800 ps at
TT / FF / SS. On `tile_k3c` at SS the closest two-wave setting misses
the clock pulse requirement by 54 ps. The sweep adds strobe timing
measured at 100 ps input slew and 10 fF load to the original routed
clocks. It assumes unchanged tree delays and uses no sensor or gate
simulation. A joint route can change clock load, slew and insertion.

## Generate and verify the sensor table

Run from `wave-eda` with Python 3.10+ after the [gate exporter](../../wave-physical/gate/trial.py)
has prepared the routed trial with `--preflight`. Substitute your trial name
in both paths if you use a different build. The sensor and tile must use the
same timing scenarios.

```sh
trial=tile_joint2
route=../wave-physical/build/trials/$trial/route/tiledcsa_wave
gate=../wave-physical/build/gate/$trial
sensor=../wave-physical/sensor/results.json
mkdir -p build
python3 calibration/autotune.py "$route" --gate "$gate" --sensor "$sensor" > build/table.json
python3 calibration/autotune.py "$route" --gate "$gate" --sensor "$sensor" --check build/table.json
```

The table uses a 10 ns reference and an eight-cycle probe. Each of the two
tap bits records whether that transition reached its capture flop by the
first reference edge after launch. The falling probe must produce the
complementary reading. Both directions must settle within five edges of
launch, leaving one cycle to launch the probe and two for the controller
to register and check the taps. The controller requires a drained tile
before recalibration and waits for lock before enabling launches.

| Rising taps | Preset | Action |
| --- | ---: | --- |
| `11` | 1 | Select the shortest period |
| `01` | 2 | Select the intermediate period |
| `00` | 3 | Select the longest period |
| `10` | 0 | Reject the reading |

The script checks the guarded reference range and pulse widths for every
observation. It rejects duplicate codes or inconsistent speed ordering.
For each reading it enumerates output periods in 100 ps steps up to 25.6 ns
at 50% nominal duty. This models an externally programmable source. The
100 ps step describes its resolution, independent of the reference.
Use `--step-ps` to test a different resolution. The generator applies the
[duration guards](#clock-assumptions) to both clocks.

By default each setting must satisfy two-cycle timing, clock pulse limits and the
[directional data pulse screen](../../wave-physical/gate/inertial/README.md).
The shortest full period must strictly exceed the largest nominal
cancellation threshold plus timing uncertainty. Choose the setting with
the greatest minimum period margin across those constraints, breaking
ties in favor of the shorter period. The resulting `entries` map each
exact observation (`lo == hi`) to a `clk_code` and `period_ps`. The
`tag` and `corner` fields identify characterization and test scenarios.
Only the taps select the running clock. For the [saved tile](../../wave-lab/reports/calibration/tile_joint2/table.json),
the three presets are 3100, 4800 and 18200 ps. The 4800 ps setting must
support full periods from 4790 through 4810 ps under the modeled error.

For the [three-wave compact tile](../../wave-lab/reports/calibration/three/),
use `--capture-cycles 3 --launch-aware`. This selects the shortest guarded
period on the grid at each anchor and lists all legal codes in
`scenarios[tag].periods_ps`. It requires the three-cycle receiver and
four-edge drain in the closed-loop trial. The two-cycle `--ocv-ppm`
policy does not apply at this depth.

Exit 0 means the table covers all three scenarios. Exit 1 means at least
one setting failed, with no usable entries. See `errors` and `scenarios`
for details. Exit 2 indicates bad input, stale files or a table that
failed `--check`. An unambiguous table for three scenarios cannot bound
variation between a monitor and a distant data path, or guarantee that
the clock source stays within its modeled limits.

## Screen the launch inputs

Use `--launch-aware` when the tile receives a word half a period after
capture bit zero's local clock edge. A delayed launch clock can sample
the next word even when all register-to-register checks pass. This
mode requires a gate preflight with the original `raw.sdf` timing checks
and their hashes.

For each otherwise legal period, the [input checker](../../wave-physical/gate/launch.py)
tests both transitions on every launch D pin with routed input wire
delays, local clocks and signed setup and hold checks. Setup uses the
shortest full cycle and the latest preceding drive. Hold uses the
earliest next drive. Both slacks must be positive after uncertainty
and duration guards.

At nominal corner delays the selected code maximizes the smallest of
the original period margin, input setup slack and input hold slack.
`combined_margin_fs` gives that minimum in fs. Ties favor the shorter
period. See the
[10 ps grid experiment](../../wave-lab/reports/calibration/launch/README.md)
for a closed-loop example and a rejected 100 ps grid.

Combine `--launch-aware` with `--ocv-ppm` to search for the **fastest**
period that passes both screens. Deduct the extra 20 ps of differential
skew and the requested fraction of the longest input wire in each
corner, rounded up to whole fs, from both worst input slacks. Both must
remain strictly positive. The selector skips unsafe codes and records
the first input failure in `first_rejected_launch`. If a corner runs out
of codes, the table has no entries.

For a selected period, `point.launch.worst` gives the nominal input
checks and `point.launch.ocv` gives the stressed slacks.
`combined_margin_fs` also includes the five stressed data and pulse
checks. See the [combined comparison](../../wave-lab/reports/calibration/launch/README.md#combine-input-and-data-variation)
for two routed tiles and a command to repeat the search.

## Reserve margin for on-chip variation

Pass `--ocv-ppm 50000` to select the **fastest** legal code in each
scenario under ±5% data delay variation and 20 ps of extra differential
clock skew. The controller still decodes the two taps. It needs no
additional runtime inputs. Omitting the option or setting it to zero
keeps the original maximum-margin policy.

Run from `wave-eda` after the compact tile's gate preflight. Keep the
variation table separate from the default table.

```sh
route=../wave-physical/build/trials/tile_cm3100/route/tiledcompact_wave
sensor=../wave-physical/sensor/results.json
mkdir -p build
python3 calibration/autotune.py "$route" --sensor "$sensor" --ocv-ppm 50000 > build/cm3100_ocv.json
python3 calibration/autotune.py "$route" --sensor "$sensor" --ocv-ppm 50000 --check build/cm3100_ocv.json
```

For a fresh extraction, [generate a variation report](../variation/README.md#reproduce-the-sweep)
from the new preflight and save it as `bounds.json` in the gate directory.
The selector uses `--ocv-bounds PATH` if supplied, then the local
`bounds.json` if present. Otherwise it searches `variation/results/*_bounds.json`
for one matching report. The routed input and SDF hashes must match
exactly, including the raw SPEF. Even a changed extraction date requires
a fresh report. The selector rechecks coverage, nominal slacks and the
recorded sweep.
Every admissible code must also pass the original clock and pulse screens.
If one scenario has no passing code, the table has no entries.

The [compact tile table](../../wave-lab/reports/calibration/tile_cm3100/ocv/table.json)
selects TT 3100 ps, FF 2000 ps and SS 12500 ps on the default 100 ps
grid. SS has one passing code. Its limiting directional
pulse margin is 12319 fs. Read `point.ocv_checks` for the five stressed
checks. The original `checks` and `period_margin_ps` describe the clock
duration guards before data variation and extra skew.

For the monitor, the same percentage shortens early tap arrivals and
lengthens late arrivals relative to the capture clock. Both probe
polarities must retain their first capture edge under the reference
guards and extra skew. `sensor_margin_fs` gives the smaller setup or
hold slack across these checks. The tile model instead scales data delay
after bounding launch and capture insertion. These are static stress
assumptions. The [gate run at these periods](../../wave-lab/reports/calibration/tile_cm3100/ocv/measured.json)
uses the delays in each corner's annotated SDF.

## Sweep even divisors

[divider.py](divider.py) checks a finite set of zero-phase periods against the
[timing solver](../timing/README.md) and routed high and low pulse limits.
It reports both a **fixed** divisor shared by all corners and **per-corner**
choices for separate experiments. A two-cycle receiver still launches a new
word every period.

Run from `wave-eda` with Python 3.10+ and the sibling
[lab reports](../../wave-lab/reports/). The first two examples accept separate
settings for parity and Hamming distance. The latter uses a hypothetical
50 ps reference tick to explore a finer period grid. The third tests both stages of the
retimed arithmetic reference at one common period. The last exits 1 because
the padded dot product has no valid slow-corner setting.

```sh
reports=../wave-lab/reports
summary=$reports/arithmetic/results.json
python3 calibration/divider.py "$reports/sky130/parity_wave.json" --summary "$summary" --layout parity_wave --require calibrated
python3 calibration/divider.py "$reports/arithmetic/hd25cbm.json" --summary "$summary" --layout hd25cbm --tick-ps 50 --require calibrated
python3 calibration/divider.py "$reports/arithmetic/cut.json" --summary "$summary" --layout cut --cycles 1
python3 calibration/divider.py "$reports/arithmetic/b2.json" --summary "$summary" --layout b2 --require calibrated
```

For a fresh [routed screen](../../wave-physical/README.md), pass its
`timing.json` and `--summary` pointing to the adjacent `summary.json`.
Omit `--layout` for that single-layout file. The selector checks the timing
file hash, corner names, electrical flags and count of pulse checks.
Use `--timing-only` instead of `--summary` to explore timing without pulse
evidence. Two-cycle selection requires internal checks in either mode.

### Clock assumptions

The hypothetical external divider toggles after counting `D/2` reference
ticks. A seven-bit counter loaded with `D/2 - 1` accommodates even divisors
from 2 through 256. Limit the range with `--max-divisor`. The default
`--tick-ps 150` assumes a 6.67 GHz reference outside the block. The output has
50% nominal duty and periods spaced 300 ps apart. Testing exact divisors
accounts for quantization. Never round a passing period to a nearby code
without rechecking it.

The default `--jitter-ps 5` and `--drift-ppm 1000` are illustrative extra
bounds on output durations. For each full period and each half-period of
nominal length `x` ps, the absolute error is bounded by
`5 + ceil(x × 1000 / 1000000)` ps. These costs are additional to the timing
input's uncertainty. Set them to zero if that uncertainty already includes
the corresponding variation.

- Setup must tolerate consecutive short periods. Internal separation uses one
  short period. Hold uses one long period for two-cycle capture and is
  independent of period for a one-cycle stage.
- Twice the shortest half-period must meet the routed pulse floor. That
  floor includes the difference between rising and falling delays through
  the clock tree and the screen's pulse uncertainty.
- `fastest` selects the smallest passing period. For two cycles, `interior`
  maximizes the minimum remaining distance to the lower timing bound,
  upper timing bound and pulse floor, in full-period ps. Ties favor the
  faster setting. `checks` gives signed data slacks at the adverse extremes.

### Choose a gate test

The default divider grid gives these nominal periods in ps for the saved
inputs. This sweep omits directional data pulse constraints. In particular,
the `hdall50` SS setting fails the [pulse screen](../../wave-physical/gate/inertial/README.md).
Each wave corner below has at most one passing divisor. A dash means no
setting passes. Use `--cycles 1` for each registered reference.

| Layout | TT | FF | SS | Fixed |
| --- | ---: | ---: | ---: | ---: |
| Parity wave | 900 | 600 | 3600 | — |
| Registered parity | 1200 | 900 | 4500 | 4500 |
| Padded Hamming distance `hd25cbm` | 900 | — | 3300 | — |
| Registered Hamming distance `hd_pipe` | 900 | 600 | 4500 | 4500 |
| Padded dot product `b2` | 3300 | 2100 | — | — |
| Carry-save dot product `csa2` | 3000 | — | — | — |
| Registered dot product `cut` | 3600 | 2100 | 15900 | 15900 |

For example, at 3300 ps the `b2` TT period spans 3291–3309 ps inside the
3216–3411 ps timing window. Check `rejected_by` to distinguish conflicting
timing or pulse bounds from a missed grid point or guard failure.

Try `--tick-ps 500` for a 2 GHz reference. This changes which periods are
available. The 1000 ps grid misses both open `b2` windows but reaches the
`csa2` FF window at 2000 ps. It also increases the fastest FF period of
`cut` to 3000 ps. Compare both layouts on the same grid and report the
underlying timing bounds to show how much of the difference comes from
quantization.

Use `interior.period_ps` for an initial 10,000-launch gate run and compare
`fastest.period_ps` at matched source settings. A constant-period simulation
exercises the nominal point. The jitter and drift checks are static.
The model assumes the corner is known externally and includes no sensing,
clock generator implementation or switching overhead. Drain all in-flight
words before changing a divisor and restart only with a stable clock.

The default exit code is 0 for a common divisor and 1 otherwise.
`--require calibrated` returns 0 when every corner has a setting, even if
they differ. Invalid input exits 2. Run the unit tests with
`python3 -B -m unittest discover -s calibration`.
