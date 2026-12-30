# Balance short branches in a routed wave region

For automatic period and phase selection, use the [incremental planner](incremental.md).
It learns from earlier extractions and proposes a complete replacement plan
for the same mapping. The commands below set explicit targets at zero phase.

Choose a target launch period for a two-cycle receiver with zero capture phase.
The planner chooses individual load pins for noninverting delay chains. For
example, delaying `g/A` leaves other loads on that net connected to the original
driver. Delaying a shared gate's input affects every path through that gate.
The solver propagates both changes through the full graph.

Run from `wave-eda` with Python 3.10+, OpenSTA 2.7 on `PATH` and `SKY130HD`
pointing to the same libraries as the [physical trial](../../wave-physical/route/README.md).
The default planner also needs NumPy and SciPy 1.9+ with `scipy.optimize.milp`.
Use completed [arithmetic trials](../../wave-lab/reports/arithmetic/README.md)
that include `trial.json`, the mapped netlist, the routed netlist, SPEF and
all three corner reports. The frozen timing bounds alone omit branch delays.

## Plan and check the carry-save dot product

Start from the unmodified `csa1` trial. At 3000 ps the earliest receiver path
needs 2179 ps of additional hold margin and the worst internal output misses
separation by 168 ps. Padding only the receiver inputs leaves that internal
failure in place.

```sh
trials=../wave-physical/build/trials
work=$(mktemp -d)
python3 -B -m balance --build "$trials/csa1" --top dot4csa_wave \
  --tt 3000 --slack 110 --depth 6 --out "$work/plan.json" > "$work/estimate.json"
```

The command writes a new plan only when the estimate passes. Each edit names
a `sink` input pin, a `cell` type and a serial `count`. The `mapped_sha256`
binds the plan to the unmodified `mapped.v`. To evaluate a new proposal, give
the [physical trial runner](../../wave-physical/scripts/trial.py) the original
top and RTL arguments, a new trial name and `--plan "$work/plan.json"`.
It places and routes the edited netlist, extracts a new SPEF and times every
corner. Compare that trial with the original using `--plan` and `--trial`.

To repeat the measured comparison directly, use the
[saved 44-cell plan](../../wave-lab/reports/arithmetic/plans/csa2.json)
and its matching `csa2` route. The solver can choose different placements
when several plans have equal cost.

```sh
python3 -B -m balance --build "$trials/csa1" --top dot4csa_wave \
  --tt 3000 --ff 1900 --plan ../wave-lab/reports/arithmetic/plans/csa2.json \
  --trial "$trials/csa2" > "$work/comparison.json"
```

The TT checks at 3000 ps show why each physical edit needs reanalysis.
All slacks below are in ps.

| Check | Original | Estimate | Routed |
| --- | ---: | ---: | ---: |
| Setup | 1791 | 156 | 231 |
| Next-wave hold | −2179 | 116 | 145 |
| Internal separation | −168 | 391 | 502 |

The routed windows are 2885–3145 ps at TT and 1816–2028 ps at FF. SS has
a 12588 ps lower bound and a 10998 ps upper bound, so adding `--ss 12500`
to the comparison makes it exit 1. Using a separate period per corner
requires a way to select it on the device. `common_window` tests one period
across all three regardless of the requested targets.

## Target the slow corner

The [greedy strategy](greedy.py) works backward from the receivers for one
requested corner. For each load, it spends the available setup slack and
passes the remaining hold deficit upstream. It rechecks shared paths and
screens each added cell for a possible cancellation when the next input
arrives before the previous output settles. This extra screen uses modeled
stage delays and cannot predict pulse filtering after routing.

Use the SS delay model to generate the
[141-cell carry-save plan](../../wave-lab/reports/arithmetic/plans/csa4.json).
The command below uses the same `trials` and `work` directories as above.

```sh
python3 -B -m balance --build "$trials/csa1" --top dot4csa_wave \
  --strategy greedy --ss 12400 --slack 350 --cell clkdlybuf4s25_1 \
  --out "$work/ss-plan.json" > "$work/ss-estimate.json"
python3 -B -m balance --build "$trials/csa1" --top dot4csa_wave \
  --tt 3200 --ff 2000 --ss 12450 --plan ../wave-lab/reports/arithmetic/plans/csa4.json \
  --trial "$trials/csa4" > "$work/csa4.json"
```

Extraction moved the SS lower bound above the 12400 ps planning target.
The saved layout passes at 12450 ps with 44 ps of setup slack and 26 ps of
hold slack. Its SS window is only 12428–12476 ps. At TT it passes from
3058–3429 ps and at FF from 1927–2171 ps. The extra cells bring pre-filler
area to 4649 µm², above the registered cut's 3739 µm².

