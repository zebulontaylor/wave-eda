# Select tile clocks under local variation

Use [mixed.py](mixed.py) to combine a routed monitor with each layout's
[timing and variation bounds](../../variation/pvt/README.md). The
[decoder](../../../wave-array/calibration/mixed/README.md) maps a complete
history to a code. The external clock source maps that code to a period
for the selected layout. Different blocks can use the same decoder when
every history has the same code assignment. The [nine-row tables](README.md)
use a different monitor and retain their original period choices.

## Choose the monitor

Use [mixed4r](../../../wave-physical/pvt/monitor/mixed4r.json) for one
decoder serving all three layouts. Its eleven rows cover the 14 in-range
points and omit both low-voltage controls. The smallest absolute sensor
margin is 122 ps at FF, −40 °C, 1.65 V. A longer path at SS, −40 °C,
1.60 V determines the fractional bound. Its 189 ps margin on the fourth
tap allows ±0.6265% sensor transit variation.

| Table | Data tolerance without bank displacement, best → selected | Smallest slack with bank displacement |
| --- | ---: | ---: |
| [Compact tile](mixed4r/tile_cm3100.json) | ±5.0356% → ±5.0356% | 9.570 ps hold at FF −40 °C 1.56 V |
| [tile_r3](mixed4r/tile_r3.json) | ±6.2368% → ±5.9442% | 42.950 ps hold at FF −40 °C 1.76 V |
| [Binary dot](mixed4r/binary_dot.json) | Nominal data delays | Bank displacement excluded |

The [mixed4 monitor](../../../wave-physical/pvt/monitor/mixed4.json)
allows ±1.0091% sensor mismatch at supported points. Its ten readings
cover the [compact tile](mixed4/tile_cm3100.json) and the
[nominal binary dot](mixed4/binary_dot.json). Both SS points at 1.60 V
give `3333`. On [tile_r3](mixed4/tile_r3.json), the 100 °C point needs
at most 6600 ps and the −40 °C point needs at least 6800 ps under the
full stress. The eleventh row on `mixed4r` separates them. It selects
6200 ps for `3333` and 7000 ps for `3334`.

## What each tile setting covers

The tile tables require ±5% data delay variation and 20 ps extra
differential clock skew. `standard_grid_ps` is the intersection across
all points sharing one history. The grid includes capture setup,
next-wave hold, internal separation, both pulse checks and the
[launch input apertures](../../../wave-physical/pvt/datapath/README.md).
The selector verifies the nominal grids and graph coverage before
applying the local variation.

The additional launch-bank test moves all launch clocks together by
±5% of the largest measured offset from capture bit zero. Subtract
`bank_shift_fs`, rounded up, from each input and capture slack in
`corners[name].slack_fs`. The two input slacks must remain positive.
The capture slacks can reach zero. A common launch shift preserves
the separation between successive launches inside the block.

1. Retain only the periods passing both tests in `grid_ps`.
2. For each such period, find the largest symmetric data variation
   tolerated by the group with 20 ps extra skew and the launch bank
   at its measured location.
3. Pick the period with the largest tolerance. On a tie, prefer the
   shorter period. `data_limit_ppm` reports this score. Compare it
   with `unshifted_limit_ppm` and `unshifted_period_ps` to see what
   the extra launch test costs.

The selected setting's `margin_fs` measures the tightest remaining
slack at ±5% **including the launch-bank displacement**. The larger
`data_limit_ppm` score excludes that displacement. The binary dot uses
the nominal, maximum-margin policy because some of its individual
points have no ±5% solution.

Sensor mismatch is a separate test. `supported_limit_ppm` applies only
to the measured tap transits. `--mismatch-ppm` rechecks each index,
including possible false requests at the two rejected controls. A
`wrong_request` example changes all sensor transits together while
keeping the data grid fixed. It identifies a request outside the grid
for the policy in that file. A miss on a stressed grid does not imply a
mismatch in a nominal gate simulation.

## Select the fastest passing tile_r3 clock

The optional [fastest profile](mixed4r/tile_r3_fastest.json) keeps all
eleven `mixed4r` codes and selects the shortest passing period in each
`grid_ps`. It applies the same launch-bank test as the default profile.
`unshifted_period_ps` gives the shortest passing period before that test.
The [registered comparison](../../variation/pvt/README.md#compare-the-registered-tile-on-the-same-readings)
shows the speed and timing margin tradeoff. The option applies only to
`mixed4r` and `tile_r3`.

## Verify the tables

From `wave-eda`, use the sibling checkouts and Python 3.10+.

```sh
for design in tile_cm3100 tile_r3 binary_dot; do
    python3 -B calibration/pvt/mixed.py mixed4r "$design" --check "calibration/pvt/mixed4r/$design.json"
done
python3 -B calibration/pvt/mixed.py mixed4r tile_r3 --profile fastest --check calibration/pvt/mixed4r/tile_r3_fastest.json
python3 -B ../wave-array/calibration/mixed/check.py calibration/pvt/mixed4r/*.json
python3 -B -m unittest calibration.pvt.test_mixed
```

The first command verifies the archived tables. Omit `--check` and its
path to print a fresh table. An infeasible table exits 1 with no entries.
That is the expected result for `mixed4 tile_r3`. Bad inputs or a stale
archive exit 2. The decoder check compares every code and history across
all three tables. These static checks cover discrete characterization
points. They cannot bound delay changes between those points.
