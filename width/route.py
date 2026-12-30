"""Read the data path and the selected launch and receiver clocks."""

from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from replay import cases, routed
from .measure import measure

PHYSICAL = Path(__file__).resolve().parents[2] / "wave-physical"


def _clocked_sdf(text, manifest, code):
    """Collapse the programmed clock tree to its exact rising leaf times."""
    if type(code) is not int or not 0 <= code <= 7:
        raise ValueError("Expected a three-bit strobe code")
    if str(PHYSICAL) not in sys.path:
        sys.path.insert(0, str(PHYSICAL))
    from gate.integrated import clock_insertions

    banks = manifest["launches"] + manifest["captures"]
    clocks = clock_insertions(text, banks, code)[0]

    def wire(match):
        src, dest = match.groups()
        if dest.endswith("/CLK"):
            fs = clocks[dest[:-4]]
            ns = f"{fs // 1000000}.{fs % 1000000:06d}"
            return f"    (INTERCONNECT clk {dest} ({ns}:{ns}:{ns}))\n"
        if "wp_strobe" in src + dest or dest.startswith("clkload"):
            return ""
        return match[0]

    def cell(match):
        return "" if "wp_strobe" in match[0] or "(INSTANCE clkload" in match[0] else match[0]

    text = re.sub(r"^    \(INTERCONNECT (\S+) (\S+) .*\n", wire, text, flags=re.M)
    return re.sub(r"^ \(CELL\n.*?^ \)\n", cell, text, flags=re.M | re.S)


def load(path, manifest=None, code=None):
    """Load a propagation SDF, using the staged code for an integrated trial."""
    path = Path(path)
    text = path.read_text()
    if "wp_strobe_mux" in text:
        if manifest is None:
            manifest = json.loads(path.with_name("manifest.json").read_text())
        if code is None:
            code = manifest["integrated"]["cases"][path.stem]["code"]
        text = _clocked_sdf(text, manifest, code)
    return routed._region(*routed.read_raw(path, text=text))


def _stimulus(path, manifest, ports, pins):
    if "custom" in manifest:
        return cases._custom_stream(path, manifest, len(ports), len(pins))
    top = manifest["top"]
    width = len(ports) // len(manifest["inputs"])
    words = cases._words(top, len(ports), manifest["words"], int(manifest["seed"], 16))
    return words, [cases._result(top, width, word) for word in words]


def _source(gate, manifest, table, root, tag):
    """Select a preflight, joint route, or already staged corner."""
    integrated = manifest.get("integrated")
    point = table["scenarios"][tag]["point"] if table else None
    if table and not point:
        raise ValueError(f"{tag}: no selected operating point")
    if integrated:
        staged = integrated["cases"][tag]
        if point and any(point[key] != staged[key] for key in ("code", "period_ps", "phase_ps")):
            raise ValueError(f"{tag}: selection differs from the staged clock")
        point = staged
    if table and table.get("integrated") and not integrated:
        if root is None:
            raise ValueError("Use the integrated settings path to locate the routed SDF")
        run = table["scenarios"][tag]
        code = point["code"]
        row = run["codes"][code]
        if row["code"] != code or row["point"] != point:
            raise ValueError(f"{tag}: inconsistent code selection")
        folder = root / "route"
        if not (folder / "routed.v").is_file():
            folder /= manifest["top"]
        path = folder / run["corner"] / str(code) / "routed.sdf"
        digest = row["sdf_sha256"]
    else:
        path = gate / f"{tag}.sdf"
        digest = manifest["annotation"][tag]["sdf_sha256"]
        if table and not integrated and table["sha256"][path.name] != digest:
            raise ValueError(f"{tag}: settings refer to a different preflight")
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"{path}: SDF hash mismatch")
    return path, point, digest


def screen(gate, settings=None, *, corners=None, top=8, limit=None, explore=0):
    """Measure the supplied gate vectors at each requested corner."""
    gate = Path(gate)
    path = gate / "manifest.json"
    manifest = json.loads(path.read_text())
    if manifest.get("middles"):
        raise ValueError("Expected a single combinational region")
    if limit is not None and (type(limit) is not int or limit < 2):
        raise ValueError("Expected at least two words")
    if type(explore) is not int or explore < 0:
        raise ValueError("Expected a nonnegative search batch count")
    root = None
    if isinstance(settings, (str, Path)):
        root = Path(settings).parent
        settings = json.loads(Path(settings).read_text())
    if settings and settings.get("top", manifest["top"]) != manifest["top"]:
        raise ValueError("Settings refer to another design")
    selected = list(corners or manifest["annotation"])
    if not selected or len(selected) != len(set(selected)) or not set(selected) <= manifest["annotation"].keys():
        raise ValueError("Expected distinct corners in the gate manifest")
    report = dict(top=manifest["top"], manifest_sha256=sha256(path.read_bytes()).hexdigest(),
                  corners={})
    for tag in selected:
        sdf, point, digest = _source(gate, manifest, settings, root, tag)
        circuit = load(sdf, manifest, point["code"] if point else None)
        ports, pins = cases.interface(circuit, manifest)
        circuit.receivers = {pin: circuit.receivers[pin] for pin in pins}
        words, outputs = _stimulus(path, manifest, ports, pins)
        words, outputs = words[:limit], outputs[:limit]
        period = point["period_ps"] * 1000 if point else None
        integrated = manifest.get("integrated") or (settings and settings.get("integrated"))
        phase = point["phase_ps"] * 1000 if point and not integrated else 0
        result = measure(circuit, ports, words, top=top, period_fs=period,
                         phase_fs=phase, expected=outputs)
        result.update(sdf_sha256=digest, words=len(words), code=point["code"] if point else None)
        if explore:
            from .explore import search
            result["search"] = search(circuit, ports, words, result, explore, top)
        del result["launches"]
        report["corners"][tag] = result
    return report
