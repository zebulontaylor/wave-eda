# Measure wave width on a routed block

Run `python3 -B -m width` from `wave-eda` to find the input transitions
that spread a wave across the receiver D pins. The simulator uses the
[continuous replay](../replay/README.md) SDF and Liberty readers and
the same C++ inertial delay rules. It builds `build/width/cpu.so` on first
use. Install Python 3.10+ and a C++17 compiler and set `GPURTL` and
`SKY130HD` as for [routed replay](../replay/README.md#compare-routed-signals-with-vcs).

Start with a [gate export](../../wave-physical/gate/README.md) and its
clock selection. For a Waveflow run, use the chosen layout's `gate`
directory and `selected/settings.json` under the same design.

```sh
block=../wave-lab/build/waveflow_screened/binary_dot
python3 -B -m width "$block/round1/gate" \
  --settings "$block/selected/settings.json" --output build/binary_width.json
```

The command checks the SDF hashes and the settled results against the
gate stimulus. With the 10,000-word input file, each corner measures
9,999 consecutive pairs and checks all 10,000 captures. Repeat `--corner`
to select a subset, use `--limit 256` for a short run and `--top 4` to
keep four distinct input pairs. The default report goes to stdout.

For a fixed clock, use the preflight SDF. For an integrated strobe, the
simulator follows the selected mux paths in the co-routed SDF to get
each flop's rising clock time. The clock phase is already part of those
times. A staged integrated run carries its code and period in
`manifest.json` and can run without `--settings`. A preflight alone
provides widths without a continuous capture check.

## Read the numbers

Each pair starts with the old word settled. The new word launches at
root time zero. All event times in the report are integer femtoseconds
from that edge, including local launch clock insertion, clock-to-Q,
cell delays and wires. A quiet pair has zero width and no edge times.
A single transition also has zero width and records its arrival.

| Field under `corners.<tag>` | Meaning |
| --- | --- |
| `observed_width_fs` | Largest last-minus-first D transition time within one launch, including glitches on unchanged bits |
| `pooled_width_fs` | Latest D transition minus earliest D transition across all tested launches, possibly from different pairs |
| `bound_width_fs` | Upper bound for an isolated launch under the SDF model |
| `witnesses` | Widest distinct input pairs, with the zero-based launch ID, packed hex words and first and last pins, times and values |
| `earliest`, `latest` | First pairs attaining the pooled extremes |
| `receivers`, `internal` | Per-pin widths at each receiver and the widest internal nodes and wire sinks |

The bound propagates the minimum and maximum delay for each input arc
through the graph. It includes both polarities and every condition. It
can include incompatible paths. A pending transition can be cancelled,
but each emitted event still follows a chain of selected arcs from a
launch. This gives `observed_width_fs <= pooled_width_fs <= bound_width_fs`
for every isolated test. The bound applies to the maximum-delay SDF
model, which uses one annotated value per polarity and condition.

With a clock setting, `isolated_gaps` compares each pin's extremes to
its own capture edges. `before_capture` measures time from the last D
transition to that wave's edge. `after_prior_capture` measures time
from the previous edge to the first D transition. A negative gap means
the transition crosses the edge. `internal_gap_fs` subtracts the largest
pooled span at any one internal node from the period. These gaps use
nominal clocks and exclude setup, hold, uncertainty and jitter.

`continuous` runs the original words at the selected period with pending
events carried across launches. Check `sample_errors` and
`first_sample_error` even when width fits inside the period. A wave
can arrive too early or too late for the chosen capture edge. A
transition at the exact capture time counts as an error. The command
returns the report even when a sample fails.

Use the [timing solver](../timing/README.md) for aperture checks and
the [gate bench](../../wave-physical/gate/README.md) for simulator
comparisons. The digital model cannot predict analog pulse shapes,
slew-dependent filtering or local variation.

## Search beyond the supplied stream

`--explore N` adds up to `N` batches of 4,096 ordered input pairs per
corner. Inspect `search` for the resulting peaks and witnesses. If the
budget covers all ordered pairs, the search enumerates them and sets
`exhaustive` to true. Otherwise it mutates the widest and earliest or
latest pairs with a fixed random seed. Only exhaustive enumeration
establishes the maximum over all settled input pairs in this model.
The continuous check still uses the original stimulus.

## Use a custom stream

`width.measure(circuit, ports, words)` accepts a [replay circuit](../replay/routed.py)
and integer words. List input ports from least to most significant bit.
The insertion order of `circuit.receivers` defines output bit order.
Use `expected` for the reference words and `period_fs`, `capture_cycles`
and `phase_fs` for a continuous check. Supply `previous` to measure
launch zero from a known settled input. The Python result includes
`launches` for per-pair analysis. Run the offline tests with
`python3 -B -m unittest discover -s width -t .`.
