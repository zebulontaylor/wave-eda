# Align mixed capture ages in the 2×2 compact tile

This experiment keeps the upper five bits of each 10-bit sum on three-cycle
wave paths. Shorter paths capture earlier and shift through real flip-flops.
All four sums must represent launch `n` at edge `n+3` for every new input
word. The selected ages and clock phase stay fixed across corners.

| Sum bits in each dot | First capture | Alignment links | Bits across the tile |
| --- | --- | ---: | ---: |
| 0 | n+1, ordinary single cycle | 2 | 4 |
| 1–4 | n+2 | 1 | 16 |
| 5–9 | n+3 | 0 | 20 |

The tile has 64 launch, 4 first-stage, 20 second-stage and 40 final flops.
The 24 extra `dfxtp_1` flops cost 480.4608 µm². Each layout's reported
cell area includes all 128 flops, data delays, clock buffers and routing
repairs before filler insertion. It excludes a clock generator and controller.

## Timing result

The [alignment records](alignment.json) give these per-corner integer
period bounds in ps. Each pair is the lower and upper limit after setup,
hold, clock pulse widths, internal separation, 20 ps uncertainty and 20 ps
internal guard. A lower limit above the upper limit means no period works.
Directional pulse checks and clock errors are separate.

| Trial | Cell area (µm²) | Delay cells | TT | FF | SS |
| --- | ---: | ---: | ---: | ---: | ---: |
| `hybrid3` | 15,708 | 944 | 1687–1647 | 1049–1005 | 8285–5928 |
| `hybrid3b` | 15,833 | 1,047 | 1688–1693 | 1060–1051 | 8385–6016 |
| `hybrid3c` | 15,850 | 1,050 | 1786–1708 | 1126–1045 | 7759–6183 |

Only `hybrid3b` has a fixed-period TT window. The
[TT gate simulation](../../../wave-physical/pareto/gate/results/pareto_hybrid3b.json)
passed all 10,000 words at 1690 ps, including both alignment banks.
That gives 591.7 million tiles per second at 5.07 ns latency under a fixed
clock. The two-cycle setup margin is 5 ps, three-cycle hold margin is 7 ps
and minimum directional pulse margin is 21.755 ps.

Including 5 ps jitter and 1000 ppm drift makes
the two-cycle lower limit 1695 ps and the three-cycle upper limit 1686 ps.
The [independent timing sweep](../../variation/pareto/hybrid.json) rejects
all three layouts even with a 1 ps step. None qualifies for a calibrated
three-corner throughput comparison. Compare the
[uniform-age and registered results](../../variation/pareto/README.md)
under the same clock assumptions.

## How to reproduce the checks

Run from `wave-eda`. The offline replay uses the [original K4 plan](../pareto/plans/tile_k4.json),
the saved TT arrival estimates and the independent timing records.

```sh
python3 -B -m unittest balance.hybrid.test_hybrid
python3 -B -m balance.hybrid.archive
python3 -B -m variation.pareto.hybrid
```

To rebuild, configure the [physical tools](../../../wave-physical/route/README.md)
and use the existing `tile_compact` mapping, routed `tile_k4` and its
[gate export](../../../wave-physical/pareto/gate/preflight.py).
Use a new trial name for each layout. These commands build the second design.
Omit `--refine` for the first or replace it with `--widen-hold` for the third.

```sh
name=hybrid_example
python3 -B -m balance.hybrid.route "$name" --prepare --refine
python3 -B -m balance.hybrid.route "$name"
python3 -B -m balance.hybrid.measure "$name"
python3 -B ../wave-physical/pareto/gate/preflight.py "$name"
python3 -B -m variation.pareto.hybrid --measure "$name"
```

Preparation strips only private capture padding from the seed. For each
pin, the planner traces the delay chain to its last retained output.
It estimates setup, hold and pending pulse margins for candidate chains
at 1680 ps using the propagated TT clock and rise/fall arrivals. The saved
`tt.rows` values are early rise, early fall, late rise, late fall,
rise/fall hold and rise/fall setup in ps, in output bit order.

The first refinement replaces long stages on the upper outputs after
a 166.121 ps directional pulse shortfall at 1680 ps. It also lengthens
bits 1–3 of each sum. The final variant adds one small buffer each at
outputs 26, 27 and 37. After placement and routing, the three-cycle hold
limit improves by 15 ps, but the two-cycle setup bound at `m2_9/D`
increases by 98 ps.

The Yosys miter compares the mapped logic against the arithmetic RTL with
each bit's extra shift registers. With zero gate delay, the upper bits
arrive earlier than the lower ones. This proof covers logic and register
order only. The routed equivalence check compares the same register
boundaries after physical edits. `measure.py` traces each first capture
to primary launch flops, verifies each alignment wire and checks every
edge on all 64 receiving D pins. It applies the listed age only to first
captures. Every subsequent link needs a separate one-cycle check.
For age K, setup has K periods and hold has K−1 periods before the next
launch can overwrite the capture.

Read the mixed results in
`../wave-physical/build/trials/$name/route/tiledcompact_pipe/hybrid/windows.json`.
The surrounding `trial.json` treats every path as single-cycle and cannot
establish mixed timing. The last command adds the directional, input and
clock-error checks to the timing sweep. To refresh the saved alignment
record after rebuilding all three named layouts and their sweeps, run
`python3 -B -m balance.hybrid.archive --capture`.
