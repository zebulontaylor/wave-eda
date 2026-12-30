# Stress a selected clock with CPU replay

Run from `wave-eda` with the [width simulator prerequisites](README.md).
Use the preflight `gate` directory and clock settings from the same Waveflow
round. Replace `ID` and `round1` with your build and round.

```sh
round=../wave-lab/build/waveflow_ID/design/round1
python3 -B -m width.stress "$round/gate" --settings "$round/joint/integrated.json" \
  --samples 4 --output build/width/joint_stress.json
python3 -B -m width.stress "$round/gate" --settings "$round/fixed.json" \
  --samples 4 --output build/width/fixed_stress.json
```

For a retuned strobe use the joint route's `integrated_ocv.json`. The tool
checks the SDF and timing hashes for each selected code. Each run starts
with unknown data and launches the entire gate stream at a constant
period. Use `--corner ss --limit 256` to check the first 256 launches at SS.
The command writes the report and exits 1 for any wrong sample or receiver
aperture error, 0 if all runs pass and 2 for input errors.

## Delay changes

`--ppm 50000` changes data delays by ±5%. Each arc is rounded to the
nearest fs after scaling. The data path starts at launch CLK to Q and
includes logic cells and wires up to receiver D. The short and long
periods come from the setting's jitter and drift limits. Positive
`capture_skew_ps` delays every receiver clock relative to launch.
`--skew-ps 20` sets the magnitude of this additional skew.

| Run | Data delays | Period | Additional skew |
| --- | --- | --- | --- |
| `nominal` | Unchanged | Selected | None |
| `slow`, `fast` | All longer or all shorter | Selected | None |
| `setup` | All longer | Short | Capture earlier |
| `hold` | All shorter | Long | Capture later |
| `strobe_setup`, `strobe_hold` | Same as `setup`, `hold` | Same | Same, plus opposite strobe shifts |
| `slow_rise`, `slow_fall` | One polarity longer, the other shorter | Short | None |
| `sample_N` | Each instance independently faster or slower | Short | None |

The two strobe runs apply only to a [joint route](../../wave-physical/strobe/integrate/README.md).
The simulator follows the selected path to each strobe output. At setup
it lengthens the launch branch and shortens the capture branch by the
specified fraction. Hold reverses both changes. Each shift applies once
to all leaves of its tree. The nominal leaf times already include phase.

`--samples N` adds N fields. Each instance and its incoming wires share one
sign for the entire stream. The first field uses `--seed` (default 1).
Subsequent fields increment it by one. The same instance names in different
corners receive the same signs.

## Read a failure

In `corners.<tag>.runs.<run>`, `sample_errors` counts wrong bits, unknowns
and events exactly at capture. `first_sample_error` records the zero-based
launch index, expected and actual bits and nearby D events. Times start
at the first rising edge of the source clock.

`aperture_errors` counts transitions violating setup or hold, including
collisions. The [receiver checker](../replay/stress.py) adds timing
uncertainty to each polarity's library requirements and clips negative
requirements to zero. `setup_min_fs` and `hold_min_fs` are the smallest
observed slacks. In `first_aperture_error`, negative `dt_fs` means the
transition preceded capture. A next wave that arrives before capture
can violate the setup aperture and overwrite the intended result.
Check both error counts even if all sampled bits match.

These fields test specific transitions. They assume correct launches
and a stable clock code. They do not test clock pulse widths, sensor
selection or analog behavior. Use the [variation bounds](../variation/README.md)
for path coverage beyond this stream.
