# Check local variation after PVT calibration

Both routed tiles have a passing clock at **each of the 14 characterized
points** from 1.40 to 1.95 V under ±5% data variation and 20 ps extra
differential clock skew. The [short four-tap monitor](../../../wave-physical/pvt/monitor/README.md)
assigns identical readings to points that need different clocks. Changing
only its preset values cannot cover that stress. The [mixed delay chains](#keep-the-10-ns-reference)
separate the conflicting points on a fixed 10 ns reference.

## Use the original nine readings

| Layout | Points passing at the table's period | Points with some passing period | Worst bound using the nine readings | Worst bound if each point is known |
| --- | ---: | ---: | ---: | ---: |
| [tile_cm3100](tile_cm3100.json) | 8/14 | 14/14 | ±3.9116% | ±5.0356% |
| [tile_r3](tile_r3.json) | 12/14 | 14/14 | ±3.4242% | ±6.2368% |
| [binary_dot](binary_dot.json) | 9/14 | 10/14 | ±2.9021% | ±2.9021% |

The counts use ±5% data variation. The nine-reading bound is the largest
symmetric change that every point tolerates at the [nominal table's](../../calibration/pvt/README.md)
periods. Optimizing the period for each reading gives the same worst
bound. **At ±3%, both tile tables cover all 14 points** with the launch
bank at its measured delay and 20 ps differential skew. The binary dot
needs more timing margin at SS, −40 °C. Its 1.40 V case allows at most
±2.9021% even if a sensor identifies it exactly.

### Which clock choices conflict?

The [sweep](results.json) intersects the actual 100 ps codes for points
with the same four counts. Each interval below includes both ends. All
times are in ps.

| Layout | Reading | First point and allowed periods at ±5% | Other points and allowed periods at ±5% | Best shared period and tolerance |
| --- | --- | --- | --- | --- |
| tile_cm3100 | `1112` | FF −40 °C 1.76 V, 2500 | FF 100 °C 1.65 V, 2600–2700 | 2600, ±3.9607% |
| tile_cm3100 | `1122` | FF −40 °C 1.65 V, 2900 | TT 25 °C, 3100–3400 and TT 100 °C, 3000–3400 | 3000, ±3.9116% |
| tile_r3 | `1122` | FF −40 °C 1.65 V, 2700–2900 | Both TT, 3000–3500 | 3000, ±3.4242% |
| tile_r3 | `2233` | SS −40 °C 1.60 V, 6700–7200 | SS 100 °C 1.60 V, 5800–6600 | 6700, ±4.2377% |

Both TT points use 1.80 V. At `1122`, the 3000 ps code on `tile_cm3100`
misses hold by 34.500 ps at FF and setup by 11.550 ps at TT 25 °C.
The next wave can overwrite the older result at FF. Slowing the clock
further increases that hold violation.

Three more `tile_cm3100` readings at SS, −40 °C need a different preset.
The directional pulse check misses by 5.275, 23.315 and 87.681 ps at
1.76, 1.44 and 1.40 V respectively. Raising each period by 100 ps to
4900, 10800 and 12500 ps leaves one legal code per reading. At 1.40 V
the falling transition through `wp_delay_135_2/A` has 12.319 ps left
before cancellation. Next-wave hold has 49.150 ps left.

The longer [four-tap chain](../../calibration/pvt/tap4.json) gives more
sensor margin, ±1.0955% versus ±0.2148% on the short chain. Its `3345`
reading combines SS 100 °C 1.40 V with SS −40 °C 1.44 V. The tile
`tile_cm3100` can share 10100 ps up to ±1.3432% data variation.
For the binary dot these points lack a common period even at nominal
data delays.

## Keep the 10 ns reference

For `tile_cm3100`, [mixed4](../../calibration/pvt/mixed4/tile_cm3100.json)
provides all ten required readings. Its sensor tolerates ±1.0091% transit
variation at the supported points. For `tile_r3`, the two temperatures
at SS 1.60 V still need different periods. The
[mixed4r monitor](../../calibration/pvt/mixed4r/tile_r3.json) separates
them with an eleventh reading. Its sensor tolerates ±0.6265%.

The [alternate tables](../../calibration/pvt/MIXED.md) screen both ±5%
data variation and a common launch-clock movement of ±5% of the largest
offset from capture bit zero. Each period retains the extra 20 ps
differential skew allowance. The table below reports the smallest margins
at this stress across all 14 points. The last column raises the data
and clock offset percentages together until a check fails, keeping the
chosen periods fixed.

| Monitor and tile | Hold | Directional | Input hold | Joint tolerance |
| --- | ---: | ---: | ---: | ---: |
| mixed4 or mixed4r, tile_cm3100 | 9.570 ps | 12.319 ps | 947.109 ps | ±5.0356% |
| mixed4r, tile_r3 | 42.950 ps | 113.089 ps | 191.227 ps | ±5.4115% |

[mixed.py](mixed.py) checks the tables by binary search on the signed
slacks to find the last passing whole ppm. The [results](mixed.json)
also show what changes if the selector maximizes the joint tolerance.
For `tile_r3`, that raises the limit to ±5.6516%. At SS −40 °C 1.40 V
the joint optimum is 12600 ps. The table uses 12700 ps, which leaves
more data margin when the launch bank stays at its measured delay.
The binary dot's alternate tables target nominal delay only.

## Compare the registered tile on the same readings

[registered.py](registered.py) screens both stages of `compact_cut15`
at all 14 supported points. It uses the same ±5% data and launch-bank
variation, 20 ps extra skew, clock guards and 100 ps grid as the
[fastest tile_r3 profile](../../calibration/pvt/mixed4r/tile_r3_fastest.json).
Both designs accept one launch per clock and deliver each result two
cycles later. These are static period limits in ps.

| mixed4r reading | Registered minimum | Wave minimum | Wave default |
| --- | ---: | ---: | ---: |
| `1111` | 2000 | 2000 | 2000 |
| `1112` | 2500 | 2400 | 2500 |
| `1122` | 2500 | 2500 | 2600 |
| `1222` | 2900 | 2700 | 2800 |
| `2222` | 3300 | 3200 | 3200 |
| `2223` | 5400 | 4900 | 5000 |
| `3333` | 6000 | 5800 | 6200 |
| `3334` | 7400 | 6800 | 7000 |
| `4445` | 8800 | 8400 | 8900 |
| `4455` | 11700 | 10900 | 11100 |
| `4556` | 13500 | 12500 | 12700 |

The fastest wave profile beats the registered minimum for nine readings
and ties it for two. The [default](../../calibration/pvt/mixed4r/tile_r3.json)
wins six, ties two and loses three. Its smallest slack is 42.950 ps.
The faster profile has only 4.827 ps of setup slack at SS −40 °C 1.76 V.
The smallest registered margin is 0.281 ps at SS 100 °C 1.60 V.

The [comparison](registered.json) also lists the minimum periods before
extra launch-bank displacement in `pipe_ps` and `r3_ps`. Moving the input
clock bank changes the input apertures and the first stage's setup and hold.
The midpoint-to-output clocks remain fixed. The bank check costs no
registered codes. It adds 100 ps to the fastest wave period at `2222`,
`3334`, `4445`, `4455` and `4556`.

OpenSTA checks both data edges at all 60 midpoint and 40 output pins,
both widths at all 164 clocks and input timing at 64 launch registers.
First-stage setup sets every registered lower limit. Registered hold
compares arrivals to the same edge, so slowing the clock preserves it.
A single 13500 ps period covers all 14 registered cases without a
sensor. The wave has a next-wave hold ceiling. The [routed tiles](../../../wave-lab/reports/calibration/robust/validation/README.md)
use 10453 µm² for the registered tile and 11184 µm² for the wave.
Adaptive clocking also needs the [703 µm² monitor](../../../wave-physical/pvt/monitor/mixed4r.json),
a controller and a programmable clock. These costs are outside the tile areas.

## Add a measurement to the original monitor

The short monitor requires rising and falling probes to agree on the
first capture of each tap. For FF −40 °C 1.65 V, both directions need
at least 7438, 9156, 10425 and 12629 ps to guarantee the new value at
the four taps. At TT 25 °C both directions can guarantee the old value
only through 7397, 9115, 10418 and 12582 ps. Each latest old time is
earlier than the corresponding earliest reliable new sample. The two
points therefore cannot be distinguished by retiming the same paired
measurement, even before reference jitter and mismatch.

[probe.py](probe.py) tests a change to the controller. First, keep the
normal 10 ns paired probes. For a conflicting reading, let the sensor
settle, change the reference and measure one extra rising probe. Return
to 10 ns after settling and use the normal falling probe to clear the
chain. The first and second readings together select a clock. The search
uses 13 cycles per probe and reference periods from 10 to 25.6 ns in
100 ps steps. It maximizes the worst remaining aperture margin on the
extra rise with ±2148 ppm sensor transit mismatch.

| First reading | Layout | Extra reference | Extra counts in the first and other cases above | Remaining margin |
| --- | --- | ---: | --- | ---: |
| `1112` | tile_cm3100 | 10.9 ns | `1111` and `1112` | 347 ps |
| `1122` | Both tiles | 12.5 ns | `1111` and `1112` | 36 ps |
| `2233` | tile_r3 | 20.8 ns | `1112` and `1122` | 122 ps |

With these extra observations, ten distinct data periods suffice on each
tile. Ten is also the minimum with perfect knowledge of the 14 points.
This option requires a programmable, glitch-free reference, a modified
decoder and a stable operating point throughout the measurements. Only
the timing inequalities were tested. The [fixed-reference RTL](../../../wave-array/calibration/pvt/README.md)
doesn't implement this sequence.

## Read and reproduce the results

[study.py](study.py) applies the [local variation model](../README.md#what-the-bound-covers)
to the [routed PVT measurements](../../../wave-physical/pvt/datapath/README.md).
Each point has its own Liberty file and uses the same extracted wiring for
that layout. The grid spans 100–25600 ps with two-cycle capture, zero
phase, 20 ps uncertainty per check, a 20 ps internal guard and source
error of 5 ps plus 1000 ppm rounded up for each full and half cycle.
The extra 20 ps differential skew applies to the wave and launch timing.
The sensor has its own [reference guards and mismatch limit](../../calibration/pvt/README.md#how-a-valid-reading-can-select-an-unsafe-period).
These are independent sensitivity tests at discrete points. They give no
probabilities or guarantees at other voltages or temperatures.

* `corners` lists each point's nominal preset, maximum-tolerance preset
  and limiting path. `grid_ps` gives all periods passing ±5%.
  `best_slack_fs` gives the signed slack under ±5% at the best period.
  Input setup and hold must remain positive after charging all pins for
  the longest input wire's change rounded up to a whole fs. The
  [launch check](../../../wave-lab/reports/calibration/robust/validation/README.md)
  drives operands half a cycle after capture bit zero.
* `shifted_grid_ps` also moves the entire launch bank by ±5% of its
  largest offset from capture bit zero. This extra sensitivity screen
  tightens input and capture margins. For `tile_r3` at the original FF
  and SS points the fastest periods move from 1900 to 2000 ps and
  12400 to 12500 ps.
* `groups` gives the short monitor's table choice, best shared choice
  and ±5% intersection. `conditional` gives minimum period sets with
  the extra rising observations. `tap4` repeats the comparison for
  the longer chain on the original tile and binary dot.
* Two extra SS points at −40 °C and 1.28 or 1.35 V remain in `corners`
  with `in_range: false`. Only `tile_r3` at 1.35 V has an individual
  ±5% solution there. The controller excludes both points.

Run from `wave-eda` with Python 3.10+ and the sibling checkouts. The
offline check recovers the original 48 guarded grids, checks the three
reference envelopes for each tile and recomputes the clock decisions.

```sh
python3 -B -m variation.pvt.study --check
python3 -B -m variation.pvt.mixed --check
python3 -B -m variation.pvt.registered --check
python3 -B -m unittest discover -s variation/pvt
```

To reconstruct the envelopes from raw SDF, propagated clocks and path
reports, first [regenerate the measurements](../../../wave-physical/pvt/datapath/README.md#verify-or-regenerate)
and set `GPURTL` and `SKY130HD` as in the [lab setup](../../../wave-lab/README.md).
[extract.py](extract.py) checks the original three controls byte for byte
against their upstream counterparts before reducing the inequalities.
It writes only to `variation/pvt/build/`.

```sh
nice -n 8 python3 -B -m variation.pvt.extract
for design in tile_cm3100 tile_r3 binary_dot; do
    cmp "variation/pvt/build/$design.json" "variation/pvt/$design.json"
done
```

To repeat the registered comparison, use OpenSTA 2.7.0 with the original
`compact_cut15` netlist and SPEF at the [recorded route](../../../wave-lab/reports/calibration/compact_cut15/manifest.json)
and the [pinned libraries](../../../wave-physical/pvt/lib/README.md).
OpenSTA writes its reports under `variation/pvt/build/registered/`.

```sh
mkdir -p variation/pvt/build
nice -n 8 python3 -B -m variation.pvt.registered > variation/pvt/build/registered.json
cmp variation/pvt/build/registered.json variation/pvt/registered.json
```
