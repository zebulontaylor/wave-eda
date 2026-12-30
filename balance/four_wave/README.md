# Two waves per section of a four-cycle tile

Run `python3 -B -m unittest balance.four_wave.test_archive` from `wave-eda`
with Python 3.10 or later. The test checks the three routed period windows
without a PDK or a second checkout.

The [2×2 tile](../../../wave-lab/reports/four_wave/README.md) launches 64 bits
at edge n, captures 84 intermediate bits at n + 2 and returns 40 bits at
n + 4. Both sections use the same period. Solve the combined graph with
two cycles per section. At zero shift the nominal interval is 1456–1550 ps
at TT and 910–919 ps at FF. At SS the 6531 ps minimum exceeds the 5522 ps
maximum.

`balance.four_wave.load("tt")` returns a [Graph](../graph.py), a mapping
from launch Q pins to clock insertion delays and the minimum full period
from clock pulse width. Use `"ff"` or `"ss"` for the other two corners.
All three use ps. The graph includes all 718 delay cells in
[mid21.json](mid21.json). The plan applies to the unpadded mapping.
Applying it directly to the archived graph would count the cells twice.

The archives use the [snapshot format](../pareto/snapshot.py) with extra
fields for corner, clock arrivals and source hashes. They use the
[arc extraction](../../../wave-lab/reports/dispersion/four_margins/extract.py)
on each corner's propagation SDF, internal arrivals, launch clocks and
endpoint paths. Summing the rounded arcs can differ from individual STA
arrivals by a few femtoseconds. Use the [guard sweep](../../../wave-lab/reports/dispersion/four_margins/README.md)
for the original TT limits. Changes to a graph estimate candidate timing.
A new route is needed to measure changes in load, wiring and clock insertion.
