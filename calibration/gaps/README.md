# What happens between calibrated voltages?

The [four-tap table](../pvt/table.json) selects a passing period at each of
14 in-range SKY130 HD library points. Two tests show why that result alone
cannot establish continuous coverage for `tile_cm3100`.

## Leave one voltage out

Keep the routed monitor and its count signatures fixed. Remove one tile
timing sample, refit its signature's preset from the other samples, then
check it against the withheld [routed timing](../../../wave-physical/pvt/datapath/tile_cm3100.json).
Only four voltages have measured neighbors on both sides at the same
process and temperature. All four are at −40 °C. Times are in ps.

| Withheld point | Full fit | Refit | Setup slack | Next-wave hold slack | Guarded grid |
| --- | ---: | ---: | ---: | ---: | --- |
| FF 1.65 V | 3000 | 3200 | +958 | −57 | Fail |
| FF 1.76 V | 2600 | 2700 | +769 | +29 | Pass |
| SS 1.44 V | 10700 | — | — | — | No request |
| SS 1.60 V | 6700 | 6400 | +265 | +880 | Pass |

For example, both TT samples alone select 3200 ps. FF at 1.65 V gives
the same counts but allows only 3152 ps for the longest period. The
3200 ps request can stretch to 3209 ps. Including that FF point in the fit
moves the shared preset to 3000 ps. Withholding SS at 1.44 V instead
removes the only example of `3345`. Rejecting that reading avoids a
launch but leaves a gap in useful operation. The monitor design used
the full set, so this exercise tests the sensitivity of period selection
and cannot estimate a failure rate.

## Check the distance between presets

Let `L` equal half the two-cycle setup requirement and `H` the next-wave
hold limit. At SS and −40 °C, 1.60 V has `H = 7292` ps and 1.44 V has
`L = 9944` ps. The table has no preset between 6700 and 9300 ps.
With [duration guards](../README.md#clock-assumptions), even an ideal
observer needs one of these conditions at every voltage to keep operating.

* For any preset of 6700 ps or less, setup requires `L ≤ 6688` ps.
* For any preset of 9300 ps or more, hold requires `H ≥ 9315` ps.

Each endpoint rules out one group. If `L` and `H` change continuously and
the two groups cover the interval, the closed regions defined by these
inequalities must overlap. Somewhere `H/L` must therefore reach at least
`9315/6688 ≈ 1.393`. The largest ratio in the 14 samples is 1.305. That
measured maximum places no bound on unseen points.

## Two modeled counterexamples

Consider adjacent voltages with the same limiting setup and hold pins.
Move both pin requirements and each tap's rising and falling capture
bounds by the same fraction `f` of their measured changes from the faster
sample to the slower one. Use the larger sensor pulse floor. The fraction
describes changes in delay. The model assigns no voltage to these states.

For a gap between consecutive presets, the shorter preset loses setup
slack as `f` increases. The longer one gains hold slack. The larger slack
is smallest where they are equal. If both are negative, every shorter or
longer preset also fails. Two examples at −40 °C illustrate how the
monitor can respond under this assumption.

* **Unsafe request.** From FF 1.95 to 1.76 V at `f = 807/1367`, both
  probe directions give `1111` with 103.49 ps of aperture margin. The
  2100 ps request misses setup by 63.13 ps. The next preset, 2600 ps,
  misses hold by the same amount.
* **No request.** From SS 1.60 to 1.44 V at `f = 1/4`, the reading is
  `2333` with 500 ps of aperture margin. The decoder has no entry for it.
  The setup requirement on `d00_176_/D:fall` reaches 14355.25 ps. The
  hold limit on `d11_180_/D:rise` reaches 8335.75 ps. Every available
  preset misses setup or hold by at least 979.25 ps.

Even if each signature could use **any** period on the 100 ps grid that
passes all its measured points, the union of choices has no period strictly
between 7100 and 8300 ps. On the SS segment at `f = 2685/11552`, even
those two periods miss setup and hold respectively by 51.62 ps.

## How many periods could cover this model?

An ideal observer can choose any passing period for each operating point.
With all nine presets fixed, it needs **six more** on the 100 ps grid.
One minimum addition is 2500, 5500, 6300, 7700, 8800 and 12200 ps.
Together these exhaust the 15 nonzero four-bit codes. Replacing all
presets reduces the minimum to **11**. One solution in ps is 2200, 2600,
3000, 3400, 5000, 5800, 6700, 7700, 8800, 10100 and 11600. Its largest
gap, 1600 ps, is the smallest possible with 11 settings. The 3400–5000 ps
gap spans separate FF and SS sweeps. The model assumes no path between
those processes. For a uniform grid of multiples of a single step, the
coarsest passing step in 100 ps increments is 400 ps.

The [coverage calculation](coverage.py) includes eight adjacent-voltage
segments at fixed process and temperature, plus the two isolated TT samples.
It moves each scalar timing constraint by the same fraction of its endpoint
change, even where the limiting pins differ. For every grid code, setup
implies the other lower bounds at both ends after expressing slacks in
full-period units. The differences are affine, so this holds throughout
each segment. Setup and hold therefore determine the passing codes.

The solver splits each segment wherever a code gains or loses eligibility.
It checks every resulting interval using exact fractions. Equality passes,
so a code that works inside an interval also works at its ends. Among the
remaining uncovered period ranges, take the smallest upper end. Choosing
that period covers every range a smaller choice within this range could
cover. Repeating gives a minimum set. To minimize the largest spacing
at that count, try increasing spacing limits on the same grid. Advance
as far as each limit allows without exceeding the next required upper end.

### Why the four taps cannot select every modeled period

On the SS −40 °C segment from 1.76 to 1.60 V, the full scalar model gives
the same `2223` reading at `f = 3/8` and `f = 7/8`, with 158.5 and
122.25 ps of tap margin. The first state's hold limit is 5992 ps. The
second state's setup floor is 6033.19 ps. Even before adding source error,
no period works for both states. The decoder rejects `2223`. To operate
at both modeled states, the system would need an additional measurement
that distinguishes them or a change to the data timing.

## Reproduce the checks

From `wave-eda`, run the checks with the sibling `wave-physical` checkout.

```sh
python3 -B -m calibration.gaps
python3 -B -m unittest calibration.gaps.test_gaps
```

The first command rebuilds and compares the table using the archived
[sensor measurements](../../../wave-physical/pvt/monitor/bounds.json),
then prints the holdouts and transitions with matching limiting pins.
`modeled_gaps_after_retuning` lists cases excluded by every choice in the
union. `modeled_ideal_observer` gives the period sets for the full model.
