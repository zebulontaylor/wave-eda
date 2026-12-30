"""Search measured capture settings and guarded periods for a routed wave block."""

import argparse
import json
from pathlib import Path

from calibration import aperture, autotune, divider, ocv
from timing import window
from variation import bounds


def settings(strobe, tag, pulse_ps, ppm):
    """Bound phase and duty distortion with independent early and late clock paths."""
    if strobe is None:
        return []
    codes = strobe["corners"][tag]["codes"]
    if [row["code"] for row in codes] != list(range(8)):
        raise ValueError(f"{tag}: expected all eight strobe codes")
    result = []
    for row in codes:
        for key in ("code", "launch_rise_ps", "capture_rise_ps", "launch_fall_ps",
                    "capture_fall_ps", "min_high_ps", "min_low_ps", "launch_min_high_ps",
                    "launch_min_low_ps", "capture_min_high_ps", "capture_min_low_ps"):
            window.integer(row[key], key, 0)
        phase = row["phase_ps"]
        window.integer(phase, "phase_ps")
        if phase != row["capture_rise_ps"] - row["launch_rise_ps"]:
            raise ValueError(f"{tag}: inconsistent phase for code {row['code']}")

        def error(a, b):
            # Each measured edge is rounded to whole ps.
            return 1 + window.ceil_div((a + b) * ppm, bounds.PPM)

        width = max(row["min_high_ps"], row["min_low_ps"])
        distortion = 0
        for clock in ("launch", "capture"):
            rise, fall = row[clock + "_rise_ps"], row[clock + "_fall_ps"]
            delta = fall - rise
            distortion = max(distortion, abs(delta) + error(rise, fall))
            width = max(width, row[clock + "_min_high_ps"] - delta + error(rise, fall),
                        row[clock + "_min_low_ps"] + delta + error(rise, fall))
        result.append(dict(code=row["code"], phase_ps=phase,
                           phase_error_ps=error(row["launch_rise_ps"], row["capture_rise_ps"]),
                           strobe_min_half_ps=width, distortion_ps=distortion,
                           pulse_min_period_ps=max(2 * width, pulse_ps + 2 * distortion)))
    return result


def sampled_corner(corner, uncertainty):
    """Keep the data valid at the sampling edge even for negative library checks."""
    return dict(corner, endpoints=[
        dict(pin, setup_ps=max(-uncertainty, pin["setup_ps"]),
             hold_ps=max(-uncertainty, pin["hold_ps"]))
        for pin in corner["endpoints"]])


def sampled_rows(corner, uncertainty, variation):
    """Add edge checks for pins with negative combined library and uncertainty costs."""
    original = variation["rows"]
    rows = dict(original)
    for kind, arrival, sign in (("setup", "late", -1), ("hold", "early", 1)):
        rows[kind] = original[kind].copy()
        coefficient = arrival + "_fs"
        by_pin = {row["node"]: row[coefficient] for row in original[kind]}
        for pin in corner["endpoints"]:
            if pin[kind + "_ps"] + uncertainty >= 0:
                continue
            name = pin["name"]
            time = pin[arrival + "_ps"]
            if name in by_pin:
                delay = by_pin[name]
            elif "capture_ps" in variation:
                # The signed envelope can drop a pin that becomes limiting
                # after clamping. Recover its coefficient from the clock tree.
                insertion = variation["capture_ps"][name.split("/")[0]]
                delay = 1000 * (time + insertion - variation["clock_floor_ps"])
            else:
                # A prepared envelope without clock data still bounds a dropped
                # row. At 100% stress some retained row must dominate it.
                offset = 1000 * (sign * time - pin[kind + "_ps"] - uncertainty)
                delay = max(row[coefficient] + offset - row["offset_fs"]
                            for row in original[kind] if row["offset_fs"] <= offset)
            rows[kind].append(bounds.constraint(name, 1000 * sign * time, **{arrival: delay}))
    return rows