To widen the slow-corner window, rerun the greedy search with
`--ss 12450 --slack 900` and a new output path. This yields the
[185-cell plan](../../wave-lab/reports/arithmetic/plans/csa5.json).
The `csa5` route admits 12431–13353 ps at SS and occupies 5087 µm².
Check that trial with `--tt 3200 --ff 2000 --ss 12800`. Both plans still
need different clocks for different corners.

## Minimize delay-cell area across corners

The [mixed planner](mixed.py) chooses one set of delay chains for all
requested periods. It minimizes the number of occupied SKY130 HD sites,
each 1.2512 µm². Planning with `--strategy mixed` needs OR-Tools CP-SAT
(tested with `ortools==9.14.6206` and its Python dependencies). Checking an
existing plan with `--plan` needs no optimizer.

Run from `wave-eda` with `trials` and `work` set as above. First find
promising load pins with a greedy SS search on the compact dot product.
Then let CP-SAT choose new counts and cell types on those pins for three
corner periods under an 800 µm² delay-cell budget. Repeat `--candidate-plan`
to include pins from other plans for the same mapping. Omitting this option
searches every load within the selected depth and can take much longer.

```sh
python3 -B -m balance --build "$trials/compact1" --top dot4compact_wave \
  --strategy greedy --ss 9250 --slack 1000 --cell clkdlybuf4s25_1 \
  --out "$work/loads.json" > "$work/loads-estimate.json"
python3 -B -m balance --build "$trials/compact1" --top dot4compact_wave \
  --strategy mixed --palette dlygate4sd3_1 clkdlybuf4s25_1 --depth 7 \
  --tt 2700 --ff 1690 --ss 10500 --corner-slacks 130 81 650 \
  --candidate-plan "$work/loads.json" --area-limit 800 --time-limit 30 \
  --out "$work/new-plan.json" > "$work/new-estimate.json"
```

`--palette` lists stage types in order from driver to load. It defaults
to `dlygate4sd3_1 clkdlybuf4s25_1 buf_1`. Each branch can use up to five
`buf_1` stages and up to twelve of each other type. Repeated edits to one
sink append segments in plan order. A segment with `"also": ["h/A"]` feeds
both the named sink and `h/A` from the same chain. These pins must still
share a driver when that edit is applied. The planner emits individual
chains. [Sharing their common prefixes](../../wave-physical/scripts/share_delays.py)
changes loading and requires another route. The reported `delay_area_um2`
counts shared stages once and excludes the original logic and clock tree.

`--corner-slacks` supplies TT, FF and SS planning margins in ps. To screen
for data pulses, the mixed planner also reserves twice each margin between
a pending output transition and the next input. For a new delay stage it
checks the opposite edge, including accumulated rise/fall differences
along the chain. For existing gates it uses the largest delay at that
input. The solver rounds early arcs down and late arcs up to integer ps.
It uses four workers and accepts a feasible solution at the time limit
or within 1.5% of the area bound. The returned plan can vary between runs.

Use the [saved carry-save plan](../../wave-lab/reports/calibration/plans/mix4.json)
to compare a mixed repair with the single-cell `csa4` search above.
Its 104 delay cells occupy 859.5744 µm².
The layout occupies 4099 µm² before filler.

```sh
python3 -B -m balance --build "$trials/csa1" --top dot4csa_wave \
  --tt 3400 --ff 2100 --ss 13100 --trial "$trials/mix4" \
  --plan ../wave-lab/reports/calibration/plans/mix4.json > "$work/mix4.json"
```

The routed SS static window spans 12602–13176 ps. Its
[directional pulse diagnostic](../../wave-physical/gate/inertial/README.md)
raises the lower bound to 13010 ps for gate replay. In the comparison,
`pulse_floor_ps` checks the clock pulse width. `modeled_pulse` estimates
the minimum period for data transitions separately. It uses the graph's
combined wire and cell delays and can differ from the SDF diagnostic.
`targets_met` covers the static checks including clock pulses. Check data
pulses and replay the timed netlist before selecting an operating period.

## Check a mixed plan on the compact dot product and tile

The [compact plan](../../wave-lab/reports/calibration/plans/compact_mix1.json)
uses 31 `dlygate4sd3_1` and 44 `clkdlybuf4s25_1` stages. The mixed search
targeted TT, FF and SS periods of 2700, 1690 and 10500 ps with planning
margins of 130, 81 and 650 ps. The resulting route occupies 3373 µm².
Use its selected operating periods for the comparison below.

