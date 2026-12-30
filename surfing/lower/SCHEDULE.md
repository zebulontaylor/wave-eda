# Schedule two-load relay trees

Use `--scheduler relay` to assign each Boolean gate to a pulse level.
Each data edge spans one level, every driver feeds at most two pins,
and all receivers read the same level. The [scheduler](schedule.py)
minimizes depth for the given Boolean network, then searches for fewer
relays at that depth. The proof checks the settled rail values against
registered RTL. A physical implementation still needs timing checks.

From `wave-eda`, run

```sh
python3 -B -m surfing.lower frontend/dot4.json ../wave-array/rtl/dot4.sv --scheduler relay --optimize
python3 -B -m unittest surfing.lower.test_schedule
```

The first command writes the graph under `build/surf_lower/`. On the
four registered examples the [tests](test_schedule.py) compare against
the balanced scheduler with and without Boolean optimization. The tests
also check a small exhaustive oracle, a long control chain, a bank of
4,097 output loads and dense partial products.

## Find the minimum depth

Measure age backwards from the receivers at age zero. A consumer of age
`b` reserves `2**b` units of fanout capacity. A driver at age `a` has
`2**a` units. Count each pin separately, including repeated arguments
and repeated captures. Polarity swaps stay on the consumer pins so both
polarities can share a relay tree.

Let `W` be the sum of the sink weights. The minimum driver age is
`ceil(log2(W))`, with at least one level between driver and consumer.
The latter condition matters for single loads. The capacity condition
is sufficient because each level can pair its pending loads, rounding
odd counts up. It is necessary because one more level can at most double
the available leaves. Moving any sink earlier only increases its weight,
so assigning the minimum age in reverse topological order gives a lower
bound attained by the schedule. Launches all use the largest required
age, with at least one logic level before capture.

## Count and place relays

At each intervening age, two pending pins can share one relay. Pairing
as many as possible minimizes the number passed up to the next layer.
For `n` sinks the total is

```
relays = a + n - 2 - popcount(W - 1)
```

To see this, count the relays at age `k` as `ceil(W / 2**k)` minus
the contribution of direct users with age at least `k`. Summing the
direct contributions for `1 <= k < a` gives `W - n`. The rounded terms
sum to `a - 1 + (W - 1) - popcount(W - 1)` by summing the right shifts
of `W - 1`. The implementation removes a common power of two before
forming the weights to keep integers small on deep chains.

The solver enumerates feasible gate ages if the number of assignments
times the number of drivers and loads fits a 65,536-visit budget. For
larger searches it tries latest placement, earliest feasible placement
and a split tree that gives the shortest branches to critical users.
Each seed gets up to eight sweeps of single-gate and joint moves. A
move changes the cost only at the moved drivers and their inputs.
For slack above twelve levels, the search samples nearby levels,
endpoints and two-user breakpoints. These bounds keep runtime predictable
but leave the global relay optimum unproved on large networks.

The final pass builds a minimum-size tree for every chosen set of
levels. It pairs consumers with the same inputs first, which keeps a
compressor's sum and carry together when possible. It checks the
emitted relay count against the cost before packing dense IDs.
