"""Bound early and late data variation on a routed tile and choose guarded clock codes."""

import argparse
import csv
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from balance.physical import CORNERS, PREFIX, digest, read
from calibration.divider import error, pulse_limits
from timing import window

PHYSICAL = Path(__file__).resolve().parents[2] / 'wave-physical'
PPM = 1_000_000
GRID = range(100, 25601, 100)
STRESS = (0, 10_000, 20_000, 30_000, 50_000)


def constraint(node, offset, early=0, late=0):
    """Slack in fs is available time + offset − e*early − l*late, for fractions e,l."""
    if min(early, late) < 0:
        raise ValueError(f"{node}: negative data delay coefficient")
    return dict(node=node, offset_fs=offset, early_fs=early, late_fs=late)


def envelope(rows):
    """Drop a row only when a retained one is at least as restrictive everywhere."""
    kept = []
    for b in sorted(rows, key=lambda r: (r["offset_fs"], r["node"])):
        # Maximize a's slack minus b's on the unit square. Period, skew and
        # phase cancel because rows belong to the same type of check.
        if not any(a["offset_fs"] + max(0, b["early_fs"] - a["early_fs"])
                   + max(0, b["late_fs"] - a["late_fs"]) <= b["offset_fs"] for a in kept):
            kept.append(b)
    return kept


def available(period_ps, cycles, jitter_ps=5, drift_ppm=1000, skew_ps=20, phase_ps=0):
    """Return the adverse time budget in fs for each check before its row offset."""
    delta = error(period_ps, jitter_ps, drift_ppm)
    short, long = period_ps - delta, period_ps + delta
    half = period_ps // 2
    sep = 1000 * (short - skew_ps)
    return dict(setup=1000 * (cycles * short + phase_ps - skew_ps),
                hold=1000 * (-(cycles - 1) * long - phase_ps - skew_ps),
                internal=sep, directional=sep,
                pulse=2000 * (half - error(half, jitter_ps, drift_ppm)))


def margins(rows, budget, early_ppm=0, late_ppm=0):
    """Check equality exactly before rounding reported slack down to whole fs."""
    checks = {}
    for kind, group in rows.items():
        slack, node = min(((budget[kind] + r["offset_fs"]) * PPM
                           - early_ppm * r["early_fs"] - late_ppm * r["late_fs"], r["node"])
                          for r in group)
        checks[kind] = dict(node=node, slack_fs=slack // PPM,
                            passed=slack > 0 if kind == "directional" else slack >= 0)
    return checks


