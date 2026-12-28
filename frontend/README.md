# Check a wave candidate in SystemVerilog

Keep the datapath in synthesizable SystemVerilog. Put the candidate in a
module with explicit launch and capture registers and name its ports in a
small JSON file. The module defines the hardware boundary. The manifest
selects which registered outputs to check.

Start with the subset that Yosys accepts through
[`read_verilog -sv`](https://yosyshq.readthedocs.io/projects/yosys/en/stable/cmd/index_frontends.html).
The dot product uses a generate loop for four multipliers and a two-level
adder tree. The shifter uses a variable shift. Both fit ordinary modules
and `always_ff`. If a future design needs additional
SystemVerilog features, try a frontend that produces the same Yosys cells.
Consider a new language only if repeated designs need a construction rule
that modules and an external check cannot express.

## Run the checker

From `wave-eda`, with Python 3 and Yosys on `PATH` and the sibling repositories
checked out alongside it, run

```sh
python3 frontend/check_wave.py frontend/dot4.json ../wave-array/rtl/dot4.sv
python3 frontend/check_wave.py frontend/sll.json ../wave-rv32/rtl/sll.sv
python3 frontend/check_wave.py frontend/parity.json ../wave-array/rtl/parity.sv
```

The first command reports 32 launch bits and 10 capture bits. The second
reports 37 and 32. The parity tree has 64 launch bits and one capture bit. The gate count describes Yosys's generic logic. Use the
mapped design for area and timing.

To see a failure, change `top` to `dot4_pipe` in a copy of
[dot4.json](dot4.json) and run the first command with that copy. The checker
exits 1 and names a bit of `products_q`, the intermediate product register.
Run the small RTL fixtures with `python3 -B -m unittest discover -s frontend`.

## Define the region

Use simple identifiers and list whole top-level ports. For the dot product,
`clock` is the single-bit input `clk`, `launch` lists `a` and `b`, and
`capture` lists `sum`. Each capture bit must be the Q of a plain rising-edge
flip-flop. Each launch input bit must feed a single such flip-flop in the
declared region. Both banks use the named clock.

[check_wave.py](check_wave.py) lowers processes, flattens hierarchy and uses
[Yosys techmap](https://yosyshq.readthedocs.io/projects/yosys/en/stable/cmd/index_passes_techmap.html#techmap-generic-technology-mapper)
to expose single-bit gates. It follows the
[JSON signal IDs](https://yosyshq.readthedocs.io/projects/yosys/en/v0.49/cmd/write_json.html)
backward from each capture D. Every capture bit must have at least one gate
on a path from a launch flop. Every declared launch bit must reach the capture
bank. A raw input, direct register bypass, intermediate state, wrong clock,
unknown value or unsupported cell in that path fails the check. The accepted
gate types are listed in `GATES`. Yosys also checks the design for conflicting
drivers, undriven wires and combinational loops.

Keep reset, enable and validity logic outside the candidate data paths.
For a design with replicated launch registers, check one kernel at a time.
Only the declared outputs select data paths.

## What a pass means

A pass establishes connectivity in this generic netlist. In zero-delay RTL,
both wave modules capture the preceding edge's launch. Use simulation to
check arithmetic and transaction ordering. For a physical capture two cycles
after launch, check setup for the current wave, hold against the next launch
and separation at internal nodes. The [timing window solver](../timing/README.md)
takes those bounds as inputs.
