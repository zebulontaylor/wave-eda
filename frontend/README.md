# Check a wave candidate in SystemVerilog

Put the datapath in a synthesizable SystemVerilog module with explicit
launch and capture registers. [Infer the port manifest](#infer-the-port-manifest)
for a whole module or [write one](#define-the-region) to select specific
data ports and set their packed order.

Start with the subset that Yosys accepts through
[`read_verilog -sv`](https://yosyshq.readthedocs.io/projects/yosys/en/stable/cmd/index_frontends.html).
The dot product uses a generate loop for four multipliers and a two-level
adder tree. The shifter uses a variable shift. Both fit ordinary modules
and `always_ff`. If a future design needs additional
SystemVerilog features, try a frontend that produces the same Yosys cells.
Consider a new language only if repeated designs need a construction rule
that modules and an external check cannot express.

## Infer the port manifest

From `wave-eda` with Python 3.10+ and Yosys, run

```sh
python3 -B -m frontend.infer_region ../wave-rv32/surfing/exec/operation.sv
python3 -B -m frontend.infer_region --top small_hd_wave ../wave-array/rtl/small_hd.sv \
  --out build/frontend/small_hd.json
```

The first command prints the [RV32 manifest](../../wave-rv32/surfing/exec/operation.json).
The second selects one of the two top modules in `small_hd.sv` and saves
the checked manifest. The [surfing block driver](../../wave-lab/examples/surf_block/README.md)
can run this step directly from `--rtl`.

[Inference](infer_region.py) uses the sole module that no other module
instantiates. If several qualify, choose one with `--top NAME`. Pass all
its RTL dependencies. The clock comes from the register clock pins and
must connect directly to one single-bit input. Every other input and
every output must pass the [region checks](#define-the-region). Keep
resets and enables outside the data path. Use an explicit manifest if
unrelated control ports share the module.

Each bank follows the module's port list, with the first port in the low
bits of its packed word. Within a port the rightmost index comes first.
For `input [3:5] a, input [4:2] b`, bit zero is `a[5]` and bit three is
`b[2]`. The [pulse graph](../surfing/lower/README.md#read-the-graph)
lists the resulting bit labels in order.

If some outputs copy launch bits unchanged, the [surfing compiler](../surfing/lower/README.md#registered-copies)
can insert pulse relays with `--allow-bypass`. Pass this option to both
`frontend.infer_region` and `surfing.lower` when running them separately.
The manifest only describes ports. The conventional checker below still
requires a gate on every capture path.

## Run the checker

From `wave-eda`, run `make regions` with Python 3.10+, Yosys and the sibling
repositories. This checks the three controls below plus the
[carry-save dot product](dot4csa.json), [Hamming distances](small_hd.json)
and two 2×2 tiles with [adder-tree](tiled.json) and
[carry-save](tiledcsa.json) reductions.
To check a single control, run its command below.

```sh
python3 frontend/check_wave.py frontend/dot4.json ../wave-array/rtl/dot4.sv
python3 frontend/check_wave.py frontend/sll.json ../wave-rv32/rtl/sll.sv
python3 frontend/check_wave.py frontend/parity.json ../wave-array/rtl/parity.sv
```

The first command reports 32 launch bits and 10 capture bits. The second
reports 37 and 32. The parity tree has 64 launch bits and one capture bit.
The gate count describes Yosys's generic logic. Use the mapped design for
area and timing.

To see a failure, change `top` to `dot4_pipe` in a copy of
[dot4.json](dot4.json) and run the first command with that copy. The checker
exits 1 and names a bit of `products_q`, the intermediate product register.
Run `python3 -B -m unittest discover -s frontend` for the RTL and mapped
fixtures. With sibling builds present, the tests also check each control's
input bits per output, reject the midpoint registers and compare the pin
maps with the available STA reports.

## Map input bits to timing endpoints

After [mapping the controls](../../wave-physical/README.md), run
`make mapped-regions` from `wave-eda`. Each report goes to
`build/frontend/<top>.json`. To check an individual netlist, use

```sh
mkdir -p build/frontend
python3 frontend/check_wave.py frontend/dot4.json \
  --mapped ../wave-physical/build/dot4_wave/mapped.json --out build/frontend/dot4_wave.json
```

The report identifies the top, clock and SHA-256 of the input `mapped.json`.
Each `capture` entry gives a D pin and the list of input bits that can
reach it through the gate connections. For example, `capture["sum[0]"]`
in the dot-product control lists bits 0, 4, 8 and 12 of each operand.
Look up each bit in `launch` for its Q pin. The D and Q names match the
`pin` and `launch` columns of OpenSTA's `paths.tsv`. The `internal` list
contains each combinational output in the selected cones once.

To keep a separate map for a trial, set `MAPPED_BUILD` to the directory
containing its top, `MAPPED_DESIGNS` to the manifest stem and `MAPPED_OUT`
to a new report directory. For example, with a Hamming-distance build in
`trials/hd`, run

```sh
make mapped-regions MAPPED_BUILD=../wave-physical/build/trials/hd \
  MAPPED_DESIGNS=small_hd MAPPED_OUT=build/frontend/hd
```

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
unknown value or unsupported cell in that path fails the check. Both input
modes reject conflicting drivers, undriven data paths and combinational loops.

The mapped check uses the SKY130 HD cell declarations from the lab's
`mapped.json` to verify pin coverage and directions. It accepts plain
`dfxtp` flops and the single-output gate families in `SKY_GATES`. For RTL,
`GATES` lists the generic gates. The checker propagates launch bits through
shared logic in topological order, so a bit that reaches one endpoint by
several paths appears once for that endpoint.

Keep reset, enable and validity logic outside the candidate data paths.
Only the declared outputs select data paths.

The [carry-save tile](../../wave-array/rtl/tiledcsa.sv) instantiates the
same input registers twice for each row and column. Its `make regions`
command uses `--merge` to let Yosys share identical plain rising-edge RTL
flops before checking. Without that flag, replicated launch flops fail.
The mapped check always requires a single physical launch flop per input
bit in the selected region. Check the map to confirm synthesis shared them.

## What a pass means

A pass establishes structural connectivity in the selected netlist. It
doesn't prove that every path can toggle under a legal input sequence.
In zero-delay RTL, the wave modules capture the preceding edge's launch.
Use simulation to check arithmetic and transaction ordering. For a physical
capture two cycles after launch, check setup for the current wave, hold
against the next launch and separation at internal nodes. The
[timing window solver](../timing/README.md) takes those bounds as inputs.
