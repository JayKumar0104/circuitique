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


MUTATION_SCOPE = ("The mutation score applies only to the operators listed above and to the specification supplied. It measures how well "
                  "this specification and these checks detect these synthetic single faults; it is not a probability of detecting real defects, "
                  "and says nothing about faults outside the operator set (for example wrong component ratings). Targets (which pin, net or "
                  "part) are a seeded SAMPLE of the possible faults, not an exhaustive enumeration. Mutants that change nothing the "
                  "specification can express (swapped pins of a two-terminal R / C / L part, or a change that keeps the partition of pins "
                  "into nets) AND that no enabled check flags are classified 'equivalent' and are not in the score; a mutant that any enabled "
                  "check flags (pin-specific comparison, net names with compare_net_names, board pad parity) is genuine and counted by its "
                  "detection result. The structural part is a heuristic and the list is printed so it can be reviewed. A part_added mutant is detected by the new reference designator alone; its bridging connection is "
                  "not examined.")


def mutate_report(result, summary, identity, stats, compare_net_names, with_board) -> dict:
    from . import __version__ as v
    return {
        "command": "mutate", "tool_version": v,
        "baseline": "PASS" if result["baseline_clean"] else "FAIL",
        "baseline_findings": result["baseline_findings"],
        "seed": result["seed"], "cap_per_operator": result["cap_per_operator"],
        "options": {"compare_net_names": compare_net_names, "board_operators": with_board},
        "stats": stats, "summary": summary,
        "skipped_pads": result.get("skipped_pads", []),
        "undetected": [m for m in result["mutants"] if not m["detected"]],
        "mutants": result["mutants"],
        "identity": identity, "scope": MUTATION_SCOPE,
    }


def mutate_text(rep: dict) -> str:
    lines = [f"CircuitVerify {rep['tool_version']}: mutate", "Identity:"] + identity_lines(rep["identity"])
    if rep["baseline"] != "PASS":
        lines.append(f"Baseline: FAIL ({len(rep['baseline_findings'])} finding(s)). The unmutated design does not pass, so no mutants were run; fix this first.")
        for f in rep["baseline_findings"]:
            lines.append(f"  [{f['kind']}] {f['message']}")
        return "\n".join(lines)
    s = rep["summary"]
    lines.append(f"Baseline: PASS   seed: {rep['seed']}   max mutants per operator: {rep['cap_per_operator']}")
    lines.append(f"  {'operator':26s}{'genuine':>8s}{'detected':>10s}{'undetected':>12s}{'equivalent':>12s}{'invalid':>9s}")
    for op, v in s["per_operator"].items():
        lines.append(f"  {op:26s}{v['total']:8d}{v['detected']:10d}{v['total'] - v['detected']:12d}{v['equivalent']:12d}{v['invalid']:9d}")
    pct = "n/a" if s["score"] is None else f"{100 * s['score']:.1f}%"
    lines.append(f"Mutation score (genuine mutants only): {s['detected']}/{s['total']} detected ({pct})")
    lines.append(f"Not in the score: {len(s['equivalent'])} equivalent and {len(s['invalid'])} invalid mutant(s); "
                 f"all mutants generated: {s['all_total']} ({s['all_detected']} flagged by the checks)")
    if s["trivially_detected"]:
        lines.append(f"Of the genuine detections, {len(s['trivially_detected'])} are part_added mutants, detected by the new reference alone "
                     f"({', '.join(s['trivially_detected'])})")
    if s.get("flagged_equivalent_candidates"):
        lines.append(f"{len(s['flagged_equivalent_candidates'])} genuine mutant(s) are structurally equivalent candidates (swapped pins of a two-terminal "
                     "part, or an unchanged partition) that an enabled check flags, so the detection result counts "
                     f"(they are detected because the checks are pin-specific, or compare net names or pad parity): {', '.join(s['flagged_equivalent_candidates'])}")
    if s["equivalent"]:
        lines.append("Equivalent mutants (counted separately, not in the score):")
        for m in s["equivalent"]:
            lines.append(f"  {m['id']}: {m['description']}  [{m['reason']}]")
    if s["invalid"]:
        lines.append("Invalid mutants (not applied, not in the score):")
        for m in s["invalid"]:
            lines.append(f"  {m['id']}: {m['description']}  [{m['reason']}]")
    if rep.get("skipped_pads"):
        lines.append("Board pads left out of the board operators (several physical pads share one number): " + ", ".join(rep["skipped_pads"]))
    und = [m for m in rep["undetected"] if m["classification"] == "genuine"]
    if und:
        lines.append("Genuine mutants NOT detected:")
        for m in und:
            lines.append(f"  {m['id']}: {m['description']}")
    else:
        lines.append("Genuine mutants not detected: none")
    lines.append(rep["scope"])
    return "\n".join(lines)