The [tile mapping](../../wave-physical/scripts/tile_map.py) repeats the
delay plan four times and raises the drive strength of 64 shared launch
registers. The [tile plan](../../wave-lab/reports/calibration/plans/tile_cm2700.json)
therefore needs `--trial`. The comparison checks each resize and connection
against the mapped trial. It reports only `before` and `routed` because
the stage model cannot estimate a resized driver's slew.

```sh
plans=../wave-lab/reports/calibration/plans
python3 -B -m balance --build "$trials/compact1" --top dot4compact_wave \
  --tt 2700 --ff 1700 --ss 10400 --plan "$plans/compact_mix1.json" \
  --trial "$trials/compact_mix1" > "$work/compact.json"
python3 -B -m balance --build "$trials/tile_compact" --top tiledcompact_wave \
  --tt 2800 --ff 1800 --ss 10700 --plan "$plans/tile_cm2700.json" \
  --trial "$trials/tile_cm2700" > "$work/tile.json"
```

Both comparisons report `targets_met: true` with separate corner periods.
To check another tile, substitute its name in both the plan and the trial
paths and use its TT, FF and SS periods below. Times are in ps. Routed
area includes the resized registers and clock tree. It excludes filler
and [calibration hardware](../../wave-lab/reports/calibration/README.md).

| Tile | Stages | Routed µm² | TT / FF / SS | SS static window | SS data-pulse floor |
| --- | ---: | ---: | --- | --- | ---: |
| [tile_cm2700](../../wave-lab/reports/calibration/plans/tile_cm2700.json) | 300 | 12271 | 2800 / 1800 / 10700 | 10474–11018 | 10298 |
| [tile_cm3100](../../wave-lab/reports/calibration/plans/tile_cm3100.json) | 288 | 12075 | 3200 / 2100 / 12400 | 11544–13257 | 10724 |
| [tile_area52](../../wave-lab/reports/calibration/plans/tile_area52.json) | 208 | 11292 | 2900 / 1900 / 11100 | 10851–11153 | 10951 |

The smaller `tile_area52` shares common prefixes. Its SS hold margin is
only 53 ps at 11100 ps, before clock-source error. To explore similar
plans, rerun the mixed command with `--tt 2820 --ff 1780 --ss 11000`,
`--corner-slacks 60 37 300`, `--area-limit 565` and a fresh output path.
Share the resulting chains before mapping them onto the tile. Use the
saved tile plan for an exact replay.

## Choose the search and interpret the result

- Supply one or more of `--tt`, `--ff` and `--ss` in integer ps for the default
  mixed-integer solver. One set of edits must satisfy all requested periods.
  Other corners are reported at the first requested period in TT, FF, SS
  order. Only requested corners count toward `targets_met`.
- `--depth 0` restricts edits to receiver D pins. Each extra level admits
  another gate upstream. Omit the flag to consider every data input.
  `--cell` selects one stage type for the default and greedy searches.
  The default is `sky130_fd_sc_hd__dlygate4sd3_1`.
- `--slack` reserves extra planning margin in ps on setup, hold and internal
  separation. It covers estimation error only. The extracted timing check
  keeps the input guard and uncertainty and requires nonnegative slack.
  If a trial misses, compare its limiting pins with the estimate, increase the
  planning margin or change the period, and generate a fresh plan from the
  original build. For the four-unit tile, 140 ps of planning margin at
  3200 ps left an empty TT window. With `--tt 3400 --slack 250` and
  `--depth 8 --time-limit 40` on `tiledcsa_wave`, the 442-cell `tiledcsa4` trial
  reached 3361–3513 ps at TT and 2134–2190 ps at FF. SS still failed.
- `--plan` alone estimates an existing plan. With `--trial`, the final
  decision uses the new routed reports. Each corner lists limiting checks,
  pin counts, pulse floor and endpoint transitions ordered by original
  hold slack. A passing timing check still needs timed functional replay.
- Exit 0 means the requested targets pass at the reported `stage`. Exit 1
  means a timing failure. Exit 2 covers invalid evidence, missing tools,
  an existing output path or no usable plan. A time limit without a
  solution does not establish infeasibility.

## Timing and rejection checks

[OpenSTA](arcs.tcl) exports wire and cell delays for each transition.
The [reader](physical.py) compares the full cell arc multiset against
the linked Liberty cells and every data wire against Yosys connectivity.
It checks both transitions at each endpoint and every mapped internal
output, including new delay stages. It rejects missing arcs, changed
hashes, incomplete annotation, electrical violations and incomplete clock
pulse checks. Before optimizing, it reproduces the original endpoint and
internal arrival bounds within 1 ps to allow for exported precision.

