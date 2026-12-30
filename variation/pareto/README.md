# How many waves can the same routed tile carry?

Each launch starts four unsigned 4-term dot products on 4-bit operands.
The tile returns four 10-bit results. Throughput is one tile per period
once the pipeline fills. A larger capture index K improves throughput
only when the circuit can accept a shorter period.

## Compare the same hardware across corners

These [static settings](results.json) use the 100 ps grid, zero added
phase and one physical layout and capture index for TT, FF and SS.
Each corner can select its own period. Cell area includes the inserted
delays, flops and clock buffers. It excludes a sensor, controller and
clock generator. A dash means at least one of the three corners lacks
a legal code for that layout and K.

Across 36 wave layouts, **only `tile_k4` accepts K = 3 at all three
corners on this grid**. Its periods are longer than those for K = 2
on `tile_k3phase`. Under the ±5% stress no fixed-phase K = 3 layout
passes all three corners. The fastest common K = 2 setting on
`tile_k3d` improves TT throughput by 4% over the two-stage `pipe2d`
while using 68% more cell area. The three-stage `pipe3` is both faster
and smaller than this wave layout.

| Layout | Capture | Cell area (µm²) | Nominal TT / FF / SS (ps) | ±5% TT / FF / SS (ps) |
| --- | --- | ---: | ---: | ---: |
| Unpadded `tile_compact` | 1 | 9,082 | 4200 / 2600 / 17700 | 4400 / 2700 / 18600 |
| `tile_cm2700` | 2 | 12,271 | 2700 / 1700 / 10500 | — |
| `tile_r3` | 2 | 11,184 | 2900 / 1800 / 11800 | 3000 / 2000 / 12500 |
| `tile_k3b` | 2 | 16,686 | 2800 / 1800 / 11200 | 2900 / 1900 / 11800 |
| `tile_k3d` | 2 | 18,435 | 2400 / 1600 / 10000 | 2500 / 1600 / 10400 |
| `tile_k3f` | 2 | 17,613 | 2300 / 1500 / 9300 | — |
| `tile_k3phase` with a delayed capture clock | 2 | 18,550 | 2100 / 1300 / 8800 | — |
| `tile_k4` | 3 | 18,859 | 2300 / 1500 / 9000 | — |
| Registered `pipe2d` | 2 stages | 10,981 | 2400 / 1600 / 10400 | 2600 / 1700 / 10900 |
| Registered `pipe3` | 3 stages | 14,783 | 2000 / 1300 / 8300 | 2100 / 1400 / 8700 |
| Registered `pipe6` | 6 stages | 23,234 | 1400 / 1100 / 6600 | 1400 / 1100 / 6600 |
| Registered `pipe8` | 8 stages | 26,019 | 1400 / 1000 / 6500 | 1400 / 1000 / 6500 |

At nominal TT the step from two waves on `tile_cm2700` to three on
`tile_k4` raises throughput 17.4% and area 53.7%. Two waves on
`tile_k3f` already match that three-wave TT rate, with 4.6 ns latency
instead of 6.9 ns. The `tile_k4` layout has 1,320 delay cells. It can capture
after three periods at all three corners, even though its target of four
misses TT setup and hold. At ±5% even three periods miss TT by 3 ps.
For `tile_k3b` at three waves, nominal TT allows 1819–1910 ps and FF
allows 1153–1181 ps. Only TT has a 100 ps code, and SS fails even on the
1 ps grid.

The narrow TT peak on `tile_k3d` illustrates why the grid matters.
At K = 3 only 1591, 1592 and 1593 ps pass. The directional
`d10_197_/Y` to `d10_209_/B2` check has just 169 fs left at 1591 ps.
At 1593 ps the next wave exhausts hold. No 100 ps code survives.

The [Pareto comparison](../../../wave-lab/reports/pareto/) matches these
predictions to separate gate trials. This sweep makes no simulation
claim. In particular, a negative cell arc on `pipe5` prevents FF
propagation SDF replay. STA still supplies its signed path delays and
the raw SDF supplies its launch checks. The older `tile_skew1` wave
route has a connected −1.024 ps falling arc on `d00_476_` at FF. This
prevents a directional propagation screen, so that route is excluded.

