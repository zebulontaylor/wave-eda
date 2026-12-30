# Replay a 40-bit tile at different wave depths

Run the routed SKY130 timing model on two continuous bursts of 10,000
64-bit words. The first reproduces the gate bench. The second uses a separate
seed, excludes every bench word, and mixes random pairs, bitwise complements
and transitions between low and high operand nibbles. Each of the 40 receiver
bits is checked against the dot-product reference at its own rising clock.
`K` is the difference between the launch and capture clock indices. A positive
phase delays capture relative to launch.

## What passed

Across 24 full CAE runs and five fatal prefixes, the replay matched 7,103,663
receiver D changes and 9,934,080 pin captures, including their timestamps.
Each CPU and GPU run checked the full burst. No queue overflowed.

The fastest **routed TT point verified in CAE** in this set was
[K3phase at 1345 ps](results/tile_k3phase_tt.json), or 743.5 million
launches per second. All 64 launch flops had changed three times before the first
capture. CPU, CUDA and CAE agreed on all 294,387 D changes and 400,000 pin
captures. Sampling one word early or late mismatched 9,921 of 9,999 overlapping
words. The minimum receiver setup and hold margins on the bench stream were
1.035 and 23.959 ps. At 1350 ps they were 16.035 and 13.959 ps.
Both points passed the [8,324 directed pairs](../adversarial/phase.json).

**These are finite-stream results.** K3phase has a routed capture-clock delay
and uses the first launch leaf to time the operand drives. Its static setup
floor exceeds its hold ceiling. K3d at 1591–1593 ps is a separate
[unshifted CAE control](results/tile_k3d_tt.json) inside the static data
window and above the directional floor. It passed the
[same directed challenge](../adversarial/neighbors.json).

The same two layouts also ran at K = 2 across TT, FF and SS. All
2,400,000 pin captures matched CAE with zero receiver aperture errors.
The layout's original K remains in the top-level metadata. Each case's
`expected_latency` gives the actual receiver index.

| Rerun | TT | FF | SS |
|---|---:|---:|---:|
| K3phase | [2100 ps](results/tile_k3phase_at2_tt.json) | [1300 ps](results/tile_k3phase_at2_ff.json) | [8800 ps](results/tile_k3phase_at2_ss.json) |
| K3d | [2500 ps](results/tile_k3d_at2_tt.json) | [1600 ps](results/tile_k3d_at2_ff.json) | [10400 ps](results/tile_k3d_at2_ss.json) |

### TT periods in ps

The static columns show the calculated data floor and ceiling and the minimum
period from the directional pulse screen. A floor above the ceiling leaves
no static data window. The two replay columns give the lowest and highest
passing samples with the routed clocks on **both** streams. Each listed edge
is bracketed by a failed sample 1 ps away. The search bisects status changes
and can miss intervening holes or isolated passing periods. A dash means
none of the tested periods passed. The final column permits an extra ideal
clock offset, with no physical delay or clock-pulse feasibility implied.

| Layout | K | Static floor / ceiling | Directional floor | Right bits | Right bits and setup/hold | Fastest with ideal offset |
|---|---:|---:|---:|---:|---:|---:|
| [K3phase](results/tile_k3phase_phase.json) | 3 | 1345 / 1278 | 1536 | 1327–1360 | 1345–1356 | 1321 |
| [K3h](results/tile_k3h_phase.json) | 3 | 1458 / 1457 | 1502 | 1418–1507 | 1433–1497 | 1305 |
| [K3f](results/tile_k3f_phase.json) | 3 | 1483 / 1458 | 1537 | 1465–1501 | 1483–1496 | 1457 |
| [K3e](results/tile_k3e_phase.json) | 3 | 1496 / 1469 | 1646 | 1469–1536 | 1486–1526 | 1403 |
| [K3d](results/tile_k3d_phase.json) | 3 | 1564 / 1600 | 1584 | 1546–1680 | 1564–1677 | 1336 |
| [K4](results/tile_k4_sweep.json) | 4 | 1693 / 1686 | 1684 | 1675–1749 | 1689–1744 | [1520](results/tile_k4_phase.json) |
| [K3b](results/tile_k3b_sweep.json) | 3 | 1812 / 1917 | 1713 | 1766–1974 | 1785–1967 | [1478](results/tile_k3b_phase.json) |
| [K3](results/tile_k3_sweep.json) | 3 | 2028 / 2027 | 2230 | 2030–2068 | 2030–2062 | untested |
| [K4b](results/tile_k4b_phase.json) | 4 | 1460 / 1397 | 1659 | 1449–1451 | — | 1503 |
| [K3c](results/tile_k3c_phase.json) | 3 | 1682 / 1482 | 1895 | — | — | — |
| [K3g](results/tile_k3g_phase.json) | 3 | 1473 / 1380 | 1633 | — | — | — |

The second burst matters. On K3e the bench alone passed receiver setup at
1475 ps. The held-out burst needed 1486 ps. On K4b at 1450 ps all bits
matched but 178 transitions violated a receiver aperture.
The [K3phase edge checks](results/tile_k3phase_sweep.json) identify different
limits on each side of the empirical window. At 1344 ps, all bits were correct
but `d10_184_/D` missed setup by 1,965 fs. At 1357 ps, `d11_188_/D` missed
hold by 41 fs at launch 9730. At 1361 ps that bit was already wrong.

