# Balance a tile for three or more waves

Use the archived SKY130 HD rise and fall arcs to move delay between branches
of a mapped 2×2 tile. Each launch supplies four new unsigned dot products.
The output registers capture the result K clocks later without a register
inside the arithmetic. These plans use zero capture phase and retain the
64 drive-2 launch registers. The [layout comparison](../../../wave-lab/reports/pareto/README.md)
includes the deeper registered controls and the separate clock-shift trials.

At nominal TT the fastest direct three-wave layout, `tile_k3d`, takes
**1591–1593 ps** between launches including source error. It has 18,435 µm²
of cells and 1,460 delay stages. At 1591 ps the throughput is 628.5 million
tiles/s and capture takes 4773 ps. [Gate trials](../../../wave-physical/pareto/gate/results/pareto_k3d.json)
cover 10,000 launches at each of the three periods. A 100 ps clock grid
misses the entire window. The [corner sweep](../../variation/pareto/README.md)
also rules out K3 on this layout at FF and SS. A different layout,
`tile_k4`, can use K3 at 2300, 1500 and 9000 ps respectively at TT, FF
and SS. Its targeted K4 setting fails.

## Why changing K alone fails

For zero phase and period T, the latest path with setup and uncertainty
must fit within `K × T`. The earliest path after subtracting hold and
uncertainty must reach `(K − 1) × T`. At each gate there is still only one
period between consecutive waves. Compare that period with both the output
spread including its guard and the delay of a pending event at the consumer.

On [tile_cm2700](../../../wave-physical/pareto/route/tile_cm2700.json)
the TT setup and hold spans are 5213 and 3013 ps. At K3 the upper limit
is 1506 ps. Internal spread alone requires 1994 ps, and consumer pulses
need at least 2188 ps. A common phase offset moves the endpoint bounds
together and leaves both internal limits unchanged.

The [continuous experiment](floors.json) strips existing delay stages,
preserves the measured arithmetic arcs, and allows any nonnegative pure
delay at each load. One value applies to both polarities on each branch.
The linear program enforces all possible extrema at every reconvergence,
plus the largest downstream consumer delay on each retained gate output.

| TT arc source | K2 (ps) | K3 (ps) | K4 (ps) | K5 (ps) | K6 (ps) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tile_cm2700` | 2004.70 | 1336.47 | 1107.17 | 1107.17 | 1107.17 |
| `tile_k3` | 2065.36 | 1376.90 | 1185.59 | 1185.59 | 1185.59 |

These optimistic model minima omit quantization, new loading, delay-cell
pulse loss and local variation. The plateau applies to these fixed arcs and
constraints. Changing the arithmetic or cell strengths changes the problem.
For example, a [K5 proposal](k5_estimate.json) adds 1464 delay stages
(11,026 µm²). It needs 1644 ps for pending events and at most 1497 ps
for hold. This proposal was rejected before routing.

## Recreate a plan offline

Run from `wave-eda` with Python 3.10+, NumPy and SciPy. The archived
solutions used SciPy 1.15.3. Different HiGHS versions can choose different
equal-cost branches. Use the exact saved plans for [physical replay](../../../wave-physical/pareto/route/README.md).

```sh
work=$(mktemp -d)
src=balance/pareto
python3 -B -m balance.pareto --floors-through 6
python3 -B -m balance.pareto --seed "$src/feedback.json.gz" --floors-through 6
python3 -B -m balance.pareto --cycles 3 --target-ps 1850 --margin-ps 450 \
  --feedback "$src/feedback.json.gz" --kernel "$src/kernel.json.gz" \
  --replicas d00 d01 d10 d11 --out "$work/k3b.json" > "$work/estimate.json"
