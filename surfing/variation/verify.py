"""Check nominal and split-die SDF replays against CAE pin logs."""

import argparse
import json
from pathlib import Path

from .controls import Control, LONG, PHYSICAL, PRESETS


def compare(cut, fast, split):
    checks = {}
    for name, folder, field in (("compact_cut15", cut, "common"), ("tile_cm2700", fast, "common"),
                                ("tile_cm3100", split, "split")):
        manifest = json.loads((folder / "manifest.json").read_text())
        cases = PRESETS[name].items() if field == "common" else [("ss", 12400)]
        for tag, period in cases:
            ctrl = Control(PHYSICAL / "build/gate" / name, tag)
            if manifest["sha256"]["routed.v"] != ctrl.hashes["routed.v"]:
                raise ValueError("CAE logs refer to a different netlist")
            if field == "split":
                spec = manifest["synthetic"]
                if (spec["mode"] != field or spec["percent"] != -5 or
                        spec["routed_def_sha256"] != ctrl.hashes["routed.def"]):
                    raise ValueError("expected the split field on the same layout")
                source = spec["source_sdf_sha256"]
            else:
                source = manifest["annotation"][tag]["sdf_sha256"]
            if source != ctrl.hashes[tag + ".sdf"]:
                raise ValueError("different nominal SDF")
            logs = folder / f"{tag}_{period}"
            record = ctrl.run(field, -5 if field == "split" else 0, period, LONG, logs=logs)
            checks.setdefault(name, {})[tag] = record
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for layout in ("cut", "fast", "split"):
        parser.add_argument(layout, type=Path)
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2))
