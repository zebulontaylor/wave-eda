# Plan data delays for a later launch edge

Delaying all launch clocks by `s` ps increases the shortest path's hold
slack by `s` ps and consumes the same amount of setup slack. It leaves the
separation between waves on internal paths unchanged. The
[planner](area.py) uses this tradeoff to reduce the number of data delays.

Start with the [unmodified compact tile](../../wave-physical/route/README.md#replicate-a-mapped-kernel).
From `wave-eda`, use the [balance environment](README.md) and set `base` to
that trial's directory. Give the expected increases in launch latency
relative to capture in TT, FF, SS order. All time arguments are in ps.

```sh
base=../wave-physical/build/trials/compact_tile
work=$(mktemp -d)
python3 -B -m balance.area --build "$base" --top tiledcompact_wave \
  --ss 13500 --skew-ps 1400 900 5000 --upstream 6 \
  --setup-margin 900 --hold-margin 1050 --pulse-margin 1500 \
  --out "$work/plan.json" > "$work/estimate.json"
```

The search works backward from the receiver at SS. At each load it
compares chains of one cell type with chains that end in one or two
cells of a second type. It charges 240 ps per occupied placement site, based on
the 1920 ps rise delay of an eight-site `dlygate4sd3_1`. The remaining
hold or pulse deficit at the driver costs `--upstream` times its value.
Increasing this weight favors fixing a short path closer to the receiver.

The period and margins guide the search. The planner then recomputes the
period interval at each corner, including the directional pulse limit
at added stages. If any interval is empty it exits with code 1 and writes
only the estimate. Use a fresh output file for each plan.
`data_delay_area_um2` counts only data delays.

## Check a routed plan

The command above generates the first plan below. Use the second row's
arguments and a fresh output path to generate the smaller plan.
The margin columns follow the order of the command.

| Saved data plan | `--ss` | `--skew-ps` | Setup | Hold | Pulse | `--launch-clock-stages` |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| [tile_cskew1](../../wave-lab/reports/calibration/plans/tile_cskew1.json) | 13500 | 1400 900 5000 | 900 | 1050 | 1500 | 11 |
| [tile_cskew2](../../wave-lab/reports/calibration/plans/tile_cskew2.json) | 12500 | 1680 1080 6000 | 600 | 900 | 1100 | 9 |

Repeat the tile route with the same mapped kernel, a new name,
`--plan "$work/plan.json"` and the corresponding
[launch-clock stage count](../../wave-physical/route/README.md#experiment-with-the-launch-clock).
The modeled shifts stay in the estimate. The routed clock tree determines
the actual offsets in `trial.json` and the pre-filler area includes the
clock cells. Use the new routed timing and
[gate export](../../wave-physical/gate/README.md) to check period choices.
Run the [input checker](../../wave-physical/gate/launch.py) at each chosen
period. For example, [the smaller plan](../../wave-lab/reports/calibration/tile_cskew2/launch.json)
misses input hold at the center of each register-to-register timing window.