### Why individual points fail

* On [K3 at 2028 ps](results/tile_k3.json), the high pulse on
  `wp_delay_99_0/A` lasted 604,353 fs. The 605,896 fs inertial rise was
  canceled 1,543 fs before it was due. Bit 5 at launch 1931 read zero
  instead of one. At 2030 ps the pulse lasted 606,353 fs and passed by
  457 fs. The separate K = 2 control missed every bit of the first capture.
* On [K3b with a 530 ps synthetic launch delay](results/tile_k3b_synthetic_tt.json),
  K = 4, `wp_delay_150_0/A` was high for 556,840 fs at 1477 ps. It missed
  the 557,202 fs delay by 362 fs. Launch 6217 lost bit 3. At 1478 ps the
  pulse passed by 638 fs. CPU and CUDA matched the internal A and X logs
  in all four CAE runs. Both losses reproduce in
  [five-word bursts](results/triggers.json) with the same pulse widths.
* The [1336 ps synthetic K3d control](results/tile_k3d_clock1336.json) passed
  on both bursts at a relative capture time of 4691 ps. An added 653 ps
  launch delay and K = 4 produce that relative time. The CAE clock needed
  742 ps high and 594 ps low to propagate through the shifted clock path.
  [Two words](../adversarial/README.md) break the result. Bit 35 falls
  3,236 fs before the intended capture, taking the next word's value.
  The receiver setup margin is −85,764 fs.

### How the search works

[The phase scan](phase.cpp) converts each D transition into intervals of
integer-ps capture times that would sample the wrong value or violate its
directional setup or hold requirement. It includes the 20 ps timing
uncertainty and counts an exact clock collision as an error. The scan uses
the absolute event queues from the [continuous CUDA engine](../README.md).
The engine retains pending events across launches. A queue overflow aborts the search.
Each result records the input hashes, route hashes, capacity and tested
periods. In a phase file `sample_ps` and `aperture_ps` are inclusive ranges
of **K × period + extra phase**, before adding the routed receiver insertion.
`aperture_ps` requires both correct samples and receiver timing. The search
checks every integer ps between the recorded latency limits at each tested
period. A single common offset must work on both bursts and all 40 pins.

The data model assumes rising clocks reach the registers. Ideal offsets do
not check launch setup, minimum clock pulse widths or whether a buffer chain
can realize the shift. [CAE comparisons](compare.py) check the monitored
launch and capture times and all available receiver events. On a fatal exit,
only the prefix through the stop time is compared with CAE. The separate
`full_replay` runs the remaining words on CPU and CUDA. The archived log
hashes can be checked against the [gate records](../../../wave-physical/pareto/gate/results).

## Reproduce the checks

From `wave-eda`, use the [replay prerequisites](../README.md). The offline
tests use the saved evidence without a GPU or live gate builds. Building
`phase.so` also enables a point-by-point cross-check against the Python sampler.

```sh
make -C replay/pareto
python3 -B -m unittest discover -s replay/pareto
python3 -B -m unittest discover -s replay/adversarial
```

For fresh CUDA searches use the unmodified gate exports. For a CAE comparison,
give the exact staged trial and its retrieved run directory. The examples use
the archived run names. Replace them when using a fresh CAE run.

```sh
make -C replay cuda
b=../wave-physical/build
python3 -B -m replay.pareto.compare \
  --trial "$b/gate/pareto_k3phase" "$b/vcs/run.3bJUMIQA" \
  --output build/pareto/tile_k3phase_tt.json
python3 -B -m replay.pareto.phase "$b/gate/tile_k3phase" \
  --periods 1450 1425 1400 1375 1350 1336 1300 1250 --drive-launch \
  --latency 3000 5400 --bracket-zero --output build/pareto/tile_k3phase_phase.json
python3 -B -m replay.pareto.sweep "$b/gate/tile_k3phase" 1350 --drive-launch \
  --include 1326 1327 1344 1345 1356 1357 1360 1361 \
  --output build/pareto/tile_k3phase_sweep.json
python3 -B -m replay.pareto.sweep "$b/gate/pareto_k3_near" 2028 \
  --output build/pareto/tile_k3_sweep.json
python3 -B -m replay.pareto.trigger "$b/gate" --output build/pareto/triggers.json
```

The trigger prints signed pulse margins of −1543, −543, +457, −362 and
+638 fs. The two positive rows pass. Use `--corner ff` with the phase or
sweep commands for the fast library. For example, K3b
[FF at 1146 and 1153 ps](results/tile_k3b_ff.json) matched CAE without
a phase shift. [FF at 1025 ps](results/tile_k3b_synthetic_ff.json) used
a synthetic +378 ps capture offset. Separate FF scans of
[K3phase](results/tile_k3phase_ff_phase.json) and
[K3h](results/tile_k3h_ff_phase.json) had no simultaneous unshifted
three-cycle receiver pass at the sampled periods. K3h at FF911 had a single passing ideal age of
2729 ps. The routed K = 3 age would be 2733 ps.
