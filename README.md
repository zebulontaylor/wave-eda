# Wave timing tools

Use [Waveflow](../wave-lab/reports/waveflow/README.md) to run the RTL
checker, incremental balancer, physical clock search and gate checks together.

Find where a newer launch can overtake an older one, propose delays for the
short branches and replay the routed circuit with overlapping inputs.
The [lab guide](../wave-lab/README.md) connects the tools to the SKY130
arithmetic experiments.

| Tool | Input | Result |
| --- | --- | --- |
| [Region checker](frontend/README.md) | SystemVerilog or Yosys JSON and a port manifest | Registered boundaries and the launch bits reaching each capture pin |
| [Period and phase solver](timing/README.md) | Endpoint and internal delays in ps | Setup, next-wave hold and internal separation at each corner |
| [Automatic path balancing](balance/README.md) | Mapped connectivity, extracted timing and target periods | Delay chains assigned to individual load pins |
| [Clock selection](calibration/README.md) | Timing windows, pulse limits and clock settings | Fixed and per-corner periods or a preset table indexed by sensor taps |
| [Variation bounds](variation/README.md) | Routed delays, skew, jitter and drift allowances | Tolerance to opposing changes in early and late arrivals |
| [Wave width](width/README.md) | Routed SDF and input words | Single-launch and pooled widths, path bounds and input pairs for transistor simulation |
| [Continuous replay](replay/README.md) | Propagation SDF, stimulus and optional VCS logs | CPU and CUDA pin transitions and launch-index checks in fs |
| [Pulse timing](surfing/README.md) | Arithmetic graph, input words and cell delays | Pulse arrival times and the launch sampled at each receiver |
| [Compiled graph screen](surfing/transfer/compiled/README.md) | Lowered circuit and test vectors | Candidate read times for connected SPICE tests |

## Check a region

Run from `wave-eda` with Python 3.10+, Make, Yosys and the sibling checkouts.
Use `make check` for the tool tests and `make regions` for the RTL examples.
After [mapping the controls](../wave-physical/README.md), run
`make mapped-regions` to write the pin maps to `build/frontend/`.

Start from two modules that share the arithmetic. The baseline registers a
midpoint and the candidate omits it. List the clock and external data ports
in a manifest such as [dot4.json](frontend/dot4.json). Keep validity, tags
and flow control outside the timed logic. The candidate captures after one
cycle in zero-delay RTL. Test the intended physical latency with delays
and a fresh launch on every clock.

Try these two synthetic timing inputs. At 525 ps both pass the endpoint
checks. The second exits 1 because the internal node `slow/merge/Y` needs
560 ps between launches.

```sh
python3 timing/window.py timing/examples/balanced.json --cycles 2 --period-ps 525
python3 timing/window.py timing/examples/collision.json --cycles 2 --period-ps 525
```

## Balance the carry-save dot product

Start from the unmodified `dot4csa_wave` route in the
[arithmetic trials](../wave-lab/reports/arithmetic/README.md#replay-and-regenerate).
Set `SKY130HD` as for routing and install NumPy and SciPy 1.9+ for
`scipy.optimize.milp`. To target 3000 ps at TT with 110 ps extra planning
margin, let the [balancer](balance/README.md) edit loads up to six gate
levels back from the capture pins.

```sh
out=$(mktemp -d)
python3 -B -m balance --build ../wave-physical/build/trials/csa1 \
  --top dot4csa_wave --tt 3000 --slack 110 --depth 6 \
  --out "$out/plan.json" > "$out/estimate.json"
```

The estimate uses OpenSTA arcs and modeled delay stages. Recheck every
corner in a [new physical trial](../wave-physical/route/README.md#run-an-isolated-comparison) with
`--plan "$out/plan.json"`. Changes in loading or wire length can move the
limiting path.

Compare the [saved repair](../wave-lab/reports/arithmetic/csa2.json)
with the [retimed baseline](../wave-lab/reports/arithmetic/cut.json) using
`make -C ../wave-lab arithmetic`. For `csa2` at TT, 3000 ps falls inside the
two-cycle range. The baseline period of 3444 ps exceeds its upper bound
and misses hold by 299 ps. A slower clock can let the next launch arrive
before capture. Use the [lab demo](../wave-lab/README.md#rebuild-the-arithmetic-experiment)
with `--regenerate` to automate planning, routing and timed simulation.

## Choose the tile clock

The [compact tile plan](balance/README.md#check-a-mixed-plan-on-the-compact-dot-product-and-tile)
repeats the dot product repair four times and increases the drive strength
of the shared launch flops. The [preset generator](calibration/autotune.py)
checks the routed tile at each cell corner for data timing, clock pulse widths
and [pulse cancellation risk](../wave-physical/gate/inertial/README.md)
on a discrete period grid with jitter and drift allowances. It associates
each passing period choice with a reading from the [delay sensor](../wave-physical/sensor/README.md).
The [controller](../wave-array/calibration/README.md) then requests a
preset from the external clock source at runtime.

Local variation can shorten a hold path or lengthen a setup path without
changing the sensor reading. Use [`--ocv-ppm 50000`](calibration/README.md#reserve-margin-for-on-chip-variation)
to choose the shortest passing periods under ±5% data delay variation.
The [variation tests](../wave-lab/reports/variation/README.md) compare
these settings with the default presets. The
[spatial study](variation/SPATIAL.md) uses placement to vary nearby cells
together while holding wire delays fixed. Its synthetic samples test
clock choices under those assumptions. They cannot estimate silicon yield.
Use [event replay](replay/VARIATION.md) to see which launch reaches a
receiver after a local delay change.

## Replay across clock edges

With a C++17 compiler, run the delayed-event, pulse and overflow fixtures.
To compare the same queues on a CUDA GPU, build `make -C replay cuda` with
`nvcc` and add `--cuda` to the Python command.

```sh
make -C replay cpu
python3 -B replay/continuous.py
```

For routed waves, use the [replay guide](replay/README.md) to import the
gate export and compare receiver transitions with VCS. The event queues
preserve pending changes and inertial cancellation across clock edges.
Use static timing and the [gate pin checks](../wave-physical/gate/README.md)
to assess setup and hold. To measure replay speed, the
[benchmark](replay/README.md#measure-replay-throughput) compares identical inputs and checks the
receiver queues. Its end-to-end times include packing, transfers and
unpacking. It reports circuit setup and stimulus generation separately.

The separate `make replay GPURTL=/path/to/GPURTL` test runs GPURTL's existing
CPU and CUDA binaries on `tiny`. It compares aggregate switching traces,
checks eight CPU captures and detects a pulse near the sample in a quantized
waveform. Those binaries discard events beyond a cycle. Keep this test for
single-cycle diagnostics. Outputs go to `build/replay/`.
