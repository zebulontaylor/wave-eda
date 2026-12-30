# Select presets from measured tap histories

The [four-tap controller](../../../wave-array/calibration/pvt/README.md)
can use the same nine readings for the [compact tile](table.json),
the [binary dot product](binary_dot.json) and [tile_r3](tile_r3.json).
Program the clock source with the periods for the selected layout.
Each table covers the 14 in-range
[SKY130 HD library points](../../../wave-physical/pvt/lib/manifest.json).
All omit the SS controls at −40 °C and 1.28 or 1.35 V. A missing history
blocks the request in RTL. That response also needs working control
logic at the actual supply.

For tile clocks with ±5% data delay variation, 20 ps extra skew and
launch-bank displacement, use the [eleven-row decoder and tables](MIXED.md).
That experiment changes the sensor as well as the lookup.

## Rebuild a table

Run from `wave-eda` with Python 3.10+ and the sibling checkouts. The
commands read the archived [data-path grids](../../../wave-physical/pvt/datapath/README.md)
and [monitor timing](../../../wave-physical/pvt/monitor/bounds.json).
No physical build directory is needed.

```sh
p=../wave-physical/pvt
python3 -B calibration/pvt/table.py "$p/datapath/tile_cm3100.json" "$p/monitor/bounds.json" --check calibration/pvt/table.json
python3 -B calibration/pvt/table.py "$p/datapath/binary_dot.json" "$p/monitor/bounds.json" --check calibration/pvt/binary_dot.json
python3 -B calibration/pvt/table.py "$p/datapath/tile_r3.json" "$p/monitor/bounds.json" --check calibration/pvt/tile_r3.json
python3 -B calibration/pvt/solve.py "$p/datapath/tile_cm3100.json" "$p/taps/results.json" --check calibration/pvt/results.json
python3 -B -m unittest discover -s calibration -p test_pvt.py
```

Omit `--check` to write JSON to stdout. [table.py](table.py) exits 0 for
a complete lookup and 1 if any supported case lacks a guarded reading or
a shared period. On failure `entries` is empty. Invalid inputs or a stale
archive exit 2. [solve.py](solve.py) reports the original two-tap result
even when infeasible. Add `--require-controller` to exit 1 on that failure.

## Decide which readings can share a period

1. Join the routes by library name and hash. Reconstruct the exact passing
   periods on the 100 ps grid. Keep setup, next-wave hold, internal separation,
   clock pulses, directional pulse checks and launch timing in the decision.
2. For each tap record the first reference edge `k` that sees the new value.
   Require the old value through edge `k−1`. Both probe directions must
   agree under 20 ps uncertainty and reference durations of 9985–10015 ps.
   The four counts run nearest to farthest. The controller checks all ten
   samples for each probe, including the settled value.
3. Intersect the period sets of **all** cases with the same counts. Choose
   the period maximizing the group's worst remaining margin (`margin_fs`),
   preferring the shorter period on a tie. An empty intersection means that
   no rewrite of that preset can cover the group. `conflict` identifies
   a subset that still fails after removing unrelated cases.
4. Keep code zero for faults. Assign the remaining codes in count order.
   A decoder for a different set of counts needs updated hardware rows.
   Check them with `python3 -B ../wave-array/calibration/pvt/check.py`.

Counts `1122` occur at both TT points and FF at −40 °C,
1.65 V. The compact tile's common choices are 2900, 3000 and 3100 ps. The selected
3000 ps retains at least 144 ps across this group. The binary dot uses
2800 ps for the same reading. The minimum group margins across the nine
entries are 129 ps for the compact tile, 135 ps for the binary dot and
128 ps for `tile_r3`. These margins use nominal data delays with clock
duration guards. Local variation requires a separate sweep.

Even with perfect knowledge of the operating point, the compact tile and
binary dot each require eight different periods to cover the 14 grids.
The minimum for `tile_r3` is seven. `ideal_cover_ps`
gives one minimum set. The [search](probes.py) tries every code covering
one outstanding case and solves the remaining cases recursively.