## Reproduce the sweep

Run from `wave-eda` with Python 3.10 or newer. The offline checks use the
saved inputs, including the [14-point R3 data](../pvt/tile_r3.json).

```sh
python3 -B -m variation.pareto.sweep --check
python3 -B -m variation.pareto.diagnostics --check
python3 -B -m variation.pareto.duty
python3 -B -m variation.pareto.hybrid
python3 -B -m unittest variation.pareto.test_sweep
```

The first command verifies every feasible period range and the digest of
all 7,020 attempted settings on 36 wave and nine registered layouts.
The tests independently check the code grid and
both ends of the 1 ps ranges. The diagnostic checks also reproduce the
R3 two-wave grid at each in-range PVT point. R3 fails K ≥ 3 at all 14
points even with free phase at nominal delays.

To rebuild from the existing routed trials and gate preflights, use the
[variation extraction environment](../README.md) with OpenSTA and the
frozen SKY130 libraries. The extractor reads the trial directories in
[inputs.json](inputs.json). It writes a separate copy under `build/`.

```sh
nice -n 8 python3 -B -m variation.pareto.extract
cmp variation/pareto/{build/,}inputs.json
```

`--reuse` accepts saved wave envelopes with matching input hashes. Each
check has one period and phase coefficient across all its pins. The
archive therefore needs only the pin rows that minimize slack at 0 or
50,000 ppm. A different stress requires re-extraction. The counts cover
both transitions for the 40 outputs, all registered midpoint checks,
all internal pins, directional pulse checks, every flop clock width,
and both D transitions at all 64 launch flops.

## Timing model

Use `results.json.common` for fixed-K, all-corner comparisons and
`results.json.rows` for individual corners. `variation.pareto.sweep.check()`
also returns infeasible rows and the conflicting checks. K counts source
periods before capture. Registered paths always get one period per
stage. Their latency is the number of stages times T. Wave latency is
`K*T + φ`. Both are capture times before capture clock-to-Q.
The [physical path records](../../../wave-physical/pareto/route/)
break down the clock-to-Q, logic, wire, capture skew and setup terms
for individual timing paths.

The [extracted bounds](../README.md) include propagated clock skew,
launch clock-to-Q, route and cell delay, signed receiver checks and
20 ps of uncertainty. The internal screen includes its own quiet
guard. Nominal runs retain jitter and drift. The stress applies ±5%
early and late path variation, 20 ps extra differential skew, and the
[additional launch-bank shift](../pvt/README.md) of 5% of the largest
launch offset from capture bit zero. Moving that bank affects input
timing and paths it launches. Between two successive launches the same
shift cancels. The clock-width checks retain measured distortion and
uncertainty. These bounds do not model a yield distribution.

After applying the row costs let S be the required setup time, H the
permitted next-wave time and `d(x) = 5 + ceil(x / 1000)`, all in ps.
Then

```text
K (T − d(T)) + φ ≥ S
(K − 1) (T + d(T)) + φ ≤ H
T ≥ S − H + (2K − 1) d(T)
```

Every internal pin and directional branch must independently fit one
short cycle. The directional inequality is strict, so a pending output
must survive the next opposing input. The clock test shortens each
half-period by `d(T/2)`. The bench drives inputs half a period after
capture bit zero. A positive φ reduces their setup by φ and adds φ to
their hold. Input setup also pays for a short full cycle. Both launch
margins must be strictly positive after rounding down to fs.

Two layouts shift the capture clock through an extra buffer and use
launch bit zero plus T/2 as the input trigger. This keeps the drive
independent of φ and leaves only launch-to-launch offset in its input
shift budget. At TT on `tile_k3c` the input setup floor is 265 ps using
this drive or 2069 ps using capture bit zero. The three-wave directional
floor of 1902 ps still exceeds the 1475 ps hold ceiling.

