#!/usr/bin/env bash
set -euo pipefail
root=${1:?Pass the GPURTL checkout path}
out=build/replay
tiny="$root/fixtures/tiny/tiny"
mkdir -p "$out"
"$root/build/gpurtl-ref" "$tiny.img" --stim "$tiny.stim.bin" --trace 0 \
    --dump-qwav "$out/tiny.qwav" -o "$out/cpu" --gold "$tiny.traces.f32"
"$root/build/gpurtl-cuda" "$tiny.img" --stim "$tiny.stim.bin" -o "$out/gpu" \
    --gold "$out/cpu.traces.f32"
cmp "$out/gpu.traces.f32" "$out/cpu.traces.f32"
python3 replay/aperture.py "$out/tiny.qwav" --net n4 --at-ps 500 \
    --setup-ps 10 --hold-ps 10 --expect 00110001 > "$out/tiny.json"
python3 -B "$root/golden/reduce.py" replay/pulse.vcd --strip dut \
    --cycle-fs 64000 --t0 2000 --cycles 2 --bins 64 \
    --dump "$out/pulse.qwav" -o "$out/pulse.diff.json"
code=0
python3 replay/aperture.py "$out/pulse.qwav" --net D --at-ps 66 \
    --setup-ps 1 --hold-ps 2 --expect 0 > "$out/pulse.json" || code=$?
if ((code != 1)); then echo "Expected pulse diagnostic exit 1, got $code" >&2; exit 1; fi
python3 - <<'PY'
import json
from pathlib import Path

sample, = json.loads(Path('build/replay/pulse.json').read_text())['samples']
if sample['mismatch'] or [(e['cycle'], e['bin']) for e in sample['edges']] != [(0, 63), (1, 0), (1, 2)]:
    raise SystemExit('Expected a correct bit with three transitions around capture')
print('PASS CPU and GPU aggregate traces, eight CPU samples and cross-boundary pulse detection')
PY