The [mixed-integer model](graph.py) minimizes delay-cell count with up to
16 stages per load. A branch count is shared across transitions and corners.
For each incoming arc, the destination's early bound cannot exceed that
path's early arrival, and the late bound must cover that path's late arrival.
The [two-cycle inequalities](../timing/README.md) constrain the endpoints.
All four early/late polarity pairs constrain internal separation, with an
extra 2 ps for rounding. The planner targets a 3% relative optimization gap
and can use a feasible incumbent at the time limit, which defaults to 20 s.
It recomputes all extrema independently from the rounded integer counts.

The [stage model](__main__.py) uses fixed rise/fall increments in ps.
For the default cell, these are 530/545 at TT, 368/358 at FF and 1920/2110
at SS, based on a repeated cell chain with a wire allowance. The estimate
keeps the original routed loads, slews and clocks. Replacing an input load
can affect sibling branches. Only the re-extracted trial measures those
changes and the new capture requirements.

Run `python3 -B -m unittest discover -s balance` for shared fanout,
reconvergence, missing transition and rejected repair examples. The
solver tests skip when their SciPy MILP or OR-Tools dependency is unavailable.

## Reduce the area of receiver chains

The [receiver pass](endpoints.py) keeps the greedy plan's internal edits
and tries slower delay cells at capture D pins. For each replacement it
chooses the smallest stage count that meets hold on both edges, checks
setup and compares the occupied cell sites. It keeps the original chain
unless the replacement saves area.

The `--endpoint-quiet-ps` option reserves time between one wave's latest
delay-cell output and the next wave's earliest input. The pass uses the
larger of this value and `--slack`, in addition to the internal guard and
uncertainty. This extra test applies only to replacement chains. Check
the [routed pulse diagnostic](../../wave-physical/gate/inertial/README.md)
for the complete circuit.

From `wave-eda`, start with the unmodified `tile_clone` route that
replicates the mapped carry-save kernel four times. Generate the
[wider-margin tile plan](../../wave-lab/reports/calibration/plans/tile_clone_robust.json)
using the slow-corner model.

```sh
trials=../wave-physical/build/trials
work=$(mktemp -d)
python3 -B -m balance --build "$trials/tile_clone" --top tiledcsa_wave \
  --strategy greedy --ss 16800 --slack 2050 --cell clkdlybuf4s25_1 \
  --endpoint-quiet-ps 3105 --out "$work/plan.json" > "$work/estimate.json"
```

The receiver pass reduces the estimate from 918 to 719 delay cells.
The physical trial occupies 18,799 µm² and admits 16,609–17,939 ps
at SS. Its TT and FF windows require separate clock settings. See the
[variation study](../../wave-lab/reports/variation/README.md) for the
simulated effect of changing delays in different parts of the tile.

### Share delay stages on the compact tile

For loads on the same net, [share_delays.py](../../wave-physical/scripts/share_delays.py)
can share the first stages of compatible chains. On the `tile_compact`
mapping, limiting each group to three loads reduces the delay-cell count
from 477 to 446 and the delay-cell area from 4,782 to 4,472 µm². Use the
same `trials` and `work` directories as above.

```sh
python3 -B -m balance --build "$trials/tile_compact" --top tiledcompact_wave \
  --strategy greedy --ss 13300 --slack 1650 --cell clkdlybuf4s25_1 \
  --endpoint-quiet-ps 2050 --out "$work/individual.json" > "$work/individual-estimate.json"
python3 -B ../wave-physical/scripts/share_delays.py --build "$trials/tile_compact" \
  --plan "$work/individual.json" --max-loads 3 --out "$work/shared.json"
```

Sharing changes the load on each common stage. Route the
[shared plan](../../wave-lab/reports/calibration/plans/tile_compact_robust.json)
as `tile_compact_robust` and check the new extraction at the calibrated periods.

```sh
python3 -B -m balance --build "$trials/tile_compact" --top tiledcompact_wave \
  --tt 3800 --ff 2300 --ss 14100 --plan "$work/shared.json" \
  --trial "$trials/tile_compact_robust" > "$work/shared-comparison.json"
```

The routed tile occupies 13,612 µm² before filler. At 14,100 ps its
SS setup and next-wave hold slacks are 1,636 and 846 ps, respectively.

## Trade data padding for launch-clock delay

The [area planner](area.md) estimates how many delay cells a later launch
edge can save. It also explains how to measure the clock offset after
routing and check whether the stream inputs stay stable at that edge.
