# Launch late operands without an input relay chain

Run `surfing.defer` on a [lowered graph](../lower/) when some operands
can stay stable after the other operands launch. The pass finds private
input relays, groups transmitters by launch time and emits a plan, a
settled Boolean model and a pulse model. It leaves the input graph and
the receiver times unchanged.

## Try a dot product with a late residual

From `wave-eda`, use Python 3.10+, Yosys and the sibling checkouts.

```sh
python3 -B -m surfing.defer.example --out build/defer/dot_bias
python3 -B -m surfing.defer build/defer/dot_bias/graph.json \
  --out build/defer/example --period-ps 720 --width-ps 270 \
  --pitch-ps 112 --stable-ps 680 --guard-ps 20 --banks 3
python3 -B -m unittest surfing.defer.test_defer
../wave-lab/scripts/cae.sh wave-defer
```

The [kernel](dot_bias.sv) adds four unsigned 4-bit products to a 16-bit
residual. The result can reach 66,435. The arithmetic mapper packs the
48 launch bits as `{bias, b, a}`. The pass moves bits 39 through 47 to
tap 3 and removes 27 of 487 cells. These bits belong to the high part
of the residual. The low bits join the product tree earlier.

In the [CAE test](defer_tb.sv), the original graph sees all 48 bits
before time zero of each launch. The transformed graph sees unknown
values on the high nine residual bits until 296 ps. The original pulse
closes at 270 ps. The delayed pulse runs from 336 to 606 ps. Inputs
can change at 680 ps, leaving 74 ps after the last transmitter closes.
The first output opens at 2,016 ps, after the third word has launched.
The test checks one-hot pulses and spacers on every surviving pair and
compares the results of both graphs to integer arithmetic for 1,024
consecutive words. Expect `PASS defer_tb words=1024`.

## Check the source contract

All times are integer picoseconds relative to the original launch.
Pass `--stable-ps` for a common earliest overwrite or `--limits` for a JSON
array in logical `launch` order. Supply the earliest write to each source,
including RF updates before the next edge. A repeated write still counts.
The pass permits an input at tap `d` only when

```text
d * pitch_ps + width_ps + guard_ps <= min(stable_ps, period_ps)
```

The source must be valid by the chosen opening time and stay valid
until the pulse closes plus the guard. Check arrivals separately with
[replay](events.py) or the surrounding circuit. A feasible overwrite
bound alone cannot guarantee that data arrives on time. Both high and
low intervals must exceed the inertial stage delay. The pass adds no
input latches. A source that changes earlier needs an earlier tap or
independent storage.

For each physical input the [scheduler](__init__.py) stops before
arithmetic, an output or a fanout split. All copies of one logical
bit share a tap and obey the shortest prefix. Relay swaps become
transmitter polarity. The new transmitter drives the ID of the last
removed relay. Remaining edges still span one level, with at most two
loads each. A dynamic program chooses up to `--banks` extra taps from
the positive legal limits. For a selected set, each bit uses its latest
eligible tap. This restricts the search to contiguous groups of limits.
An empty set is legal and wins ties with more costly hardware.

`plan.json` binds the original graph digest, limits and chosen taps.
The original graph and plan together specify the transformed network.
Retained IDs can have gaps. The two generated files both define
`deferred`, so select one per build. `deferred.sv` maps `word` to
`one` and `zero` in launch and capture order. Yosys proves both rails
match the original graph and are complementary for every input.
`deferred_events.sv` adds a positive `fire` pulse. Each level applies
its assist and a symmetric inertial delay of one pitch. Comparisons
to registered RTL and cell proofs belong to the original mapper.

## Compare launch costs

The [site estimate](../lower/launch.py) charges nine sites per relay,
where one site is 0.46 × 5.44 µm. Each shifted group reserves one
separate chain per 32 transmitters, extending through the chosen tap.
The estimate includes the chain, pulse drivers and two load slots per
transmitter. It retains the full cost of the original timing network
even where loads disappear. Savings exclude routing, root distribution
changes and any added input storage. These are site estimates under
an ideal timing model. Physical skew, minimum pulse widths, cell
variation and actual write timing still need circuit checks.

| Cone | Interval (ps) | Cells before → after | Added driver sites | Net saved / original sites |
| --- | ---: | ---: | ---: | ---: |
| Four products | 720 | 257 → 257 | 0 | 0 / 4,532 |
| 2 × 2 tile | 720 | 1,028 → 1,028 | 0 | 0 / 18,128 |
| Products plus residual | 720 | 487 → 460 | 120 | 123 / 7,945 |
| Products plus residual | 1,400 | 487 → 424 | 217 | 350 / 7,945 |
| RV32 primary with full RF | 40,000 | 33,233 → 24,473 | 8,163 | 70,677 / 416,681 |

Run the [study](study.py) against [recorded results](results.json)
to check both settled rails and replay 256 words per arithmetic case.
Each retained pair must agree in pulse start, end and value for each
launch. The optional RV32 stress test replays 32 successive
`addi x1,x1,1` operations with the earliest RF update at 26,800 ps,
PC change at 35,000 ps and instruction change at 38,500 ps relative to
launch. An injected RF update at 1,550 ps must fail. The trial compares
the primary graph alone. Its shifted launch network is independent of
the CPU regressions.

```sh
python3 -B -m surfing.defer.study --check
python3 -B -m surfing.defer.study --check \
  --cpu ../wave-rv32/build/rv32_surf/state/primary.json
```

The optional command uses the [state-cut compiler](../../../wave-rv32/surfing/state_cut/README.md)
output. The dot and tile controls have no profitable private prefixes.
The residual results show how a longer input hold can trade launch
rate for fewer cells at the same output latency.