def tolerance(rows, budget, early=True, late=True):
    """Maximum passing whole ppm. None means the unscaled check already fails."""
    limit = (PPM - 1, "range", "")
    for kind, group in rows.items():
        for r in group:
            reserve = (budget[kind] + r["offset_fs"]) * PPM - int(kind == "directional")
            if reserve < 0:
                return None
            coefficient = early * r["early_fs"] + late * r["late_fs"]
            if coefficient:
                limit = min(limit, (reserve // coefficient, kind, r["node"]))
    return dict(ppm=limit[0], check=limit[1], node=limit[2])


def skew_limit(rows, budget, skew_ps, ppm=0):
    """Largest additional differential skew in whole ps, with duration guards retained."""
    if any(budget["pulse"] + r["offset_fs"] < 0 for r in rows["pulse"]):
        return None
    reserve = min((budget[k] + r["offset_fs"]) * PPM - int(k == "directional")
                  - ppm * (r["early_fs"] + r["late_fs"])
                  for k in rows if k != "pulse" for r in rows[k])
    limit = skew_ps + reserve // (1000 * PPM)
    return limit if limit >= 0 else None


def profile(rows, cycles, period, clock):
    budget = available(period, cycles, **clock)
    checks = margins(rows, budget)
    differential = min(v["slack_fs"] for k, v in checks.items() if k != "pulse")
    return dict(period_ps=period, max_skew_ps=skew_limit(rows, budget, clock["skew_ps"]),
                guarded_slack_fs=differential, symmetric=tolerance(rows, budget),
                fast_only=tolerance(rows, budget, late=False),
                slow_only=tolerance(rows, budget, early=False))


def sweep(rows, cycles, period, clock):
    candidates = [(t, tolerance(rows, available(t, cycles, **clock))) for t in GRID]
    feasible = [(t, cap["ppm"]) for t, cap in candidates if cap is not None]
    best = max(feasible, key=lambda it: it[1], default=None)
    calibrated = profile(rows, cycles, period, clock)
    budget = available(period, cycles, **clock)
    calibrated["nominal"] = margins(rows, available(period, cycles, 0, 0, 0))
    calibrated["guarded"] = margins(rows, budget)
    calibrated["stress"] = {}
    for f in STRESS:
        checks = margins(rows, budget, f, f)
        kind = min(checks, key=lambda k: (checks[k]["slack_fs"], checks[k]["passed"]))
        skew = skew_limit(rows, budget, clock["skew_ps"], f)
        calibrated["stress"][str(f)] = dict(check=kind, max_skew_ps=skew, **checks[kind])
    return dict(calibrated=calibrated,
                fastest=profile(rows, cycles, feasible[0][0], clock) if feasible else None,
                best=profile(rows, cycles, best[0], clock) if cycles == 2 and best else None,
                fastest_ps_by_ppm={str(f): next((t for t, cap in feasible if cap >= f), None)
                                   for f in STRESS})


def validate_report(report, hashes, timing, pulses, directional, *, flops=None):
    """Verify saved wave constraints before selecting a clock from them."""
    tags = {name[:2] for name in CORNERS}
    kinds = {"setup", "hold", "internal", "directional", "pulse"}
    u = timing["uncertainty_ps"]
    if (report["sha256"] != hashes or report["cycles"] != 2 or report["uncertainty_ps"] != u
            or set(report["corners"]) != tags or set(directional) != tags
            or {c["name"] for c in timing["corners"]} != set(CORNERS)):
        raise ValueError("variation report does not match routed timing")
    for corner in timing["corners"]:
        tag = corner["name"][:2]
        data = report["corners"][tag]
        rows, counts = data["rows"], data["checks"]
        if (set(counts) != kinds or set(rows) != kinds
                or counts["setup"] != len(corner["endpoints"]) or counts["hold"] != counts["setup"]
                or counts["internal"] != len(corner["internal"]) or counts["directional"] <= counts["internal"]
                or (flops is not None and counts["pulse"] != 2 * flops)):
            raise ValueError(f"{tag}: incomplete variation checks")
        for kind, group in rows.items():
            if not group or len(group) > counts[kind]:
                raise ValueError(f"{tag} {kind}: missing or extra constraints")
            for row in group:
                window.integer(row["offset_fs"], "offset_fs")
                window.integer(row["early_fs"], "early_fs", int(kind not in ("setup", "pulse")))
                window.integer(row["late_fs"], "late_fs", int(kind not in ("hold", "pulse")))
                if ((kind in ("setup", "pulse") and row["early_fs"])
                        or (kind in ("hold", "pulse") and row["late_fs"])):
                    raise ValueError(f"{tag} {kind}: unexpected delay coefficient")
        period = data["calibrated"]["period_ps"]
        source = dict(uncertainty_ps=u, corners=[corner])
        checks = window.solve(source, 2, period_ps=period)["checks"]
        expected = {name: 1000 * v["slack_ps"] for name, v in checks.items()}
        expected["pulse"] = 1000 * (period - pulses[corner["name"]])
        expected["directional"] = 1000 * (period - u) - directional[tag]["threshold_fs"]
        nominal = margins(rows, available(period, 2, 0, 0, 0))
        if {name: v["slack_fs"] for name, v in nominal.items()} != expected:
            raise ValueError(f"{tag}: variation constraints disagree with routed slacks")
        if any(data[k] != v for k, v in sweep(rows, 2, period, report["clock"]).items()):
            raise ValueError(f"{tag}: variation sweep does not reproduce")
    return report["corners"]


def time_corner(route, lib, summary, corner, scratch):
    """Repeat routed STA and collect every flop's clock insertion on the same graph."""
    from screen import check_annotation, endpoints

    name = corner["name"]
    top = summary["top"]
    script = PHYSICAL / "scripts/measure.tcl"
    env = dict(os.environ, TOP=top, LIB=str(lib), NETLIST=str(route / "routed.v"),
               PARASITICS=str(route / "routed.spef"), INTERNAL=str(int(bool(corner.get("internal")))),
               WAVE_CLOCK_PORT="clk")
    run = subprocess.run(["sta", "-no_init", "-exit", str(script)], env=env, cwd=scratch,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if run.returncode or "Warning:" in run.stdout or "Error:" in run.stdout:
        raise ValueError(f"STA export failed: {run.stdout}")
    check_annotation(scratch / "parasitics.rpt")
    pins = {p["name"].split(":")[0] for p in corner["endpoints"]}
    if (endpoints(scratch / "paths.tsv", pins) != corner["endpoints"]
            or (scratch / "limits.rpt").read_text().strip()):
        raise ValueError(f"{name}: endpoint timing changed or electrical checks failed")
    latencies = {}
    header, *clock_rows = (scratch / "clock.tsv").read_text().splitlines()
    if header.split() != ["pin", "rise_min_ns", "rise_max_ns"]:
        raise ValueError(f"{name}: unexpected clock report")
    for line in clock_rows:
        pin, lo, hi = line.split()
        if pin in latencies or lo != hi or not pin.endswith("/CLK"):
            raise ValueError(f"{name}: inconsistent clock arrival at {pin}")
        latencies[pin] = Decimal(lo) * 1000
    if len(latencies) != summary["flops"] or min(latencies.values()) <= 0:
        raise ValueError(f"{name}: missing propagated clock delays")
    return latencies


def endpoint_rows(paths, corner, floor, clocks, u):
    capture = {}
    with paths.open() as f:
        for p in csv.DictReader(f, delimiter="\t"):
            pin = p["pin"]
            c = Decimal(p["capture_latency_ps"])
            if abs(clocks[pin[:-1] + "CLK"] - c) > Decimal("0.05"):
                raise ValueError(f"{pin}: inconsistent capture latency")
            capture[pin] = math.ceil(c)
    setup, hold = [], []
    for row in corner["endpoints"]:
        name = row["name"]
        extra = capture[name.split(":")[0]] - floor
        e, l = row["early_ps"], row["late_ps"]
        setup.append(constraint(name, -1000 * (l + row["setup_ps"] + u), late=1000 * (l + extra)))
        hold.append(constraint(name, 1000 * (e - row["hold_ps"] - u), early=1000 * (e + extra)))
    return dict(setup=setup, hold=hold)


def branch_rows(circuit, internal, edges, floor, u):
    """Split quiet.inspect's directional threshold into early and late contributions."""
    from gate.inertial import quiet

    by_name = {p["name"]: p for p in internal}
    wires = {g.name: g for g in circuit.nodes}
    cells = {pin: g for g in circuit.nodes if g.name in by_name for pin in g.inputs}
    checks = []
    # At T=1 ps and U=0 the diagnostic gives 1000 fs minus each threshold.
    for b in quiet.inspect(circuit, internal, 1, 0, edges):
        if "margin_fs" not in b:
            continue
        src, sink = b["source"], b["sink"]
        cell = cells[sink]
        wire = wires[sink].delays[0]
        for i, edge in enumerate(("rise", "fall")):
            if len(cell.inputs) == 1 and cell.lut in (1, 2):
                # A pending rising output is cancelled by a falling input on
                # a buffer, or a rising input on an inverter.
                next_edge = 1 - i if cell.lut == 2 else i
                e = edges[src][next_edge] + wire[next_edge]
            else:
                e = 1000 * by_name[src]["early_ps"] + min(wire)
            threshold = 1000 - b["available_" + edge + "_fs"] + b[edge + "_fs"]
            early = e - 1000 * floor
            checks.append(constraint(f"{src}->{sink}:{edge}", -threshold - 1000 * u,
                                     early=early, late=early + threshold))
    if not checks:
        raise ValueError("missing directional checks")
    return checks


def extract(route, gate, summary, corner, u, lib, sdf):
    from screen import check_pulses

    name = corner["name"]
    pulse = summary["corners"][name]["pulse"]
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        clocks = time_corner(route, lib, summary, corner, scratch)
        if check_pulses(scratch / "pulse.rpt", set(clocks), u) != pulse:
            raise ValueError(f"{name}: clock pulse check changed")
        # Subtract a lower bound on every launch insertion. Leave 1 ps
        # for OpenSTA's printed clock precision and ns to ps conversion.
        floor = math.floor(min(clocks.values())) - 1
        rows = endpoint_rows(scratch / "paths.tsv", corner, floor, clocks, u)
        rows["pulse"] = [constraint(pulse["limiting_pin"] + ":" + pulse["polarity"],
                                    -1000 * pulse["min_period_ps"])]
        if gate:
            from gate.inertial import quiet
            from replay import routed
            internal = corner["internal"]
            edges = quiet.arrivals(scratch / "internal.tsv", internal)
            rows["internal"] = [
                constraint(p["name"], 1000 * (p["early_ps"] - p["late_ps"] - p["guard_ps"] - u),
                           1000 * (p["early_ps"] - floor), 1000 * (p["late_ps"] - floor))
                for p in internal]
            rows["directional"] = branch_rows(routed.load(sdf), internal, edges, floor, u)
    reduced = {k: envelope(v) for k, v in rows.items()}
    checks = {k: len(v) for k, v in rows.items()}
    checks["pulse"] = pulse["checks"]
    return dict(clock_floor_ps=floor, checks=checks, rows=reduced)


def report(source, periods, clock, registered=False):
    from replay.routed import SKY130HD

    sys.path[:0] = [str(PHYSICAL), str(PHYSICAL / "scripts")]
    gate = None if registered else source.resolve()
    manifest = read(gate / "manifest.json") if gate else None
    route = PHYSICAL / manifest["route"] if gate else source.resolve()
    summary = read(route / "summary.json")
    data = read(route / "timing.json")
    window.validate(data)
    hashes = summary["sha256"].copy()
    pulse_limits(summary, digest(route / "timing.json"), {c["name"] for c in data["corners"]})
    if set(summary["corners"]) != set(CORNERS) or any(
            bool(gate) != bool(c.get("internal")) for c in data["corners"]):
        raise ValueError("expected three corners and internal checks on wave regions only")
    if gate and (manifest["top"] != summary["top"] or manifest["source_sha256"] != hashes):
        raise ValueError("gate export and routed summary differ")
    libs = {name: SKY130HD.resolve() / f"{PREFIX}{name}.lib" for name in CORNERS}
    for path in [route / "routed.v", route / "routed.spef", *libs.values()]:
        if digest(path) != hashes[path.name]:
            raise ValueError(f"{path}: routed input changed")
    cycles = 1 if registered else 2
    corners = {}
    for name, period in zip(CORNERS, periods, strict=True):
        tag = name[:2]
        sdf = gate / f"{tag}.sdf" if gate else None
        if gate:
            hashes[sdf.name] = manifest["annotation"][tag]["sdf_sha256"]
            if digest(sdf) != hashes[sdf.name] or digest(gate / "routed.v") != hashes["routed.v"]:
                raise ValueError("netlist or SDF changed since gate export")
        corner, = [c for c in data["corners"] if c["name"] == name]
        bound = extract(route, gate, summary, corner, data["uncertainty_ps"], libs[name], sdf)
        bound.update(sweep(bound["rows"], cycles, period, clock))
        corners[tag] = bound
    return dict(layout=source.name, top=summary["top"], sha256=hashes,
                cycles=cycles, uncertainty_ps=data["uncertainty_ps"], clock=clock, corners=corners)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="gate export, or routed top with --registered")
    parser.add_argument("--registered", action="store_true", help="one cycle per register stage")
    parser.add_argument("--periods", type=int, nargs=3, required=True, metavar=("TT", "FF", "SS"))
    parser.add_argument("--jitter-ps", type=int, default=5)
    parser.add_argument("--drift-ppm", type=int, default=1000)
    parser.add_argument("--skew-ps", type=int, default=20)
    args = parser.parse_args()
    clock = dict(jitter_ps=args.jitter_ps, drift_ppm=args.drift_ppm, skew_ps=args.skew_ps)
    if min(clock.values()) < 0 or args.drift_ppm >= PPM or any(t not in GRID for t in args.periods):
        parser.error("need nonnegative budgets, drift < 1e6 ppm and grid periods 100..25600 by 100 ps")
    try:
        result = report(args.source, args.periods, clock, args.registered)
    except (KeyError, ValueError, TypeError, OSError) as e:
        parser.error(str(e))
    print(json.dumps(result, indent=2))
    return 0 if all(v["calibrated"]["symmetric"] for v in result["corners"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
