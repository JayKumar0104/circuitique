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
    py = f"   python: {identity['python_version']}" if identity.get("python_version") else ""
    out = [f"  tool: circuitverify {identity['tool_version']}{py}   kicad-cli: {identity.get('kicad_cli_version') or 'not found'}   time: {identity['created_utc']}"]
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
    with open(path, "w", encoding="utf-8", errors="backslashreplace") as fh:
        json.dump(obj, fh, indent=2, sort_keys=False)
        fh.write("\n")


MUTATION_SCOPE = ("The mutation score applies only to the operators listed above and to the specification supplied. It measures how well "
                  "this specification and these checks detect these synthetic single faults; it is not a probability of detecting real defects, "
                  "and says nothing about faults outside the operator set (for example wrong component ratings). Targets (which pin, net or "
                  "part) are a seeded SAMPLE of the possible faults, not an exhaustive enumeration. Mutants are classified 'equivalent' "
                  "ONLY with positive structured evidence of a symmetric non-polar two-terminal part and no defeating evidence: an explicit "
                  "symmetric: true in the spec, or ALL of a stock symbol (Device:R, Device:C, Device:L, Device:FerriteBead and their "
                  "_Small/_US variants), a stock KiCad library URI, a matching libpart with two unnamed passive pins, and every "
                  "metadata copy the reader collects from the netlist, libpart, board and spec records (some accepted records are not "
                  "consulted; see docs/LIMITATIONS.md) consistent with the stock non-polar "
                  "evidence (identical descriptions in the family's stock vocabulary, stock keywords and footprint filters, "
                  "identical footprints in that family's stock non-polar footprint allow-list; copies that disagree are genuine). "
                  "Free text (values and every description, keyword, filter, datasheet, field and property copy, footprint and "
                  "symbol names, board descr/tags, spec value/footprint) can only defeat equivalence: any polarity word in it, after splitting on separators and "
                  "camelCase, makes the swap genuine, as do polarity pin labels, non-passive pin types, spec polarized/symmetric "
                  "flags, and a change to anything an enabled check compares (such as net names when --compare-net-names is on). "
                  "Everything unrecognised (custom footprints, unknown descriptions, project-local libraries, unknown symbols, "
                  "solar cells, diodes, polarised parts) is classified genuine. Equivalent mutants that the "
                  "pin-specific checks flag are false alarms, not detections. Mutants classified 'ignored' are out of scope: everything "
                  "the checks read, as configured, is unchanged (pins or parts excluded by ignore_pins / ignore_parts, net-name-only "
                  "changes when --compare-net-names is off, values or footprints not stated in the specification), so they cannot "
                  "be detected by construction; each is listed with its reason and left out of the score, and a large ignored "
                  "count means the specification or options leave that much unchecked. "
                  "A part_added mutant adds a part whose reference is chosen so that it does not match ignore_parts (it is "
                  "ignored if every free candidate reference matches, or if every candidate is already used and the fallback "
                  "reference matches; candidates outside ignore_parts that are already used are skipped); it is detected by that new reference alone (extra_part), and "
                  "its bridging connection is not examined.")


def no_score_message(summary: dict) -> str:
    """Why there is no mutation score (no genuine mutant), consistent with the summary counts. Used by the text report
    and by the CLI's --fail-under error, so both say the same."""
    n = summary["all_total"]
    if n == 0:
        return "no mutants were generated"
    parts = [f"{len(summary[k])} {k}" for k in ("equivalent", "ignored", "invalid") if summary.get(k)]
    return (f"{n} mutant{'s' if n != 1 else ''} generated, none genuine ({', '.join(parts)}); "
            f"there is no genuine mutant to score")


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
    lines.append(f"  {'operator':26s}{'genuine':>8s}{'detected':>10s}{'undetected':>12s}{'equivalent':>12s}{'invalid':>9s}{'ignored':>9s}")
    for op, v in s["per_operator"].items():
        lines.append(f"  {op:26s}{v['total']:8d}{v['detected']:10d}{v['total'] - v['detected']:12d}{v['equivalent']:12d}"
                     f"{v['invalid']:9d}{v.get('ignored', 0):9d}")
    if s["score"] is None:
        lines.append(f"Mutation score (genuine mutants only): n/a: {no_score_message(s)}")
    else:
        lines.append(f"Mutation score (genuine mutants only): {s['detected']}/{s['total']} detected ({100 * s['score']:.1f}%)")
    lines.append(f"Not in the score: {len(s['equivalent'])} equivalent, {len(s.get('ignored', []))} ignored and {len(s['invalid'])} invalid mutant(s); "
                 f"all mutants generated: {s['all_total']} ({s['all_detected']} flagged by the checks)")
    if s["trivially_detected"]:
        lines.append(f"Of the genuine detections, {len(s['trivially_detected'])} are part_added mutants, detected by the new reference alone "
                     f"({', '.join(s['trivially_detected'])})")
    if s["equivalent_not_flagged"]:
        lines.append("Equivalent mutants, not flagged (electrically identical, no check reports them; not in the score):")
        for m in s["equivalent_not_flagged"]:
            lines.append(f"  {m['id']}: {m['description']}  [{m['reason']}]")
    if s["equivalent_flagged"]:
        lines.append("Equivalent mutants, but flagged by pin-specific checks (false alarms of a pin-specific specification, NOT detections; not in the score):")
        for m in s["equivalent_flagged"]:
            lines.append(f"  {m['id']}: {m['description']}  [{m['reason']}]")
    if s.get("ignored"):
        lines.append("Ignored mutants (out of scope: nothing any enabled check reads is changed, see each reason; "
                     "undetectable by construction; not in the score):")
        for m in s["ignored"]:
            lines.append(f"  {m['id']}: {m['description']}  [{m['reason']}]")
    if s["invalid"]:
        lines.append("Invalid mutants (excluded from the score; did not produce the stated single fault):")
        for m in s["invalid"]:
            applied = m.get("applied", bool(m.get("detected")))
            if not applied:
                state = "not applied (model unchanged), not evaluated"
            elif m.get("detected"):
                kinds = ", ".join(m.get("finding_kinds") or ())
                state = f"applied and evaluated, flagged ({kinds})" if kinds else "applied and evaluated, flagged"
            else:
                state = "applied and evaluated, not flagged"
            lines.append(f"  {m['id']}: {m['description']}  [{state}; {m['reason']}]")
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