`sufficient_taps` lists a smallest subset of the measured taps that can
distinguish all incompatible groups. Each branch splits a group without
a common setting. A fault is the only allowed action for a negative control.
The compact tile and binary dot require all four taps. For `tile_r3`,
taps 0, 2 and 3 suffice if the decoder groups the counts again and the
source uses periods shared by the new groups. The saved table keeps all
four taps. Removing a load or changing tap positions requires new timing.

## How a valid reading can select an unsafe period

Use `--mismatch-ppm` to reduce every early sensor transit and increase
every late one by the given fraction. This holds the tile, reference guards,
signed setup and hold requirements fixed. The selected monitor tolerates
±2148 ppm (±0.2148%) at the measured points. At SS, −40 °C and 1.44 V,
the fourth tap's falling edge has just 86 ps of guarded hold reserve
at capture 4. At 2149 ppm its history is no longer guaranteed.
An uncertain sample need not produce a deterministic error.

`wrong_request` searches a different case. Scale every sensor transit
in the same direction and require a **definite** history on both probes.
For each target count, the previous hold check sets a lower bound on
the scale and the new setup check sets an upper bound. Intersect those
bounds over all eight transitions. At the same SS point, shortening sensor
delays by 1.784% changes `3345` to `3344`. The compact tile then requests 9300 ps
outside its 10000–11400 ps grid. The binary dot requests 8500 ps outside
9400–10100 ps. Repeating the same measurement cannot catch this shift.

These are sensitivity tests at discrete points on a single extracted
wiring model per layout. They do not measure sensor mismatch or continuous
coverage. See the [voltage holdouts](../gaps/README.md) and the
[gate comparison](../../../wave-lab/reports/calibration/pvt/README.md).
For a new block, regenerate the per-point grids and test every group again.
If a group conflicts, refine the measurement, change the path timing or
block that history. An arbitrarily long clock can violate next-wave hold.

## Other sensor choices

The [longer four-tap chain](../../../wave-physical/pvt/monitor/tap4.json)
gives [eight tile presets](tap4.json) and tolerates ±1.0955% sensor
transit variation at the 14 supported points. At this stress the 1.28 V
control has an uncertain count, but every possible reading still misses
the approved histories. `possible_false_accepts` flags any exceptions.
Its `3345` reading merges SS at 100 °C and 1.40 V with SS at −40 °C
and 1.44 V. The tile can share 10100 ps there. The
[binary dot cannot share a code](tap4_binary.json). Repeat the `table.py`
commands with `monitor/tap4.json` and the corresponding archives.
Expect exit 1 for the binary dot even when the archive matches.

The [original two taps](results.json) return the same reading at FF,
−40 °C and 1.56 or 1.65 V. The near tap changes on edge 1 and the far
tap on edge 2. The tile requires 3200–3600 and 2800–3100 ps respectively.
At 1.76 V, the far tap can cross the first sampling aperture. The solver
includes the point in **both** possible request groups and marks it
unclassified. The original lookup has no safe period for any of the
three groups once uncertain resolutions are included.

A hypothetical counter could reuse the two taps and repeat the measurement
at different reference rates. `alternatives` searches 100–25600 ps in 100 ps
steps and allows a longer settling interval. At nominal sensor delays,
4500 and 10400 ps suffice. The 4500 ps setting is below the
[original controller's SS minimum](../../../wave-physical/clock/README.md).
`constrained_reference` limits the search to 9000–25600 ps and five
capture slots, reselecting references at each stress. At ±2% sensor
mismatch, four periods suffice (9200, 10400, 13100 and 15400 ps).
At ±3%, no combination of these candidate references distinguishes all
incompatible cases. This search checks the measured sensor apertures
and pulse widths. It excludes controller timing, reference switching
and clock generation. The hardware uses one fixed 10000 ps reference.
