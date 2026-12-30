# Reduce receiver area under ±5% data variation

Use an existing balanced 2×2 tile as the starting point for a new layout.
The planner keeps the shared launch registers, their drive strengths and
the internal delay branches. It replaces private chains at all 40 capture
pins and estimates the effect of extra launch clock latency. Delaying launch
trims the padding needed for hold but consumes setup margin and shortens
the time an upstream source has to hold its inputs stable.

## Generate the tile plan

Run from `wave-eda` with the [balance environment](../README.md) and
completed `tile_compact` and `tile_area52` trials. This search uses Python
and OpenSTA. It needs no external optimizer.

```sh
trials=../wave-physical/build/trials
work=$(mktemp -d)
python3 -B -m balance.robust --base "$trials/tile_compact" \
  --seed "$trials/tile_area52" --period-ps 3100 2000 12500 \
  --shift-ps 1160 760 4550 --reserve-ps 560 \
  --out "$work/plan.json" > "$work/estimate.json"
```

The time triples follow TT, FF, SS order. `--shift-ps` gives the expected
increase in launch latency relative to capture. The example estimates three
`clkbuf_1` stages using clock insertions from the
[longer launch chains](../area.md). The clock tree and wire delays change
when the design is placed again. The seed must use the original clock tree.

The command generates 208 data delay cells occupying 1931.8528 µm².
The area excludes the original gates, register sizing and clock tree.
The report gives estimated slack in ps rounded down. Exit 1 means the
timing estimate failed and no plan was written. Exit 2 covers invalid
evidence, bad parameters, missing tools and existing output files.

## How the search trades margin for area

1. Trace each receiver through its existing chain to the last retained
   output. Measure rise and fall arrivals from the routed seed and add
   the proposed clock shift. A receiver chain shared with another pin
   cannot be removed independently, so the search rejects such seeds.
2. Try up to six noninverting stages, with up to three stages of a second
   type at the end. The [stage table](search.py) approximates rise and
   fall delays at compact-tile receiver loads. It uses one fixed delay per
   cell, polarity and corner, including a wire allowance.
3. Use the [variation budgets](../../variation/README.md) for two-cycle
   capture. Shorten early data delays by 5%, lengthen late delays by 5%
   and allow 20 ps differential skew, 5 ps jitter and 1000 ppm drift in
   addition to the seed's uncertainty. Check both setup and hold, internal
   separation and the possibility that a new input cancels a pending
   output. Recheck retained gates and the seed clock pulse floor.
4. Select one chain per output bit for all four copies and all three
   corners. Normalize slack by the ratio of the SS period to the corner
   period. Count 82% of the estimated data-pulse slack to leave extra room
   for load changes. Among chains meeting `--reserve-ps` on this scale,
   choose the smallest area. If none reaches the requested reserve,
   maximize the minimum normalized slack. The final estimate still has
   to pass all checks.

## Measure the new layout

The plan contains data edits. To request the modeled clock change, use
`--launch-clock-stages 3` in the [physical trial](../../../wave-physical/route/README.md#experiment-with-the-launch-clock).
With the same shell variables, start a fresh trial from `wave-physical`.

```sh
cd ../wave-physical
python3 -B scripts/trial.py --name tile_r3 --top tiledcompact_wave \
  --rtl ../wave-array/rtl/tiledcompact.sv --extra-rtl ../wave-array/rtl/dot4compact.sv \
  --bits 64 40 0 --core-um 260 --tile-map build/trials/compact1/dot4compact_wave \
  --launch-clock-stages 3 --plan "$work/plan.json"
```

Use the new route, timing constraints and SDF to select the actual presets.
The estimate freezes existing slews and wiring, uses the original clock
pulse floor and omits external input setup and hold. Before using a preset,
check the actual clock pulse widths and the source drive interval at each
launch register. The source changes inputs half a cycle after the first
capture clock, so the latest launch clock can limit the allowed period.
The [independent validation](../../../wave-lab/reports/calibration/robust/validation/README.md)
checks input timing and the calibrated presets on the extracted layout.

## Compare the estimate with the extracted bounds

The command above reproduces the
[208-stage plan](../../../wave-lab/reports/calibration/robust/validation/plans/tile_r3.json).
The new route occupies 11,184 µm², including the clock tree and excluding
filler and the separate calibration circuits. At each planning period, the
[routed checks](../../../wave-lab/reports/calibration/robust/validation/tile_r3/validation.json)
give the following change in minimum slack. All values are in ps.

| Corner | Planning period | Estimated slack | Routed slack | Limiting routed check |
| --- | ---: | ---: | ---: | --- |
| TT | 3100 | 151 | 277.850 | Setup |
| FF | 2000 | 177 | 165.150 | Next-wave hold |
| SS | 12500 | 580 | 122.761 | Data pulse |

The [selector](../../calibration/README.md) still found one faster
100 ps step at every corner. The [closed-loop results](../../../wave-lab/reports/calibration/robust/validation/tile_r3/ocv/measured.json)
use 3000 / 1900 / 12400 ps and nominal SDF. The ±5% check is static.
It covers the three planning corners. The
[four-tap experiment](../../../wave-physical/pvt/closedloop/README.md)
uses a [different preset table](../../calibration/pvt/tile_r3.json) for
14 in-range library points and checks each launch clock separately.

To reproduce the [smaller plan](../../../wave-lab/reports/calibration/robust/validation/plans/tile_r3m.json),
keep the same base and seed, use a new output path and substitute
`--period-ps 3000 1900 12100 --shift-ps 1100 730 4530 --reserve-ps 360`.
The revised launch shifts approximate the first route's measured clock
offsets. This search cuts 16 cells, but its
[new extraction](../../../wave-lab/reports/calibration/robust/validation/rejected/tile_r3m/bounds.json)
has no SS preset. At 12000 ps a pending transition through
`wp_delay_148_0/A` can be cancelled. At 12100 ps the next wave reaches
`d00_212_/D` too early.

The [targeted follow-up](../../../wave-lab/reports/calibration/robust/validation/plans/tile_r3c.json)
changes three receiver chains in each copy of that smaller plan. At
`_192_/D` it uses four `clkdlybuf4s25_1` stages to shorten the largest
single delay. At `_196_/D` it appends one `buf_1` and at `_212_/D` it
replaces the leading `buf_1` with a `clkdlybuf4s25_1` for more hold margin.
The layout still requests three extra launch buffers, but moving the cells
changes the clock tree as well. The [SS bounds](../../../wave-lab/reports/calibration/robust/validation/rejected/tile_r3c/bounds.json)
now require at least 11800 ps and allow at most 11300 ps on the grid.
Hold at a different receiver, `d11_176_/D`, sets the upper bound.

Run `python3 -B -m unittest balance.robust.test_search` from `wave-eda` for
shared-branch rejection, replica coverage, cost and pulse checks.
