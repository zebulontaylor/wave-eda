# Plan a new layout from extracted timing

Use `balance.incremental` to choose a delay plan and estimate a launch
period for TT, FF and SS. The plan uses the original mapping at every
round. Each new route supplies measured delays for the next round.

Run from `wave-eda` with the [balancer prerequisites](README.md) and
OR-Tools CP-SAT. The example starts from the unmodified `csa1` trial.
The [physical runner](../../wave-physical/route/README.md) needs the
original RTL, bit counts and floorplan for every replacement.

```sh
trials=../wave-physical/build/trials
out=$(mktemp -d)
python3 -B -m balance.incremental --build "$trials/csa1" --top dot4csa_wave \
  --out "$out/first.json" > "$out/first-estimate.json"
```

With no clock inputs, the search assumes zero capture phase and a 100 ps
period grid. Pass `--strobe ../wave-physical/strobe/results.json` to use
the eight measured phase settings. For a completed gate export, pass the
[programmable clock report](../calibration/README.md) with `--table` to
include the measured launch aperture, clock grid and margin. The report
must match the latest trial and use two-cycle timing. Use
`--fixed-only` to plan for zero phase with the same clock assumptions.

Route the first plan with `--plan "$out/first.json"` and
`--seed-trial "$trials/csa1"`. Suppose the resulting trial is named
`first`. To update the estimate, run

```sh
python3 -B -m balance.incremental --build "$trials/csa1" --top dot4csa_wave \
  --trial "$trials/first" --out "$out/second.json" > "$out/second-estimate.json"
```

Repeat `--trial` in chronological order. The last trial is the parent for
the next route. Pass its path as `--seed-trial` along with the new plan.
The planner checks every trial's mapped connections against the original
and preserves existing delay instance indices where possible.

## Reserve margin under local variation

Use `--ocv-ppm 50000 --margin-ps 25` to require at least 25 ps of timing
margin with ±5% variation. Both options default to the values in `--table`,
or zero without a table. If you change the variation of a programmable
table, also pass `--strobe` so the planner can recompute clock errors.
Use a table generated at the target variation and margin to include the
corresponding launch aperture.

For example, suppose the first trial has a 10 ps
[programmable table](../calibration/README.md) and a
[joint strobe route](../../wave-physical/strobe/integrate/README.md).
Use both reports to plan a faster replacement.

```sh
python3 -B -m balance.incremental --build "$trials/csa1" --top dot4csa_wave \
  --trial "$trials/first" --table "$out/programmable_ocv.json" \
  --joint "$out/joint/integrated_ocv.json" --ocv-ppm 50000 --margin-ps 25 \
  --padding-ppm 0 --out "$out/faster.json" > "$out/faster-estimate.json"
```

The planner shortens early arrivals and lengthens late arrivals from
the common clock insertion floor. This includes clock-to-Q, data wires,
logic and proposed delay stages. It adds 20 ps of differential skew to
setup, next-wave hold, internal separation and the pending-transition
check. It also accounts for variation on the strobe. With `--joint` it
uses the measured shift between the launch and capture banks and the
root mismatch from the integrated report. The two reports must use the
same trial, period grid, variation and reserve.

The variation search gives TT four times its nominal weight when
comparing normalized periods. Use `--tt PS` or `--ss PS` to impose an
upper limit. A limit can rule out every plan on the chosen grid.

For changes in placement and loading, the variation search normally
adds 1.5% of each corner's unpadded timing floor, with a minimum of
one quarter of the grid step rounded down. Override this allowance
with `--padding-ppm`. For example, 30000 reserves 3% of the floor,
while 0 removes the extra allowance. `--slack PS` adds a fixed amount
to the data constraints. These adjustments leave the required
`--margin-ps` in place.

## Choose which branches can change

The full search uses the measured stage delays from all prior trials.
It takes the median for each cell type, corner and transition, then
applies half the difference between that median and the last measurement
on each edited branch. It also applies half the measured change in
launch and capture timing and logic arcs from the latest route. This
limits the effect of one placement on the next estimate.

Use `--repair` after a routed trial to keep the measured internal logic
and change only private chains at capture D pins. This works when adding
delay at a short receiver or removing delay at a late receiver can reopen
the window. If a shared internal path limits separation, use the full
search. A shared delay segment feeding a capture pin requires the full
search as well.

Both searches minimize delay-cell sites and the sum of the periods
normalized by each corner's initial timing floor. They favor small
changes to the previous plan. On large graphs, a backward timing pass
selects candidate loads. All paths remain in the constraints. The solver
checks early and late arrivals, separation at each internal output,
pending transitions, clock widths and the phase limit. It recomputes
the timing bounds from the chosen integer counts before writing the plan.

The default solver time limit is 20 seconds. Exit 0 writes
a proposal and its estimated margins. Exit 1 reports why the search
found no new proposal. Exit 2 reports invalid inputs or tool errors.
Re-extract and [check the new clock settings](../calibration/README.md)
before using a proposed period. The estimate uses the parent's clock
and load information, which can change on the next route.
