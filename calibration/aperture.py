"""Read the launch-pin timing used to screen a half-cycle input drive."""

from hashlib import sha256
import json
import re
import sys

from calibration.autotune import PHYSICAL
if str(PHYSICAL) not in sys.path:
    sys.path.insert(0, str(PHYSICAL))
from gate import launch
from timing.window import ceil_div, integer


def extract(folder, tags):
    """Save pin delays in fs, in positive then negative D edge order."""
    inputs = {}
    for tag in tags:
        checks, clocks, capture, uncertainty, hashes = launch.load(folder, tag)
        pins = {pin: {key: [row[key, edge] for edge in launch.EDGES]
                      for key in ("SETUP", "HOLD", "wire")} for pin, row in checks.items()}
        inputs[tag] = dict(clocks_fs=clocks, capture=capture, pins_fs=pins,
                           uncertainty_ps=uncertainty, raw_sdf_sha256=hashes["raw_sdf_sha256"],
                           sdf_sha256=hashes["sdf_sha256"])
    return inputs


def bind(inputs, manifest, uncertainty, hashes, *, ocv_ppm=0):
    """Check both polarities of every launch pin before comparing periods."""
    launches, captures = manifest["launches"], manifest["captures"]
    if (not launches or not captures or len(set(launches + captures)) != len(launches) + len(captures)):
        raise ValueError("invalid launch or reference clock inventory")
    capture = captures[0]
    if set(inputs) != {"tt", "ff", "ss"}:
        raise ValueError("need launch inputs for all three corners")
    integer(ocv_ppm, "ocv_ppm", 0)
    if ocv_ppm >= 1_000_000:
        raise ValueError("ocv_ppm must be below 1000000")
    if ocv_ppm:
        from calibration.ocv import SKEW_PS
    timing = {}
    penalties = {}
    for tag, row in inputs.items():
        coverage = manifest["annotation"][tag]
        if ocv_ppm and (coverage.get("flops") != len(launches) + len(captures)
                        or any(row.get(key) != coverage.get(key)
                               or not re.fullmatch("[0-9a-f]{64}", row.get(key, ""))
                               for key in ("raw_sdf_sha256", "sdf_sha256"))):
            raise ValueError(f"{tag}: incomplete launch-bank coverage or SDF digest")
        if (row["sdf_sha256"] != hashes[tag + ".sdf"]
                or row["raw_sdf_sha256"] != coverage["raw_sdf_sha256"]
                or row["uncertainty_ps"] != uncertainty):
            raise ValueError(f"{tag}: different launch timing or SDF")
        hashes[f"{tag}/raw.sdf"] = row["raw_sdf_sha256"]
        clocks, data = row["clocks_fs"], row["pins_fs"]
        if (row["capture"] != capture or set(data) != set(launches)
                or set(clocks) != {*launches, capture}):
            raise ValueError(f"{tag}: incomplete launch timing")
        for value in clocks.values():
            integer(value, "clock insertion", 0)
        checks = {}
        for pin in launches:
            checks[pin] = {}
            for key in ("SETUP", "HOLD", "wire"):
                values = data[pin][key]
                if not isinstance(values, list) or len(values) != len(launch.EDGES):
                    raise ValueError(f"{tag} {pin}: need both D transitions")
                for edge, value in zip(launch.EDGES, values):
                    integer(value, key, 0 if key == "wire" else None)
                    checks[pin][key, edge] = value
        timing[tag] = checks, clocks
        if ocv_ppm:
            # Bound both polarities with the longest wire in this corner.
            longest = max(row["wire", edge] for row in checks.values() for edge in launch.EDGES)
            penalties[tag] = SKEW_PS * 1000 + ceil_div(longest * ocv_ppm, 1_000_000)
    hashes["launch_inputs.json"] = sha256(encode(inputs)).hexdigest()

    def evaluate(tag, period, jitter, drift):
        result = launch.margins(*timing[tag], capture, period, uncertainty, jitter, drift)
        if ocv_ppm:
            extra = penalties[tag]
            worst = result["worst"]
            setup = worst["setup"]["setup_slack_fs"] - extra
            hold = worst["hold"]["hold_slack_fs"] - extra
            result["ocv"] = dict(extra_fs=extra, setup_fs=setup, hold_fs=hold,
                                 setup_pin=worst["setup"]["pin"], hold_pin=worst["hold"]["pin"],
                                 passed=min(setup, hold) > 0)
        return result

    return evaluate


def encode(inputs):
    return (json.dumps(inputs, sort_keys=True, indent=2) + "\n").encode()