cmp "$work/k3b.json" "$src/plans/tile_k3b.json"
python3 -B -m unittest discover -s balance/pareto
```

The first two commands regenerate the two rows of the table. The third
produces a [1104-stage proposal](tile_k3b.json) with an estimated TT
intersection of 1817–1943 ps. The planner writes a new file only if the
target is inside each seed's estimated TT window. Failure exits 1 and
leaves the output unwritten. The other corners are reported independently.
The margin reserves time in the continuous search. Rounding, reanalysis and
routing can consume it.

| Proposal | K | Target / margin (ps) | Timing sources |
| --- | ---: | ---: | --- |
| [tile_k3](tile_k3.json) | 3 | 2020 / 350 | Default seed alone, omit kernel, feedback and replica options |
| [tile_k3b](tile_k3b.json) | 3 | 1850 / 450 | As above in the shell example |
| [tile_k4](tile_k4.json) | 4 | 1700 / 375 | Same two seeds and four replicas |
| [Rejected K5](k5_estimate.json) | 5 | 1500 / 275 | Same two seeds and four replicas |

The first proposal rounds each delay separately. With replicas, the
planner checks that the corresponding input and output arcs match the
kernel, then fits a common timing model. It picks a chain for each sink in
topological order, carrying previous rounding errors forward and accounting
for pending stages. Only corresponding load pins share a decision. Launch
bits physically shared by two products remain shared in the full-graph
checks on both seeds.

## Retune gate sizes and delay stages

The [search settings](searches.json) identify every seed, margin and
starting plan. Repeated seed names weight the fit, with one check per
distinct seed in the [saved estimates](estimates.json). The three initial
proposals for gate sizing feed the [fixed-parasitics size search](../../../wave-physical/pareto/sizing/README.md).
The later plans use 220 resized arithmetic gates and 64 resized launches.

| Routed trial | Delay proposal | Additional size selection |
| --- | --- | --- |
| `tile_k3d` | [kh3-1600-320](plans/kh3-1600-320.json) | [kh3s](../../../wave-physical/pareto/sizing/kh3s.json) |
| `tile_k3e` | [kj3-1475-270-270](plans/kj3-1475-270-270.json) | [kj3s1475](../../../wave-physical/pareto/sizing/kj3s1475.json) |
| `tile_k4b` | [kh4-1450-250](plans/kh4-1450-250.json) | [kh4s](../../../wave-physical/pareto/sizing/kh4s.json) |
| `tile_k3f` | [km3-1450--35](plans/km3-1450--35.json) | Already included |
| `tile_k3g` | [kl3-1400-a](plans/kl3-1400-a.json) | Already included |
| `tile_k3h` | [kl3-1460-d](plans/kl3-1460-d.json) | Already included |

To reproduce the initial three-wave proposal before gate sizing and the
last delay plan, run these commands from `wave-eda`. The second requires a
C++17 compiler on `PATH` as `c++`. The scoring library builds in a temporary
directory. Use any case in `searches.json` to check a separate search.

```sh
python3 -B -m balance.pareto.local kh3-1600-320 --verify
python3 -B -m balance.pareto.local kl3-1460-d --verify
```

Here `--verify` checks reproduction of the archived edits. The local
search can save interim and rejected proposals with `--out`. Read the
reported data windows and seed clock floors separately. Delay estimates
use a first-stage allowance for slower transitions from arithmetic gates.
The [scorer](score.cpp) tries a replacement chain at one kernel input in
all four copies, recomputes path extrema and pulse costs, and minimizes
a smooth maximum of violations. Each saved plan gets a separate timing
pass including internal separation at every added stage.

The [unrouted K4 alternative](plans/kl4-1390-a.json) projects a TT
data window of 1381–1402 ps across two models, below the first seed's
1418 ps clock pulse floor. Even when all seed screens pass, a fresh route
can move the limiting branch. The `tile_k3h` data estimate spans 1460–1477 ps
across four models. After routing, setup requires 1458 ps and hold allows
1457 ps. A pulse at `d10_170_/Y` feeding `d10_197_/B2` independently
requires 1502 ps. All projections exclude additional source error and ±5%
variation. Use the [measured comparison](../../../wave-lab/reports/pareto/README.md)
for operating settings.

## Refresh the timing inputs

The compressed JSON files preserve numeric arcs and their original order.
Each carries a trial manifest digest and a mapped netlist digest. A seed's
inserted stages are bypassed when exporting, while register drives and
measured cell and wire costs remain. This approximation retains the
original loads' impact on slew. To rebuild from [routed trials](../../../wave-physical/route/README.md),
set `SKY130HD` as for routing and put OpenSTA on `PATH`.

```sh
trials=../wave-physical/build/trials
out=$(mktemp -d)
python3 -B -m balance.pareto.snapshot --base "$trials/tile_compact" \
  --seed "$trials/tile_cm2700" --top tiledcompact_wave --out "$out/arcs.json.gz"
```

Use `tile_k3` as the seed for `feedback.json.gz`. For `kernel.json.gz` use
`compact1` as both base and seed with top `dot4compact_wave`. Files named
`tile_*-tt.json.gz` retain only the TT corner from the named route.
The [sizing workflow](../../../wave-physical/pareto/sizing/README.md)
regenerates the two `drive-*.json.gz` snapshots on the original SPEFs.