def requirements(corner, uncertainty, pulse_ps, directional, launch, ppm, variation, *, sample_at_edge=False):
    """Reduce each check to the worst pin before applying period and phase."""
    tag = corner["name"][:2]
    if ppm:
        rows = (sampled_rows(corner, uncertainty, variation[tag]) if sample_at_edge
                else variation[tag]["rows"])
        budget = {kind: 0 if kind == "pulse" else -1000 * ocv.SKEW_PS for kind in rows}
        checks = bounds.margins(rows, budget, ppm, ppm)
    else:
        if sample_at_edge:
            corner = sampled_corner(corner, uncertainty)
        # At one ps and zero phase these checks contain one ps of period
        # in setup and separation. One-cycle hold has no period term.
        source = dict(corners=[corner], uncertainty_ps=uncertainty)
        checks = window.solve(source, 1, period_ps=1)["checks"]
        checks = {kind: dict(node=row["node"], slack_fs=1000 * (row["slack_ps"] - (kind != "hold")))
                  for kind, row in checks.items()}
        checks["pulse"] = dict(node="routed clock", slack_fs=-1000 * pulse_ps)
        checks["directional"] = dict(node=f"{directional['source']}->{directional['sink']}",
                                     slack_fs=-1000 * uncertainty - directional["threshold_fs"])
    # The external drive uses the unshifted reference. Both launch
    # apertures gain exactly half a period before jitter and drift.
    base = launch(tag, 100, 0, 0)
    for kind, pin in base["worst"].items():
        slack = base["ocv"][kind + "_fs"] if ppm else pin[kind + "_slack_fs"]
        checks["launch_" + kind] = dict(node=pin["pin"] + ":" + pin["edge"], slack_fs=slack - 50000)
    # A pulse at the cancellation timestamp and a zero launch aperture
    # both fail. Reserve one fs before comparing the remaining slack.
    strict = {"directional", "launch_setup", "launch_hold"}
    need = {key: -entry["slack_fs"] + (key in strict) for key, entry in checks.items()}
    return need, {key: entry["node"] for key, entry in checks.items()}


def sweep(need, nodes, codes, clock):
    """Keep the fastest passing point and the best reserve even when no point passes."""
    step, k = clock["step_ps"], clock["capture_cycles"]
    target = 1000 * clock["margin_ps"]
    guard = clock["jitter_ps"], clock["drift_ppm"]
    fixed = dict(code=None, phase_ps=0, phase_error_ps=0, distortion_ps=0)
    options = (fixed, *codes)
    result = dict(point=None, closest=None, fixed=None, fixed_closest=None, codes=codes,
                  candidates=0, launch_min_period_ps=None)
    for period in range(step, 25601, step):
        delta = divider.error(period, *guard)
        short, long = period - delta, period + delta
        half = period // 2 - divider.error(period // 2, *guard)
        launch_setup = 1000 * (half - delta) - need["launch_setup"]
        launch_hold = 1000 * half - need["launch_hold"]
        if result["launch_min_period_ps"] is None and min(launch_setup, launch_hold) >= target:
            result["launch_min_period_ps"] = period
        internal = 1000 * short - need["internal"]
        directional = 1000 * short - need["directional"]
        for code in options:
            phase, error = code["phase_ps"], code["phase_error_ps"]
            margins = dict(setup=1000 * (k * short + phase - error) - need["setup"],
                           hold=1000 * (-(k - 1) * long - phase - error) - need["hold"],
                           internal=internal, directional=directional,
                           launch_setup=launch_setup, launch_hold=launch_hold,
                           clock=2000 * (half - code["distortion_ps"]) - need["pulse"])
            if clock.get("ocv_ppm"):
                # The extracted pulse constraint is expressed as a full period.
                margins["clock"] //= 2
            if code is not fixed:
                margins["strobe"] = 1000 * (half - code["strobe_min_half_ps"])
                # Keep the capture index unique under a short period.
                margins["phase"] = (500 * short - 1000 * (abs(phase) + error)
                                    - int(phase >= 0))
            key = min(margins, key=margins.get)
            reserve = margins[key]
            best, closest = ("fixed", "fixed_closest") if code is fixed else ("point", "closest")
            if reserve >= target and code is not fixed:
                result["candidates"] += 1
            improve = result[closest] is None or reserve > result[closest]["margin_fs"]
            faster = reserve >= target and (result[best] is None or
                                            (period == result[best]["period_ps"]
                                             and reserve > result[best]["margin_fs"]))
            if not (improve or faster):
                continue
            point = dict(period_ps=period, code=code["code"], phase_ps=phase,
                         phase_error_ps=error, short_ps=short, long_ps=long, short_half_ps=half,
                         capture_ps=k * period + phase, margins_fs=margins,
                         margin_fs=reserve, limiting_check=key, deficit_fs=max(0, target - reserve))
            if improve:
                result[closest] = point
            if faster:
                result[best] = point
    if not codes:
        result.update(point=result["fixed"], closest=result["fixed_closest"])
    for name in ("point", "closest", "fixed", "fixed_closest"):
        point = result[name]
        if point:
            point["checks"] = {key: dict(node=nodes.get("pulse" if key == "clock" else key, key),
                                         slack_fs=slack) for key, slack in point["margins_fs"].items()}
    result["rejected_by"] = None if result["point"] else result["closest"]["limiting_check"]
    return result


