# Find a wave region's clock period

Use [window.py](window.py) to find one period that works across all supplied timing
corners at a fixed capture edge and phase. The region launches one input **every
cycle**, even when the result takes multiple cycles. Run from the repository root
with Python 3 and its standard library.

```sh
python3 timing/window.py timing/examples/balanced.json --cycles 2 --phase-ps 0
python3 timing/window.py timing/examples/balanced.json --cycles 2 --period-ps 525
python3 timing/window.py timing/examples/collision.json --cycles 2 --phase-ps 0
```

Both examples use synthetic delays. In [balanced.json](examples/balanced.json),
slow-corner setup requires at least 500 ps and fast-corner hold allows at most
550 ps. At 525 ps, setup has 50 ps of slack, hold has 25 ps and the listed
internal node has 65 ps. [collision.json](examples/collision.json) changes just
the earliest arrival at `slow/merge/Y`. That node now needs 560 ps between
launches. The last command exits 1 because no period meets both bounds.

## Prepare the timing input

Use the [example file](examples/balanced.json) as the schema. All times are
integer picoseconds. For conservative conversion, round early arrivals down
and late arrivals, requirements and uncertainty up, including signed values.

| Field | Meaning |
| --- | --- |
| `corners` | Nonempty list of named timing scenarios for the same region. Supply the same set of endpoint names and the same set of internal names in each. |
| `endpoints` | Nonempty list of capture D pins per corner. Each needs a unique `name`, both arrivals and signed `setup_ps` and `hold_ps` requirements. |
| `internal` | Optional list of named internal nodes per corner. Each needs both arrivals and a nonnegative `guard_ps` for the required stable interval. |
| `early_ps`, `late_ps` | Earliest and latest data arrivals relative to the launch clock edge. Include clock-to-Q and all data path delays to this pin. Use nonnegative bounds over all relevant paths and transitions. |
| `uncertainty_ps` | Nonnegative common margin for residual timing uncertainty. The solver charges it once per check. Choose a bound that covers both launch-to-capture variation and variation between consecutive launches. |

Keep the intentional capture offset out of the arrivals. For propagated clocks,
include launch insertion delay and subtract the corresponding capture insertion
delay at endpoints. Internal separation uses launch timing alone. Account for
residual skew and jitter only once.

For SKY130, use one mapped netlist across corners, match each pin against the
expected pin inventory, and use the library checks for that corner. A missing
path in every corner escapes the name comparison.

## Timing model

Let `T` be the period, `k` the positive integer `--cycles`, and `φ` the signed
`--phase-ps` (default 0). A wave launched at 0 is captured at `C = kT + φ`.
Positive phase delays capture. The same offset applies in every corner and
doesn't wrap modulo the period. Both `C` and `T` must be positive.

The [edge-triggered timing derivation by Wong et al., Appendix I, equations 2–3](https://si2.epfl.ch/demichel/publications/archive/1993/CADICSvol12iss1Jan93pg25.pdf#page=17)
compares capture against the current wave's latest arrival and the **next**
wave's earliest arrival. With `U = uncertainty_ps`, each endpoint must satisfy

```text
late + setup + U  <=  kT + φ             (setup)
kT + φ + hold + U <=  T + early          (hold)
```

Setup gives a lower bound on `T`. For `k > 1`, hold also gives an upper bound
of `(early - hold - U - φ) / (k - 1)`. Slowing the clock past that bound lets
the next wave arrive too soon for this capture edge. For `k = 1`, the period
cancels out of hold, so changing it cannot fix a hold failure.

Each listed internal node must also satisfy the [separation condition in
Burleson et al., equation 5](https://www.cs.princeton.edu/courses/archive/fall01/cs597a/wave.pdf#page=4).

```text
late + guard + U <= T + early
```

The solver rounds lower bounds up and upper bounds down, then intersects them
across pins and corners. Equality passes with zero slack. Budget any required
positive margin in the inputs.

## Read the JSON result

- `window_feasible` indicates whether the bounds admit any integer period.
  `min_period_ps` and `max_period_ps` show the bounds even when they conflict.
  A null maximum means `k = 1`. The solver still checks hold.
- `feasible` applies to `evaluated_period_ps`, which defaults to the lower
  bound. Pass `--period-ps` to test an actual clock setting. `checks` gives
  the limiting corner, node and slack for each timing check. `worst_check`
  identifies the smallest slack at that setting.
- `phase_window` holds the period fixed instead. Its bounds give the common
  endpoint phase range. Its `feasible` flag also requires internal separation.
  For example, at 490 ps the balanced case needs an offset of 20–60 ps.
  Changing phase cannot repair the collision at that period. Check whether
  the clock network can actually deliver a proposed offset.
- `min_period_any_phase_ps` is an optimistic lower bound when the common
  phase can vary without limit. Subtract the smallest `early - hold - U`
  from the largest required capture time `max(1, late + setup + U)`, then
  enforce the internal and positive-period bounds. If that already exceeds
  your baseline period, phase adjustment alone cannot beat it.
- `evidence` distinguishes `endpoints_only` from
  `endpoints_and_listed_internal_nodes`. A pass covers only the supplied
  bounds. Check internal coverage, characterize guards and repeat with
  extracted delays and actual clock offsets before relying on the window.
  The solver doesn't model pulse filtering or verify functional behavior.

Exit codes are 0 for a passing setting, 1 for a failed setting and 2 for
invalid arguments or input. Errors go to standard error. Run the solver tests
with `python3 -m unittest discover -s timing`.
