# Two words that break a faster receiver setting

Replay [these two 64-bit operand words](k3d.hex) through the same routed tile as
the [10,000-word control](../pareto/results/tile_k3d_clock1336.json). The
four products of 4-bit operands in output lane 3 sum to 124 and then 204.
Output bit 35 should read one for the first word. The next word clears it too
early. The failing K3d experiment uses TT, a 1336 ps period, K = 4, and 653 ps
of synthetic launch-clock delay. Its physical route has no such added delay.

The [CAE replay](../pareto/results/tile_k3d_directed1336.json) inserts the pair
at launches 16 and 17. D falls at 77,345,559 fs. The register samples at
77,348,795 fs. Removing the 16 fill launches and all following words
[preserves the 3,236 fs lead](pair.json) on CPU and CUDA. That lead also
[reproduces with the prefix](k3d.json). CAE uses a 742 ps high and 594 ps low
clock and drives inputs half a period after launch leaf zero. The replay uses
rising-edge timestamps and checks the observed launch clocks in the CAE control.
It cannot establish that a different duty cycle propagates the clock.

## Reproduce the check

Run from `wave-eda` with the [replay prerequisites](../README.md) and the
original gate exports under `../wave-physical/build/gate`. Each point gives
period in ps, K, and the ideal capture offset in ps. The negative offset shifts
the *relative* capture time exactly as an equal positive launch delay does.
The command writes results even for an expected sample failure. The offline
tests check which points should fail.

```sh
make -C replay cuda
python3 -B -m replay.adversarial.challenge tile_k3d pair \
  --point 1336 4 -653 --point 1592 3 0 --output build/adversarial/pair.json
python3 -B -m replay.adversarial.challenge tile_k3d neighbors --verify-all \
  --point 1336 4 -653 --point 1348 3 647 --point 1591 3 0 \
  --point 1592 3 0 --point 1593 3 0 --output build/adversarial/neighbors.json
python3 -B -m replay.adversarial.challenge tile_k3phase neighbors --verify-all \
  --drive-launch --point 1345 3 0 --point 1350 3 0 --point 1355 3 0 \
  --output build/adversarial/phase.json
python3 -B -m replay.adversarial.challenge tile_k3h neighbors --verify-all \
  --point 1305 3 384 --point 1433 3 0 --point 1450 3 0 \
  --output build/adversarial/k3h.json
python3 -B -m unittest discover -s replay/adversarial
```

Each physical lane receives the original pair and every one- and two-bit change
to its 64 participating bits across two words. This gives
4 × (1 + 64 + 2016) = 8,324 independent two-launch streams per setting.
Every reported queue and transition count matched between CPU and CUDA.
The [K3d challenge](neighbors.json) has 451 wrong pin samples at 1336 ps and
seven at 1348 ps. Its 1591, 1592 and 1593 ps unshifted controls have no
sample or aperture errors. The [routed K3phase test](phase.json) has no errors
at 1345, 1350 and 1355 ps. The [K3h runs](k3h.json) passed at 1433 and
1450 ps. A projected 1305 ps point also passed with an ideal 384 ps
capture offset. This search covers a neighborhood around one
transition. It leaves longer histories and other inputs untested.
