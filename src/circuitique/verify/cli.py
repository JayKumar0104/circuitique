"""Command-line front end of the verification layer: verify, engines, status."""
from __future__ import annotations

import json
import os
import threading

from ..model import LoadError, decode_input, read_input
from ..report import write_json
from .engines.base import Signals
from .evidence import assess, code_digest, recompute_id, report_digest, snapshot
from .project import load_project
from .quantity import show
from .registry import all_engines
from .runner import run_project

EXIT_OK, EXIT_FAIL, EXIT_ERR, EXIT_INCOMPLETE = 0, 1, 2, 3
_MARK = {"pass": "PASS", "fail": "FAIL", "not_verified": "NOT VERIFIED", "indeterminate": "INDETERMINATE", "not_applicable": "N/A"}


_LAYER = {"execution": "execution", "measurement": "measurement", "model": "model applicability", "scenario": "scenario validity", "limits": "limits"}


def _limits_text(limits: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in limits.items())


def _basis(ev: dict) -> str:
    """The five layers of a simulated result in one line (see spice.contract)."""
    words = []
    for key in ("execution", "measurement", "model", "scenario", "limits"):
        st = str((ev.get(key) or {}).get("state", "")).replace("_", " ")
        words.append(f"{_LAYER[key]} {st.upper() if st == 'not established' else st}")
    board = (ev.get("board") or {}).get("state")
    if board:
        words.append(f"board {board.replace('_', ' ').upper() if board in ('not_established', 'differs') else board.replace('_', ' ')}")
    return "; ".join(words)


def report_text(rep: dict) -> str:
    """Plain-text report."""
    lines = [f"Circuitique {rep['version']}: {rep['project']['name']}", ""]
    for e in rep["engines"]:
        lines.append(f"  engine {e['engine']:<14} {e['status']:<12} {e['version'] or '-'}" + (f"  {e['message']}" if e["message"] else ""))
    lines.append("")
    times: dict = {}
    for r in rep["requirements"]:
        for c in r["caveats"]:
            times[c] = times.get(c, 0) + 1
    common = [c for c, n in times.items() if n >= 3]     # printed once below instead of under every requirement
    for r in rep["requirements"]:
        lines.append(f"  [{_MARK[r['verdict']]}] {r['id']} ({r['kind']}): {r['reason']}")
        if r["text"]:
            lines.append(f"        {r['text']}")
        ev = r.get("evaluation") or {}
        bare = ev and r["verdict"] not in ("pass", "fail") and r["measurements"]
        if bare:
            lines.append("        simulation output, not a verified result:")
        for m in r["measurements"]:
            lines.append(f"        {'  ' if bare else ''}{m['name']} = {show(m['value'], m['unit'])}" + (f"  ({m['detail']})" if m["detail"] else ""))
        if r["limits"]:
            lines.append(f"        limits: {_limits_text(r['limits'])}")
        if ev:
            lines.append(f"        basis: {_basis(ev)}")
            for key in ("model", "scenario"):
                for g in (ev.get(key) or {}).get("missing", []):
                    lines.append(f"        missing ({_LAYER[key]}, withholds {g['withholds']}): {g['fact']}" + (f"; to establish it: {g['how']}" if g.get("how") else ""))
        for c in r["caveats"]:
            if c not in common:
                lines.append(f"        note: {c}")
    if common:
        lines += ["", "  Notes that apply to several requirements:"] + [f"    - {c} ({times[c]} requirements)" for c in common]
    if rep["findings"]:
        lines += ["", f"  {len(rep['findings'])} finding(s):"]
        lines += [f"    {f['engine']}: [{f['kind']}] {f['message']}" for f in rep["findings"][:40]]
        if len(rep["findings"]) > 40:
            lines.append(f"    ... {len(rep['findings']) - 40} more in the JSON report")
    for n in rep.get("notes", []):
        lines.append(f"  warning: {n}")
    for w in rep["lineage_warnings"]:
        lines.append(f"  warning: {w}")
    for role in rep["missing_artifacts"]:
        lines.append(f"  warning: the {role} file named by the project does not exist")
    if "recommendations" in rep:
        lines.append(_advice_line(rep["recommendations"]))
    c = rep["counts"]
    lines += ["", f"Result: {rep['outcome'].upper()} ({c['pass']} pass, {c['fail']} fail, {c['not_verified']} not verified, "
              f"{c['indeterminate']} indeterminate, {c['not_applicable']} not applicable)"]
    lines.append("A pass covers the stated requirements in the stated scenarios only.")
    return "\n".join(lines)


