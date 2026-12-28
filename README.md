# Wave timing tools

Use three checks for different failure modes. Each tool works independently, so a design can enter the timing screen as soon as its launch and capture boundaries are known.

| Tool | Input | What it catches |
| --- | --- | --- |
| [SystemVerilog region checker](frontend/README.md) | RTL files and a port manifest | Missing launch bits, unregistered inputs, hidden state, direct bypasses and wrong clocks |
| [Period and phase solver](timing/README.md) | Per-corner endpoint and internal delays in ps | Setup, hold against the next wave and insufficient internal separation |
| [GPURTL capture checker](replay/README.md) | One scalar net in a quantized waveform | Wrong sampled bits and visible transitions near capture |

Run `make check` from this directory with Python 3.10+ and Yosys. Run `make regions` to check the three example regions in sibling repositories. Try the [balanced fixture](timing/examples/balanced.json) and then the [internal collision](timing/examples/collision.json). The second command exits 1 even though its endpoint checks pass at 525 ps.

```sh
python3 timing/window.py timing/examples/balanced.json --cycles 2 --period-ps 525
python3 timing/window.py timing/examples/collision.json --cycles 2 --period-ps 525
```

For physical inputs, run the [SKY130 flow](../wave-physical/README.md) with an explicit internal guard. Inspect its pin inventory, corner set and electrical limits before using the [comparison script](../wave-lab/scripts/compare.py). A positive timing window is a candidate for continuous gate simulation.

## Define an experiment

Start from two ordinary SystemVerilog modules that share the arithmetic. The baseline registers a midpoint and the candidate omits it. List the clock and external data ports in a manifest such as [dot4.json](frontend/dot4.json). Check one region per module. Keep validity, destination tags and flow control outside the timed logic.

Use the RTL model's actual one-cycle launch-to-capture latency for functional tests. Only a timed implementation can capture an older wave. Specify the intended edge and phase to the timing solver, then verify the correspondence between launches and results in the timed netlist. Never infer a physical latency from a module name.

## Replay with GPURTL

With the CPU and CUDA executables already built in the adjacent GPURTL checkout, run `make replay`. Override the path with `make replay GPURTL=/path/to/GPURTL`. This compares the tiny fixture's aggregate traces byte for byte, checks eight reference captures and requires the supplied pulse to trip the window check. Outputs land in `build/replay/`.

Both existing engines discard delayed events beyond a cycle. They cannot validate overlapping waves. To debug one today, reduce a continuous gate-level waveform as described in the [replay guide](replay/README.md) and confirm suspected violations in the original trace.