def select(timing, pulses, directional, launch, strobe, *, step_ps=100, jitter_ps=5,
           drift_ppm=1000, margin_ps=0, ocv_ppm=0, variation=None, capture_cycles=2,
           sample_at_edge=False):
    """Screen prepared inputs. Use generate() to verify the route and preflight first."""
    clock = dict(step_ps=step_ps, jitter_ps=jitter_ps, drift_ppm=drift_ppm, margin_ps=margin_ps,
                 ocv_ppm=ocv_ppm, capture_cycles=capture_cycles)
    for key, value in clock.items():
        window.integer(value, key, 0)
    if (not 2 <= step_ps <= 25600 or step_ps % 2 or drift_ppm >= bounds.PPM or
            ocv_ppm >= bounds.PPM or capture_cycles not in (2, 3)):
        raise ValueError("need an even step in 2..25600 ps, ppm below 1e6 and two or three cycles")
    if bool(ocv_ppm) != (variation is not None):
        raise ValueError("need variation bounds exactly when ocv_ppm is positive")
    window.validate(timing)
    if ({c["name"] for c in timing["corners"]} != set(autotune.CORNERS.values())
            or set(pulses) != set(autotune.CORNERS.values()) or set(directional) != set(autotune.CORNERS)
            or (strobe is not None and set(strobe["corners"]) != set(autotune.CORNERS))):
        raise ValueError("need complete FF, TT and SS measurements")
    rows = {}
    for corner in timing["corners"]:
        name = corner["name"]
        tag = name[:2]
        if not corner.get("internal"):
            raise ValueError(f"{tag}: missing internal timing")
        pulse = pulses[name]
        need, nodes = requirements(corner, timing["uncertainty_ps"], pulse, directional[tag],
                                   launch, ocv_ppm, variation, sample_at_edge=sample_at_edge)
        codes = settings(strobe, tag, pulse, ocv_ppm)
        rows[tag] = sweep(need, nodes, codes, clock)
        rows[tag].update(corner=name, pulse_min_period_ps=pulse,
                         directional_min_period_ps=directional[tag]["min_period_ps"])
    errors = [f"{tag}: {row['rejected_by']}" for tag, row in rows.items() if not row["point"]]
    if sample_at_edge:
        clock["sample_at_edge"] = True
    return dict(clock, scenarios=rows, errors=errors, feasible=not errors, entries=[],
                fixed_feasible=all(row["fixed"] for row in rows.values()),
                skew_ps=ocv.SKEW_PS if ocv_ppm else 0)


def extract_bounds(gate, periods=(1000, 1000, 1000)):
    """Extract stress constraints even when the reference periods fail timing."""
    return bounds.report(Path(gate), periods, dict(jitter_ps=5, drift_ppm=1000, skew_ps=ocv.SKEW_PS))


def program(table, sensor):
    """Attach a code to each unambiguous sensor observation after validating the reference."""
    rows = table["scenarios"]
    preset = autotune.calibrate(rows, sensor, table["step_ps"], table["jitter_ps"],
                                table["drift_ppm"], table["ocv_ppm"])
    for entry in preset["entries"]:
        point = rows[entry["tag"]]["point"]
        entry.update(code=point["code"], phase_ps=point["phase_ps"])
        if table["ocv_ppm"]:
            reserve = table["margin_ps"]
            pulse = sensor["corners"][entry["tag"]]["pulse_min_period_ps"]
            half = sensor["reference_ps"] // 2
            half -= divider.error(half, table["jitter_ps"], table["drift_ppm"])
            if (entry["sensor_margin_fs"] < 1000 * reserve or entry["reference_margin_ps"] < reserve
                    or 2 * (half - reserve) < pulse):
                preset["errors"].append(f"{entry['tag']}: insufficient sensor margin")
    if preset["errors"]:
        preset.update(entries=[], feasible=False)
    return dict(table, **preset, hold_cycles=sensor["hold_cycles"])