In `leaf_offsets_fs`, `launch0` and `capture0` are absolute clock
insertions. The signed extrema span all capture minus launch leaf pairs,
irrespective of data connectivity. These offsets are already included in
the routed timing. Add them only when translating source latency to
nominal leaf-to-leaf residence. At TT the range on `tile_k3phase` is
source latency plus 591.931–659.020 ps. Its 2100 ps code with K = 2
therefore overlaps a third word. Even K = 1 on that layout has overlap,
so use the unpadded control when assessing a single-wave design.

The 1 ps grid permits half-ps half-periods. The actual 100 ps codes span
100 to 25600 ps. The optional free phase uses the midpoint of the
feasible interval on a 1 fs grid, with `−T/2 ≤ φ < T/2`. This convention
prevents counting the same edge again at `K + 1, φ − T`. The
`waves` field counts occupied launch slots as `ceil((K*T + φ)/T)`.
A positive φ can therefore add a briefly overlapping word. The phase
shifter and its distribution are unimplemented. Treat these points as
an optimistic static bound.

Within each 1000 ps range both drift ceilings are constant. The solver
intersects linear inequalities there and joins adjacent solutions.
`reason` names the active period floor. `limiter`, `node` and
`slack_fs` identify the smallest remaining reserve at the selected
period, including strict rounding. A null upper bound allows arbitrarily
slow operation. With free phase, hold still requires
`(K − 1.5) T ≤ H`. The maximum of the endpoint spread S − H,
internal spread, directional and clock-width floors bounds T from below
even before jitter. Together they bound K. The solver always tries at
least K = 1 through 8.

## Where throughput stops improving

[diagnostics.json](diagnostics.json) gives each zero-phase setup floor
and hold ceiling, then the independent internal, pulse and input floors.
The `fixed` and `free` arrays report pairs of minimum period in ps and K
as successive checks are added, reselecting K at each step. For R3 at
nominal TT, endpoint-only free phase admits 1902 ps at K = 3. The
internal spread leaves that unchanged. Directional pulse survival
raises it to 2223 ps. Clock width adds nothing here, but input timing
raises it to 2249 ps and changes the optimum to K = 2. Zero phase then
requires 2811 ps. With stress the corresponding free endpoints, full
free-phase and fixed-phase floors are 2510, 2669 and 2989 ps.

[duty.json](duty.json) separates high and low source-width requirements
for the deeper registered controls and two K = 2 wave layouts. Each
comes from the worst reported pin of that polarity at 10 ns reference period, with 20 ps
uncertainty plus jitter and drift on that width. An alternate source
could assign independent 50 ps ticks to each polarity while preserving
the 100 ps period grid. This assumes unchanged edge distortion, rising
edge timing, and a drive at T/2 independent of duty. Under stress that
would reduce `pipe6` from 1400 / 1100 / 6600 to 1400 / 900 / 6200 ps
and `pipe8` from 1400 / 1000 / 6500 to 1400 / 900 / 5600 ps. Neither
`tile_r3` nor `tile_k3d` gains. This is a clock-source sensitivity only. The default sweep
keeps 50% duty. Rebuild with `python3 -B -m variation.pareto.duty --measure`
when the routed pulse reports are available.

## Check different capture times within one word

[hybrid.json](hybrid.json) handles the mixed-age tiles separately. For
each of the four dot products, bit 0 first reaches a flop after one
period, bits 1–4 after two periods and bits 5–9 after three. Each result
reaches the final bank at three periods. The importer verifies 24 direct Q-to-D alignment links,
checks each as a one-cycle path and removes only these links from the
combinational pulse screen. That screen includes every input of every
combinational cell between 64 launches and 40 first receivers. The
legal period set is the intersection of all three first-capture
windows, alignment, launch, internal and clock checks.

On `hybrid3b` the TT window before jitter is 1688–1693 ps. The guarded
two-period group needs at least 1695 ps and the three-period group allows
at most 1686 ps. The directional floor is 1676 ps with jitter. No one
period works for the whole word. To rebuild from the
[mixed timing exports](../../balance/hybrid/), run the following after
the three gate preflights are present.

```sh
python3 -B -m variation.pareto.hybrid --measure hybrid3 hybrid3b hybrid3c
```
