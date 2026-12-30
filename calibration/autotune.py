#!/usr/bin/env python3
"""Generate or verify clock presets indexed by a sampled two-tap monitor."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from . import divider
else:
    import divider
from timing import window


PHYSICAL = Path(__file__).resolve().parents[2] / "wave-physical"
CORNERS = {"ff": "ff_n40C_1v95", "tt": "tt_025C_1v80", "ss": "ss_n40C_1v40"}
# The controller decodes a thermometer reading, not a library name.
PRESET = {3: 1, 1: 2, 0: 3}


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=window.unique_keys)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def reports(timing_path, summary_path, directional_path, manifest_path):
    """Bind the directional SDF screen and routed timing to the same layout."""
    timing = read(timing_path)
    window.validate(timing)
    summary = read(summary_path)
    manifest = read(manifest_path)
    directional = read(directional_path)
    hashes = {"timing.json": digest(timing_path), "summary.json": digest(summary_path),
              "routed.v": summary["sha256"]["routed.v"], "directional.json": digest(directional_path)}
    for name in ("timing.json", "routed.v"):
        if hashes[name] != summary["sha256"][name] or hashes[name] != manifest["sha256"][name]:
            raise ValueError(f"{name} differs between gate export and route")
    if ("directional.json" in manifest["sha256"]
            and hashes["directional.json"] != manifest["sha256"]["directional.json"]):
        raise ValueError("directional screen changed since gate export")
    if manifest["source_sha256"] != summary["sha256"] or manifest["top"] != summary["top"]:
        raise ValueError("gate export and routed screen use different inputs")
    if {c["name"] for c in timing["corners"]} != set(CORNERS.values()) or set(directional) != set(CORNERS):
        raise ValueError("expected complete FF, TT and SS screens")
    for tag, row in directional.items():
        threshold = row["threshold_fs"]
        window.integer(threshold, "threshold_fs", 0)
        window.integer(row["min_period_ps"], "min_period_ps", 1)
        window.integer(row["uncertainty_ps"], "uncertainty_ps", 0)
        # Equality still permits cancellation at the event timestamp.
        if (row["uncertainty_ps"] != timing["uncertainty_ps"] or
                row["min_period_ps"] != threshold // 1000 + 1 + timing["uncertainty_ps"]):
            raise ValueError(f"{tag}: inconsistent directional floor")
        sdf = f"{tag}.sdf"
        hashes[sdf] = manifest["annotation"][tag]["sdf_sha256"]
        if hashes[sdf] != row["sdf_sha256"]:
            raise ValueError(f"{tag}: stale directional screen or SDF")
        if manifest["annotation"][tag]["flops"] != summary["flops"]:
            raise ValueError(f"{tag}: clock sink count differs in SDF")
    pulses = divider.pulse_limits(summary, hashes["timing.json"], set(CORNERS.values()))
    for c in timing["corners"]:
        if (not c.get("internal") or len(c["internal"]) != summary["internal_pins"]
                or len(c["endpoints"]) != summary["endpoint_rows"]):
            raise ValueError(f"{c['name']}: missing endpoint or internal coverage")
    return timing, pulses, directional, hashes


def measure(route, gate):
    inputs = reports(route / "timing.json", route / "summary.json", gate / "directional.json",
                     gate / "manifest.json")
    hashes = inputs[3]
    for path in (route / "routed.v", gate / "routed.v", gate / "timing.json",
                 *(gate / f"{tag}.sdf" for tag in CORNERS)):
        if digest(path) != hashes[path.name]:
            raise ValueError(f"{path} changed since export")
    return inputs


def characterize(timing, pulses, directional, step_ps=100, jitter_ps=5, drift_ppm=1000,
                 variation=None, launch=None, *, capture_cycles=2):
    """Pick a guarded external source period in each timing scenario."""
    window.integer(step_ps, "step_ps", 2)
    window.integer(jitter_ps, "jitter_ps", 0)
    window.integer(drift_ppm, "drift_ppm", 0)
    window.integer(capture_cycles, "capture_cycles", 2)
    if capture_cycles not in (2, 3) or (capture_cycles == 3 and variation):
        raise ValueError("only nominal three-cycle or two-cycle selection is supported")
    if step_ps % 2 or step_ps > 25600 or drift_ppm >= 1_000_000:
        raise ValueError("need an even step <= 25600 ps and drift < 1e6 ppm")
    rows = {}
    for c in timing["corners"]:
        tag = c["name"].split("_")[0]
        floor = directional[tag]["min_period_ps"]
        first_rejected = None

        def accept(period):
            return all(check["passed"] for check in variation(tag, period).values())

        def launch_margin(period):
            nonlocal first_rejected
            result = launch(tag, period, jitter_ps, drift_ppm)
            if variation:
                stress = result["ocv"]
                if not stress["passed"] and first_rejected is None:
                    first_rejected = dict(period_ps=period, **stress)
                return min(stress["setup_fs"], stress["hold_fs"])
            return min(pin[key + "_slack_fs"] for key, pin in result["worst"].items())

        # Enumerate 50% duty presets up to 25.6 ns. The step is an external
        # generator's resolution, independent of the monitor reference.
        bounds = divider.sweep(dict(timing, corners=[c]), capture_cycles, step_ps // 2,
                               2 * (25600 // step_ps), jitter_ps, drift_ppm,
                               pulses[c["name"]], floor, accept if variation else None,
                               launch_margin if launch else None)
        point = bounds["fastest" if variation or capture_cycles == 3 else "interior"]
        if point:
            del point["divisor"]
            if variation:
                point["ocv_checks"] = variation(tag, point["period_ps"])
            if launch:
                point["launch"] = launch(tag, point["period_ps"], jitter_ps, drift_ppm)
            if variation and launch:
                data_reserve = min(item["slack_fs"] for item in point["ocv_checks"].values())
                point["combined_margin_fs"] = min(point["combined_margin_fs"], data_reserve)
        rows[tag] = dict(corner=c["name"], min_period_ps=bounds["min_period_ps"],
                         max_period_ps=bounds["max_period_ps"], pulse_min_period_ps=pulses[c["name"]],
                         directional_min_period_ps=floor, rejected_by=bounds["rejected_by"],
                         candidates=len(bounds["divisors"]), point=point)
        if capture_cycles == 3:
            rows[tag]["periods_ps"] = [n * (step_ps // 2) for n in bounds["divisors"]]
        if first_rejected:
            rows[tag]["first_rejected_launch"] = first_rejected
    return rows


def calibrate(rows, sensor, step_ps=100, jitter_ps=5, drift_ppm=1000, ocv_ppm=0):
    """Only publish a table if every sample has one safe, unambiguous setting."""
    reference = sensor["reference_ps"]
    window.integer(reference, "reference_ps", 2)
    if reference != 10000 or sensor["hold_cycles"] != 8:
        raise ValueError("controller expects a 10 ns reference and 8-cycle probe")
    if set(sensor["corners"]) != set(CORNERS) or set(rows) != set(CORNERS):
        raise ValueError("need complete FF, TT and SS samples")
    delta = divider.error(reference, jitter_ps, drift_ppm)
    short_half = reference // 2 - divider.error(reference // 2, jitter_ps, drift_ppm)
    errors, entries, seen = [], [], set()
    for tag, monitor in sensor["corners"].items():
        code = monitor["code"]
        window.integer(code, f"{tag} code", 0)
        near, far = monitor["capture_cycles"]
        for index in (near, far):
            window.integer(index, f"{tag} capture index", 1)
        # At age 7, the controller sees a sample from two reference edges
        # earlier. One additional edge elapsed before the sensor launched.
        if max(near, far) > sensor["hold_cycles"] - 3:
            errors.append(f"{tag}: monitor not settled before the probe changes")
        if code != int(near == 1) + 2 * int(far == 1):
            errors.append(f"{tag}: observation disagrees with tap capture indices")
        lower, upper = monitor["min_reference_ps"], monitor["max_reference_ps"]
        window.integer(lower, "min_reference_ps", 1)
        if upper is not None:
            window.integer(upper, "max_reference_ps", 1)
        window.integer(monitor["pulse_min_period_ps"], "pulse_min_period_ps", 1)
        margins = [reference - delta - lower, 2 * short_half - monitor["pulse_min_period_ps"]]
        if upper is not None:
            margins.append(upper - reference - delta)
        if min(margins) < 0:
            errors.append(f"{tag}: reference outside guarded monitor window")
        if code in seen:
            errors.append(f"{tag}: overlapping sensor code {code}")
        seen.add(code)
        if code not in PRESET:
            errors.append(f"{tag}: invalid thermometer code {code}")
            continue
        row = rows[tag]
        point = row["point"]
        if not point:
            errors.append(f"{tag}: {row['rejected_by']}")
            continue
        entries.append(dict(lo=code, hi=code, clk_code=PRESET[code], tag=tag, corner=row["corner"],
                            period_ps=point["period_ps"], reference_margin_ps=min(margins)))
        if ocv_ppm:
            from calibration import ocv
            margin = ocv.sensor_margin_fs(monitor, sensor["uncertainty_ps"], reference - delta,
                                          reference + delta, ocv_ppm)
            entries[-1]["sensor_margin_fs"] = margin
            if margin < 0:
                errors.append(f"{tag}: ambiguous monitor under delay variation")
    entries.sort(key=lambda e: e["lo"])
    if not errors and any(a["period_ps"] <= b["period_ps"] for a, b in zip(entries, entries[1:])):
        errors.append("clock presets disagree with the sensor speed order")
    return dict(feasible=not errors, errors=errors, reference_ps=reference, sensor_bits=2,
                step_ps=step_ps, jitter_ps=jitter_ps, drift_ppm=drift_ppm,
                entries=[] if errors else entries, scenarios=rows)


def build(inputs, summary_path, sensor_path, ocv_ppm=0, ocv_bounds=None, launch_data=None,
          capture_cycles=2, **clock):
    if str(PHYSICAL) not in sys.path:
        sys.path.insert(0, str(PHYSICAL))
    from sensor.check import check

    timing, pulses, directional, hashes = inputs
    sensor = read(sensor_path)
    check(sensor)
    summary = read(summary_path)
    source = summary["sha256"]
    for name in CORNERS.values():
        lib = f"sky130_fd_sc_hd__{name}.lib"
        if sensor["sha256"][lib] != source[lib]:
            raise ValueError(f"{name}: monitor and tile use different libraries")
    if sensor["uncertainty_ps"] != timing["uncertainty_ps"]:
        raise ValueError("monitor and tile uncertainty differ")
    hashes = {**hashes, "sensor.json": digest(sensor_path), "sensor_routed.v": sensor["sha256"]["routed.v"]}
    window.integer(ocv_ppm, "ocv_ppm", 0)
    if ocv_bounds is not None and not ocv_ppm:
        raise ValueError("--ocv-bounds requires a positive --ocv-ppm")
    launch = variation = None
    if launch_data is not None:
        from calibration import aperture
        if ocv_ppm:
            _, manifest = launch_data
            if (manifest["middles"] or len(manifest["captures"]) != summary["endpoints"]
                    or len(manifest["launches"]) + summary["endpoints"] != summary["flops"]):
                raise ValueError("launch and capture counts disagree with the routed layout")
        launch = aperture.bind(*launch_data, timing["uncertainty_ps"], hashes, ocv_ppm=ocv_ppm)
    if ocv_ppm:
        from calibration import ocv
        constraints, hashes["bounds.json"] = ocv.load(
            summary, timing, pulses, directional, ocv_ppm, ocv_bounds)

        def variation(tag, period):
            return ocv.checks(constraints[tag]["rows"], period, ocv_ppm,
                              clock.get("jitter_ps", 5), clock.get("drift_ppm", 1000))

    rows = characterize(timing, pulses, directional, variation=variation, launch=launch,
                        capture_cycles=capture_cycles, **clock)
    table = calibrate(rows, sensor, ocv_ppm=ocv_ppm, **clock)
    if capture_cycles == 3:
        table["capture_cycles"] = capture_cycles
    if launch:
        table["launch_aware"] = True
    if ocv_ppm:
        table.update(ocv_ppm=ocv_ppm, skew_ps=ocv.SKEW_PS)
    return dict(table, hold_cycles=sensor["hold_cycles"], sha256=hashes)


def generate(route, gate, sensor, launch_aware=False, **clock):
    launch_data = None
    if launch_aware:
        from calibration import aperture
        launch_data = aperture.extract(gate, CORNERS), read(gate / "manifest.json")
    if clock.get("ocv_ppm"):
        if digest(route / "routed.spef") != read(route / "summary.json")["sha256"]["routed.spef"]:
            raise ValueError("routed.spef changed after the timing screen")
        if clock.get("ocv_bounds") is None and (gate / "bounds.json").exists():
            clock["ocv_bounds"] = gate / "bounds.json"
    return build(measure(route, gate), route / "summary.json", sensor, launch_data=launch_data, **clock)


def compare(saved, table):
    if json.dumps(read(saved), sort_keys=True) != json.dumps(table, sort_keys=True):
        raise ValueError("saved calibration differs from measured inputs or clock assumptions")


def audit(table_path, timing_path, summary_path, directional_path, sensor_path, manifest_path,
          launch_inputs=None, **clock):
    """Replay a saved table from reports without reopening the SDF or netlist."""
    inputs = reports(timing_path, summary_path, directional_path, manifest_path)
    launch_data = (read(launch_inputs), read(manifest_path)) if launch_inputs is not None else None
    table = build(inputs, summary_path, sensor_path, launch_data=launch_data, **clock)
    if launch_inputs is not None and clock.get("ocv_ppm"):
        if digest(launch_inputs) != table["sha256"]["launch_inputs.json"]:
            raise ValueError("launch input file differs from the archived pin data")
    compare(table_path, table)
    return table


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("route", type=Path, help="routed top directory")
    parser.add_argument("--gate", type=Path, help="gate preflight directory (default: same trial name)")
    parser.add_argument("--sensor", type=Path, required=True, help="characterized monitor results")
    parser.add_argument("--step-ps", type=int, default=100)
    parser.add_argument("--jitter-ps", type=int, default=5)
    parser.add_argument("--drift-ppm", type=int, default=1000)
    parser.add_argument("--launch-aware", action="store_true",
                        help="include routed launch D setup and hold at half-cycle input drive")
    parser.add_argument("--capture-cycles", choices=(2, 3), type=int, default=2,
                        help="three cycles select the fastest nominal code and require a deeper drain")
    parser.add_argument("--ocv-ppm", type=int, default=0,
                        help="select fastest presets under symmetric data variation and 20 ps extra skew")
    parser.add_argument("--ocv-bounds", type=Path, help="variation report for this exact route and SDF set")
    parser.add_argument("--check", type=Path, help="require exact agreement with a saved JSON table")
    args = parser.parse_args()
    try:
        gate = args.gate or PHYSICAL / "build/gate" / args.route.resolve().parents[1].name
        table = generate(args.route, gate, args.sensor, step_ps=args.step_ps,
                         jitter_ps=args.jitter_ps, drift_ppm=args.drift_ppm, ocv_ppm=args.ocv_ppm,
                         ocv_bounds=args.ocv_bounds, launch_aware=args.launch_aware,
                         capture_cycles=args.capture_cycles)
        if args.check:
            compare(args.check, table)
    except (KeyError, OSError, ValueError, TypeError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(table, indent=2))
    return 0 if table["feasible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