def generate(route, gate, strobe=None, *, sensor=None, ocv_ppm=0, ocv_bounds=None, **clock):
    """Bind a complete gate export and optionally issue a sensor-indexed program."""
    route, gate = Path(route), Path(gate)
    timing, pulses, directional, hashes = autotune.measure(route, gate)
    summary = autotune.read(route / "summary.json")
    manifest = autotune.read(gate / "manifest.json")
    if (manifest["middles"] or len(manifest["captures"]) != summary["endpoints"]
            or len(manifest["launches"]) + len(manifest["captures"]) != summary["flops"]):
        raise ValueError("expected launch and capture banks only")
    if autotune.digest(route / "routed.spef") != summary["sha256"]["routed.spef"]:
        raise ValueError("routed.spef changed since preflight")
    for corner in timing["corners"]:
        pins = {row["name"] for row in corner["endpoints"]}
        if pins != {pin + "/D:" + edge for pin in manifest["captures"] for edge in ("rise", "fall")}:
            raise ValueError(f"{corner['name']}: incomplete capture timing")
    launch = aperture.bind(aperture.extract(gate, autotune.CORNERS), manifest,
                           timing["uncertainty_ps"], hashes, ocv_ppm=ocv_ppm)
    variation = None
    if ocv_ppm:
        if ocv_bounds is None and (gate / "bounds.json").exists():
            ocv_bounds = gate / "bounds.json"
        variation, hashes["bounds.json"] = ocv.load(
            summary, timing, pulses, directional, ocv_ppm, Path(ocv_bounds) if ocv_bounds else None,
            extract=lambda: extract_bounds(gate))
        if clock.get("sample_at_edge"):
            from gate.check import clock_insertions

            for tag, data in variation.items():
                delays = clock_insertions((gate / f"{tag}.sdf").read_text(), manifest["captures"])
                # Allow one ps for the precision of the printed clock arcs.
                data["capture_ps"] = {pin: window.ceil_div(fs, 1000) + 1 for pin, fs in delays.items()}
    elif ocv_bounds is not None:
        raise ValueError("ocv_bounds requires positive ocv_ppm")

    def measurement(path, check, name):
        path = Path(path)
        report = autotune.read(path)
        check(report)
        for corner in autotune.CORNERS.values():
            lib = f"sky130_fd_sc_hd__{corner}.lib"
            if report["sha256"][lib] != summary["sha256"][lib]:
                raise ValueError(f"{corner}: {name} and route use different libraries")
        hashes[name + ".json"] = autotune.digest(path)
        return report

    if strobe is not None:
        from strobe.check import check
        strobe = measurement(strobe, check, "strobe")
        if any(strobe["corners"][tag]["library"] != library for tag, library in autotune.CORNERS.items()):
            raise ValueError("strobe corner names differ from the routed timing")
    result = select(timing, pulses, directional, launch, strobe, ocv_ppm=ocv_ppm,
                    variation=variation, **clock)
    result.update(sha256=hashes)
    if sensor is not None:
        from sensor.check import check
        sensor = measurement(sensor, check, "sensor")
        if sensor["uncertainty_ps"] != timing["uncertainty_ps"]:
            raise ValueError("sensor and route uncertainty differ")
        hashes["sensor_routed.v"] = sensor["sha256"]["routed.v"]
        return program(result, sensor)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("route", type=Path)
    parser.add_argument("--gate", required=True, type=Path)
    parser.add_argument("--strobe", type=Path, help="measured strobe results, omit for zero phase")
    parser.add_argument("--sensor", type=Path, help="produce a program indexed by sensor taps")
    parser.add_argument("--step-ps", type=int, default=100)
    parser.add_argument("--jitter-ps", type=int, default=5)
    parser.add_argument("--drift-ppm", type=int, default=1000)
    parser.add_argument("--margin-ps", type=int, default=0)
    parser.add_argument("--capture-cycles", type=int, choices=(2, 3), default=2)
    parser.add_argument("--sample-at-edge", action="store_true",
                        help="require data to be stable at the simulation edge")
    parser.add_argument("--ocv-ppm", type=int, default=0)
    parser.add_argument("--ocv-bounds", type=Path)
    parser.add_argument("--check", type=Path)
    args = vars(parser.parse_args())
    saved = args.pop("check")
    try:
        result = generate(**args)
        if saved:
            autotune.compare(saved, result)
    except (KeyError, OSError, ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return 0 if result["feasible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