def _advice_line(recs: list) -> str:
    """One line on the recommendations of a verify report (recommend.py)."""
    if not recs:
        return "  recommendations: none from this run's gaps or the project file"
    obs = sum(1 for r in recs if r.get("basis") == "observed")
    return (f"  recommendations: {obs} observed in this run, {len(recs) - obs} general from the project file; each with its template in the "
            "JSON and HTML reports, or from `circuitique recommend` on the JSON report")


def _guard_outputs(project, outputs) -> None:
    from ..cli import _refuse_output_over_input
    inputs = [p for p in [project.path, project.intent_path, *project.artifacts.values()] if p and os.path.exists(p)]
    _refuse_output_over_input([o for o in outputs if o], inputs)
    given = [os.path.realpath(o) for o in outputs if o]
    if len(set(given)) != len(given):
        raise LoadError("two outputs have the same path")
    for o in outputs:
        # a link in a project from somebody else may lead anywhere; /dev/stdout is one too, and meant
        if o and not os.path.abspath(o).startswith("/dev/") and (os.path.islink(o) or (os.path.isfile(o) and os.stat(o).st_nlink != 1)):
            raise LoadError(f"refusing to write through {o}: it is a link")
        if o and os.path.exists(o) and not previous_output(o):
            raise LoadError(f"refusing to overwrite {o}: it exists and is not a report written by Circuitique")


def previous_output(path: str) -> bool:
    """Whether an existing file is (or is plainly) an earlier Circuitique report, so it may be written over."""
    if not os.path.isfile(path):
        return False
    data = read_input(path)
    if not data:
        return True
    if data[:64].lstrip().lower().startswith(b"<!doctype html"):
        return b"Verification report" in data[:200000] and b"Circuitique" in data[:400000]
    try:
        d = json.loads(data)
    except ValueError:
        return False
    return isinstance(d, dict) and (d.get("tool") == "circuitique" and "requirements" in d or d.get("kind") == "coverage")


def cmd_verify(args) -> int:
    from ..cli import _write_line
    project = load_project(args.project)
    _guard_outputs(project, [args.json, args.html])
    cancel = threading.Event()
    with Signals(cancel):
        rep = run_project(project, only=set(args.engine) if args.engine else None, timeout=args.timeout, cancel=cancel)
    _write_line(report_text(rep))
    if args.json:
        write_json(args.json, rep)
    if args.html:
        from .html_report import render
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(render(rep))
    return {"pass": EXIT_OK, "fail": EXIT_FAIL}.get(rep["outcome"], EXIT_INCOMPLETE)


def cmd_engines(args) -> int:
    from ..cli import _write_line
    caps = [e.probe(None) for e in all_engines()]
    if args.json:
        _write_line(json.dumps([c.__dict__ | {"kinds": list(c.kinds)} for c in caps], indent=2))
        return EXIT_OK
    for c in caps:
        _write_line(f"{c.engine:<14} {'available' if c.available else 'unavailable':<12} {c.version or '-':<10} {c.origin:<12} {c.detail}")
        _write_line(f"{'':<14} kinds: {', '.join(c.kinds) or '-'}")
    return EXIT_OK


