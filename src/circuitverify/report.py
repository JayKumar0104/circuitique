"""Text and JSON reports. Every report carries the identity manifest of the inputs."""
from __future__ import annotations

import json

from . import __version__

SCOPE = ("Scope: connectivity, part presence, values and footprints (and pad nets when a board is given), compared with "
         "the supplied specification only. A pass does not establish electrical function, component ratings, safety, "
         "reliability or fabrication readiness, and is only as good as the independence and accuracy of the specification.")


def check_report(findings, identity, stats, compare_net_names, with_board) -> dict:
    counts: dict = {}
    for f in findings:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    return {
        "command": "check",
        "tool_version": __version__,
        "result": "PASS" if not findings else "FAIL",
        "finding_count": len(findings),
        "counts": dict(sorted(counts.items())),
        "options": {"compare_net_names": compare_net_names, "pad_parity": with_board},
        "stats": stats,
        "findings": [f.to_dict() for f in findings],
        "identity": identity,
        "scope": SCOPE,
    }


def identity_lines(identity) -> list:
    out = [f"  tool: circuitverify {identity['tool_version']}   kicad-cli: {identity.get('kicad_cli_version') or 'not found'}   time: {identity['created_utc']}"]
    for f in identity["files"]:
        out.append(f"  {f.get('role', 'file'):8s} {f['path']}  sha256 {f['sha256']}")
    return out


def check_text(rep: dict) -> str:
    lines = [f"CircuitVerify {rep['tool_version']}: check", "Identity:"] + identity_lines(rep["identity"])
    st = rep["stats"]
    lines.append(f"Compared: {st['spec_parts']} spec parts / {st['spec_nets']} spec nets / {st['spec_pins']} spec pins against "
                 f"{st['netlist_parts']} netlist parts / {st['netlist_nets']} nets" + (f"; {st['board_pads']} board pads" if st.get("board_pads") is not None else ""))
    if rep["result"] == "PASS":
        lines.append("Result: PASS (no differences found)")
    else:
        lines.append(f"Result: FAIL ({rep['finding_count']} finding(s): " + ", ".join(f"{k} x{v}" for k, v in rep["counts"].items()) + ")")
        for f in rep["findings"]:
            lines.append(f"  [{f['kind']}] {f['message']}")
    lines.append(rep["scope"])
    return "\n".join(lines)


def write_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, sort_keys=False)
        fh.write("\n")
