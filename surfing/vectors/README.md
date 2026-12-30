# Generate training and holdout words

Use a [verified pulse graph](../lower/README.md) to produce packed inputs
and expected outputs. From `wave-eda`, run

```sh
dir=build/surf_lower/add8
python3 -B -m surfing.lower surfing/lower/add8.json surfing/lower/add8.sv \
  --mapper auto --scheduler auto --out "$dir"
python3 -B -m surfing.vectors "$dir/add8_wave.json" --out "$dir/train.hex"
python3 -B -m surfing.vectors "$dir/add8_wave.json" \
  --holdout "$dir/train.hex" --out "$dir/held.hex"
```

Each file contains one input word and its expected result per line, in
unsigned hexadecimal. Bit zero corresponds to the first logical launch or
capture label in the graph. Extra physical copies of a launch bit always
read the same logical bit. For this example, `01ff 100` means 255 + 1 = 256.
The graph supplies the expected values. The [fixed arithmetic
examples](../lower/examples.py) provide independent reference answers.

The generator builds a deterministic candidate pool, seeks missing output
polarities with bounded Yosys SAT when needed, then selects transitions that
exercise every output. It checks each selected word against a separate
scalar truth-table evaluator. `--holdout` validates the training answers and
output changes, then excludes every training input. If the remaining words
cannot toggle each output, generation fails. A small domain can require
repeated words within one file.

`--seed` defaults to 1 for training and 2 for holdout. By default, the
generator selects at least six launches. Use `--count N` to request exactly
N launches, at least two. Increase N if the selection leaves outputs
unchanged. Keep the graph, training, holdout and report filenames distinct.

The sibling `train.json` and `held.json` record the seeds, raw and canonical
graph digests, vector digests, witness counts and transition coverage.
`input_bits` in a report counts logical bits. The holdout report also
identifies the excluded training file by digest. Coverage measures settled
pin patterns, opposite transitions and single-input propagation. Electrical
timing and overlap still require waveform checks.