def load_report(path: str) -> dict:
    try:
        rep = json.loads(decode_input(read_input(path), path, "report"))
    except ValueError as e:
        raise LoadError(f"report {path}: invalid JSON: {e}") from e
    if not isinstance(rep, dict) or rep.get("tool") != "circuitique" or "requirements" not in rep or "engines" not in rep:
        raise LoadError(f"report {path}: not a Circuitique verification report")
    if report_digest(rep) != rep.get("digest"):
        raise LoadError(f"report {path}: its contents do not match its digest; it was edited or damaged, so it proves nothing")
    return rep


def status_of(project, rep: dict) -> list:
    """Per engine: whether its recorded evidence still holds, why not, and the requirements that need a new run."""
    caps = {e.name: e.probe(project) for e in all_engines()}
    snap, code, out = snapshot(project), code_digest(), []
    for e in rep["engines"]:
        ev = e.get("evidence") or {}
        reqs = [r["id"] for r in rep["requirements"] if r.get("engine") == e["engine"]]
        cap = caps.get(e["engine"])
        validity, why = assess(project, ev, cap.version if cap else None, snap, code, cap)
        if recompute_id(ev) != ev.get("id"):
            validity, why = type(validity).STALE, ["the evidence record does not match its own identity", *why]
        out.append({"engine": e["engine"], "status": e["status"], "validity": validity.value, "reasons": why, "requirements": reqs})
    nobody = [r["id"] for r in rep["requirements"] if not r.get("engine")]
    if nobody:
        out.append({"engine": "-", "status": "not_run", "validity": "none", "reasons": ["no engine evaluated it"], "requirements": nobody})
    known = {r["id"] for r in rep["requirements"]}
    new = [r.id for r in project.intent.requirements if r.id not in known]
    if new:
        out.append({"engine": "-", "status": "not_run", "validity": "none", "reasons": ["requirement added since the report"], "requirements": new})
    return out


def cmd_status(args) -> int:
    from ..cli import _write_line
    rows = status_of(load_project(args.project), load_report(args.report))
    rerun = 0
    for r in rows:
        if not r["requirements"]:
            continue
        ok = r["validity"] == "valid" and r["status"] == "completed"
        rerun += 0 if ok else len(r["requirements"])
        _write_line(f"{r['engine']:<14} {r['validity']:<6} run {r['status']:<11} {len(r['requirements'])} requirement(s)"
                    + (f": {'; '.join(r['reasons'])}" if r["reasons"] else ""))
        if not ok:
            _write_line(f"{'':<14} run again: {', '.join(r['requirements'])}")
    _write_line(f"{rerun} requirement(s) need a new run." if rerun else "All evidence still describes the current files.")
    return EXIT_FAIL if rerun else EXIT_OK


def _seconds(text: str) -> float:
    import argparse
    try:
        v = float(text)
    except ValueError:
        v = 0.0
    if not 0 < v <= 86400:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of seconds between 0 and 86400")
    return v


def add_commands(sub) -> None:
    v = sub.add_parser("verify", help="check a project against its independently written requirements with every available engine")
    v.add_argument("project", help="project YAML (names the design files and the intent file)")
    v.add_argument("--engine", action="append", metavar="NAME", help="run only this engine (repeatable)")
    v.add_argument("--timeout", type=_seconds, default=60.0, metavar="S", help="limit per external process in seconds (default 60)")
    v.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    v.add_argument("--html", metavar="OUT", help="write a standalone HTML report to OUT")
    v.set_defaults(func=cmd_verify)
    e = sub.add_parser("engines", help="list verification engines and what they can evaluate here")
    e.add_argument("--json", action="store_true", help="print JSON")
    e.set_defaults(func=cmd_engines)
    s = sub.add_parser("status", help="say whether a report's evidence still describes the current files")
    s.add_argument("project")
    s.add_argument("report")
    s.set_defaults(func=cmd_status)
    from .recommend import add_recommend_command
    add_recommend_command(sub)
