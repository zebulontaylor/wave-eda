# Check a capture window in GPURTL

[aperture.py](aperture.py) checks one scalar net in a GPURTL v1 `.qwav`.
It reports changes near a sample and checks the bit against an optional
expected sequence. Use it to locate a suspect event in the original waveform.

## Try a pulse across a cycle boundary

From `wave-eda/`, point `G` at a GPURTL checkout. The reducer and checker use
Python 3.10+ and the standard library. [pulse.vcd](pulse.vcd) starts low, rises
at 65 ps, falls at 66 ps and rises again at 68 ps.

```sh
G=../../GPURTL
out=$(mktemp -d)
python3 -B -m unittest discover -s replay
python3 -B "$G/golden/reduce.py" replay/pulse.vcd --strip dut \
  --cycle-fs 64000 --t0 2000 --cycles 2 --bins 64 \
  --dump "$out/pulse.qwav" -o "$out/pulse.diff.json"
python3 replay/aperture.py "$out/pulse.qwav" --net D \
  --at-ps 66 --setup-ps 1 --hold-ps 2 --expect 0
```

The sample matches `0`, but the command exits 1. All three transitions lie
in the inclusive 65–68 ps window, at cycle/bin `0/63`, `1/0` and `1/2`.
An edge flagged with `in_window: false` lies within half a bin of the window.
Rounding could put the original event inside, so that also exits 1. A wrong
bit exits 1 even on a quiet net. Exit 0 means no visible issue in these
samples. Exit 2 indicates invalid input, a missing or ambiguous net, or
insufficient history or tail.

For a CPU replay, use GPURTL's built `gpurtl-ref` with its packed fixture.

```sh
"$G/build/gpurtl-ref" "$G/fixtures/tiny/tiny.img" \
  --stim "$G/fixtures/tiny/tiny.stim.bin" --trace 0 \
  --dump-qwav "$out/tiny.qwav" -o "$out/tiny"
python3 replay/aperture.py "$out/tiny.qwav" --net n4 \
  --at-ps 500 --setup-ps 10 --hold-ps 10 --expect 00110001
```

This checks eight captures 1 ns apart and exits 0. For other traces, verify
`0 <= trace < array.shape[0]` in the matching `gpurtl-ref` output
(`$out/tiny.traces.json` here). This fixture has traces 0–3. A request for
trace 4 produces an all-zero QWAV with a successful exit. The QWAV header
contains no trace count.

`--expect` gives one bit per capture, earliest first. Omit it for one
stability check. The checker uses the last recorded bin at or before each
sample. Use absolute time for `--at-ps`. Override the QWAV period with
`--step-ps`. All time options accept ps with up to three decimal places.

## Check waves in flight

Use a continuous SDF-annotated gate VCD with the actual launch spacing.
Check annotation coverage, clock alignment, dump duration and unknown bits
before reducing it. Use the destination **D pin** including interconnect delay.
For launch zero at `L`, period `T`, latency `k` and phase `p`, start at
`L + k*T + p` and step by `T`. Supply the expected bits in launch order.
Include the [timing model](../timing/README.md) uncertainty in both margins,
rounding any negative combined margin up to zero. For an internal pin,
probe the quiet interval between one wave's latest arrival and the next
wave's earliest arrival. Trace any transition there back to its inputs
in the original VCD. A quiet pin alone cannot identify which wave arrived.

GPURTL's CPU and CUDA engines replay mapped input and flop values from
stimulus. Both carry the last bin's value between cycles and discard events
rounded past the cycle. CPU `--dump-qwav` is useful for single-cycle debugging.
CUDA's `.traces.f32` sums capacitance-weighted toggles and cannot identify pin
values. SDF `TIMINGCHECK` records supply no margins to the engines.

QWAV keeps two-state bins. Reduction can collapse pulses, replace X/Z with
zero and extend held values through the requested time range. Confirm any
candidate against the full-resolution VCD and corner timing reports.

## Where to extend GPURTL

The paths here are relative to the existing GPURTL checkout. Keep its SDF and netlist readers, then test continuous propagation on the CPU before using the CUDA scheduler.

| File | Current behavior | Test for the extension |
| --- | --- | --- |
| `ref/engine.c` | `expand_inputs` clears a wave to its previous bit. `raster_wave` skips bins beyond the period. `update_prev` retains the last bit. | Send two opposing transitions across a boundary. Carry pending events and any cancellable pulse into the next interval. Compare absolute timestamps. |
| `gpu/cuda_kernel.cu` | `raster4` skips bins at or above 256. The aggregate uses the last bit to seed the next cycle. | Keep independent traces parallel. Retain active events per net and emit selected pin timestamps and launch IDs before aggregation. |
| `gpu/cuda_rt.h` and `gpu/cuda_host.cu` | The current representation allows 15 events per net per cycle and reports overflow. | Force a sixteenth transition. Fail explicitly or spill to a checked queue. Record overflow and truncation counters on every run. |
| `sdf/sdf.py` | `_SKIP_CELL_KW` skips `TIMINGCHECK`. | Read setup and hold from the STA report. Check the same transition polarity at the destination pin. |

For a continuous reference, [the parity bench](../../wave-physical/gate/README.md) emits a compact trace that preserves the receiver's edge times and D transitions. Compare the new engine with those events before timing it on larger designs.
