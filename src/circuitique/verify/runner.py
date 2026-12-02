"""Run the engines of a project and combine their answers without losing the difference between them."""
from __future__ import annotations

import json
import tempfile
import threading
import time

from .. import __version__
from ..model import LoadError
from ..netlist import load_netlist
from ..pcb import load_pcb
from ..provenance import utc_now
from .engines.base import Context, not_verified
from .evidence import code_digest, make_evidence, report_digest, snapshot
from .model import EngineResult, Gap, RequirementResult, Status, Validity, Verdict, plain
from .project import Project
from .registry import all_engines, engines_by_kind
from .spice import contract

REPORT_FORMAT = 1
SETTLES = {"mfg.placement_position": "placement", "mfg.bom_consistency": "bom"}

# Requirement kinds that establish that a derived file still matches its source. When one FAILS, passes that rest on the
# derived file describe something other than the current design, so they are withdrawn.
CURRENCY = {"artifact.netlist_current": "netlist", "artifact.bom_current": "bom", "artifact.placement_current": "placement",
            "artifact.fabrication_current": "gerbers"}
# Engines whose verdicts rest on a simulation of the netlist, and KiCad findings that show the board's copper joining two nets.
SIMULATED = ("ngspice", "statistics")
SHORTS = ("drc.shorting_items", "drc.tracks_crossing")


def _load_design(ctx: Context) -> None:
    for role, load in (("netlist", load_netlist), ("board", load_pcb)):
        path = ctx.project.artifact(role)
        if not path:
            continue
        try:
            value = load(path)
        except (LoadError, RecursionError) as e:
            ctx.load_errors[role] = f"{role}: {e}"
            continue
        if role == "netlist":
            ctx.design = value
        else:
            ctx.board = value


def _enforce(results, engine: str, requirements, engine_status: Status) -> list:
    """The rules no engine may break. A PASS needs a completed run and valid evidence; every requirement gets exactly one
    answer. Anything else is downgraded, with the reason stated."""
    by_id: dict = {}
    for r in results:
        by_id.setdefault(r.requirement, []).append(r)
    out = []
    for req in requirements:
        got = by_id.get(req.id, [])
        if not got:
            out += not_verified([req], engine, engine_status, "the engine returned no result for this requirement")
            continue
        if len(got) > 1:
            out.append(RequirementResult(req.id, Verdict.INDETERMINATE, "the engine returned more than one result", engine,
                                         Validity.NONE, engine_status))
            continue
        r = got[0]
        if not isinstance(r.verdict, Verdict) or not isinstance(r.status, Status) or not isinstance(r.validity, Validity):
            out += not_verified([req], engine, engine_status, "the engine returned a malformed result")
            continue
        r.engine = engine
        if r.verdict in (Verdict.PASS, Verdict.NOT_APPLICABLE):
            if r.status is not Status.COMPLETED or engine_status is not Status.COMPLETED:
                r.verdict, r.reason = Verdict.NOT_VERIFIED, f"downgraded from {r.verdict.value}: execution status {r.status.value}, engine {engine_status.value}. {r.reason}"
            elif r.verdict is Verdict.PASS and r.validity is not Validity.VALID:
                r.verdict, r.reason = Verdict.NOT_VERIFIED, f"downgraded from pass: evidence is {r.validity.value}. {r.reason}"
        out.append(r)
    return out


def _withdraw_stale(project: Project, results: dict, engine_inputs: dict) -> tuple:
    """Withdraw passes that rest on a derived artifact shown not to be current. Returns warnings, and the roles whose
    agreement with their source nothing established."""
    kinds = {r.id: r.kind for r in project.intent.requirements}
    params = {r.id: r.params for r in project.intent.requirements}
    failed, proven = set(), set()
    for rid, kind in kinds.items():
        # comparing the file's content with its source establishes the same thing
        if kind in SETTLES and results[rid].verdict is Verdict.PASS and not ({"parts", "compare"} & set(params[rid])):
            proven.add(SETTLES[kind])
        role = CURRENCY.get(kind)
        if kind == "artifact.placement_current":
            role = params[rid].get("role", role)
        if role:
            (failed if results[rid].verdict is Verdict.FAIL else proven if results[rid].verdict is Verdict.PASS else set()).add(role)
    used = set()
    if "gerbers" in failed:
        failed |= {"drill", "ipc356"}      # one fabrication set, exported together
    for rid, r in results.items():
        if kinds[rid] in CURRENCY:
            continue
        read = set(r.scope.get("inputs") or engine_inputs.get(r.engine, ()))
        used |= read
        bad = sorted(read & failed)
        if bad and r.verdict is Verdict.PASS:
            r.verdict, r.validity = Verdict.NOT_VERIFIED, Validity.STALE
            r.reason = f"withdrawn: the {', '.join(bad)} file does not match its current source. {r.reason}"
    warn, open_ = [], []
    for role in sorted(used & set(CURRENCY.values())):
        source = {"netlist": "schematic", "bom": "schematic", "placement": "board", "gerbers": "board"}[role]
        if role in failed:
            warn.append(f"the {role} file does not match the {source}; passes that rest on it were withdrawn")
        elif source not in project.artifacts:
            warn.append(f"the project names no {source}, so the {role} file was taken as it is")
        elif role not in proven:
            warn.append(f"nothing established that the {role} file was exported from the current {source}")
            open_.append(role)
    return warn, open_


def _board_scope(project: Project, results: dict, findings) -> tuple:
    """A simulation is evidence about the netlist it simulated. Where the project names a board, a simulated pass holds for the board only
    if its copper implements that netlist: every connection routed (drc.connected), no copper joining two nets (KiCad's DRC), the pads
    on the schematic's nets (drc.parity or structure.board). Where a check shows the copper differs, simulated passes are withdrawn:
    the design that was simulated is not the board. A failure stays: the schematic is part of the design. Where nothing shows it either
    way, each simulated result keeps its verdict as one about the netlist and says so (``evaluation['board']``), and the run is
    incomplete. Returns (warnings, whether nothing established that the copper implements the netlist)."""
    sims = [rid for rid, r in results.items() if r.engine in SIMULATED and r.verdict in (Verdict.PASS, Verdict.FAIL, Verdict.INDETERMINATE)]
    if not sims:
        return [], False

    def mark(state: str, detail: str) -> None:
        for rid in sims:
            if results[rid].evaluation:
                results[rid].evaluation["board"] = {"state": state, "detail": detail}

    if "board" not in project.artifacts:
        mark("not_applicable", "the project names no board; the result is about the netlist")
        return [], False
    kinds = {r.id: r.kind for r in project.intent.requirements}
    differ, have = [], set()
    for rid, kind in kinds.items():
        r = results[rid]
        if kind in ("drc.connected", "drc.parity", "structure.board", "drc.clean") and r.status is Status.COMPLETED:
            have.add((kind, r.verdict))
        if kind in ("drc.connected", "drc.parity", "structure.board") and r.verdict is Verdict.FAIL:
            differ.append(f"{rid} failed: {r.reason}")
    short = next((f for f in findings if f.engine == "kicad" and f.kind in SHORTS and f.severity != "info"), None)
    if short is not None:
        differ.append(f"KiCad's DRC: {short.message}")
    if differ:
        gap = Gap("model", f"the board's copper does not implement the simulated netlist ({differ[0][:300]})",
                  "correct the board (or the schematic) so that its copper implements the netlist, and run again", "pass")
        for rid in sims:
            r = results[rid]
            if r.verdict is Verdict.PASS:
                r.verdict = Verdict.INDETERMINATE
                r.reason = f"withdrawn: {gap.fact}; the pass is about the schematic's netlist, not the board. {r.reason}"
                r.evaluation = contract.withdraw(r.evaluation, gap)
        mark("differs", gap.fact)
        return [f"the board's copper does not implement the simulated netlist ({differ[0][:200]}); simulated passes were withdrawn"], False
    proven = ("drc.connected", Verdict.PASS) in have and bool({("drc.parity", Verdict.PASS), ("structure.board", Verdict.PASS)} & have) and \
        any(k == "drc.clean" for k, _ in have)
    if proven:
        mark("established", "drc.connected, drc.clean and drc.parity or structure.board show that the board's copper implements the simulated netlist")
        return [], False
    mark("not_established", "nothing in the project shows that the board's copper implements the simulated netlist (drc.connected, drc.clean and "
                            "drc.parity or structure.board do); the result is about the netlist, and the run is incomplete")
    return ["nothing established that the board's copper implements the simulated netlist (drc.connected, drc.clean and drc.parity or structure.board "
            "requirements do); simulated results are about the netlist"], True


def _uncovered(project: Project, findings) -> list:
    """Errors found by the structural engine, which always runs, when no requirement asks for that comparison."""
    kinds = {r.kind for r in project.intent.requirements}
    board = ("pad_", "board_")
    return [f for f in findings if f.engine == "structural" and f.severity == "error"
            and ("structure.board" if f.kind.startswith(board) else "structure.netlist") not in kinds]


def outcome(results) -> str:
    """``fail`` if any requirement fails; ``pass`` only if there is at least one and all applicable ones pass; otherwise
    ``incomplete``."""
    verdicts = [r.verdict for r in results]
    if Verdict.FAIL in verdicts:
        return "fail"
    applicable = [v for v in verdicts if v is not Verdict.NOT_APPLICABLE]
    if applicable and all(v is Verdict.PASS for v in applicable):
        return "pass"
    return "incomplete"


def run_project(project: Project, *, engines=None, only=None, timeout: float = 60.0, cancel: threading.Event | None = None,
                progress=None, workdir: str | None = None) -> dict:
    """Run every engine that has requirements (or that ``only`` names) and return the report as plain data.

    ``only`` is a collection of engine names; requirements of engines left out are reported as not run, never dropped.
    Scratch files go below ``workdir`` if given, else below the system's temporary directory."""
    engines = all_engines() if engines is None else engines
    table = engines_by_kind(engines)
    t0 = time.monotonic()
    started = utc_now()
    say = progress or (lambda **k: None)
    snap = snapshot(project)
    for k, h in project.loaded.items():
        if snap[k] != h:
            raise LoadError(f"the {k} file changed after it was read; load the project again")
    missing = [r for r, h in snap["artifacts"].items() if h is None]
    caps, eng_out, all_results, findings = {}, [], {}, []
    assigned: dict = {}
    for req in project.intent.requirements:
        e = table.get(req.kind)
        if e is None:
            all_results[req.id] = RequirementResult(req.id, Verdict.NOT_VERIFIED, f"no engine evaluates requirement kind {req.kind!r}")
        else:
            assigned.setdefault(e.name, []).append(req)
    with tempfile.TemporaryDirectory(prefix="circuitique-", dir=workdir) as work:
        ctx = Context(project, workdir=work, timeout=timeout, cancel=cancel or threading.Event())
        _load_design(ctx)
        for e in engines:
            reqs = assigned.get(e.name, [])
            enabled = project.engines.get(e.name, {}).get("enabled", True)
            cap = e.probe(project)
            caps[e.name] = cap
            if only is not None and e.name not in only:
                res = EngineResult(e.name, Status.NOT_RUN, "not selected for this run", cap.version)
            elif enabled is not True and str(enabled).lower() != "true":
                res = EngineResult(e.name, Status.NOT_RUN, "disabled in the project file", cap.version)
            elif ctx.cancel.is_set():
                res = EngineResult(e.name, Status.CANCELLED, "the run was cancelled", cap.version)
            elif not cap.available:
                res = EngineResult(e.name, Status.UNAVAILABLE, cap.detail or "not available", cap.version)
            else:
                problems = e.validate(project)
                if problems:
                    res = EngineResult(e.name, Status.UNSUPPORTED, "; ".join(problems[:5]), cap.version)
                elif not reqs and not getattr(e, "runs_without_requirements", False) and e.name != "structural":
                    res = EngineResult(e.name, Status.NOT_RUN, "no requirement uses this engine", cap.version)
                else:
                    say(engine=e.name, state="running", requirements=len(reqs))
                    t1 = time.monotonic()
                    try:
                        res = e.run(ctx, reqs)
                    except LoadError as err:
                        res = EngineResult(e.name, Status.UNSUPPORTED, str(err), cap.version)
                    except Exception as err:  # an engine bug must not become a pass, or hide the other engines
                        res = EngineResult(e.name, Status.FAILED, f"internal error: {type(err).__name__}: {err}", cap.version)
                    res.runtime_s = res.runtime_s or time.monotonic() - t1
            if res.status is not Status.COMPLETED and not res.results:
                res.results = not_verified(reqs, e.name, res.status, res.message or res.status.value)
            res.results = _enforce(res.results, e.name, reqs, res.status)
            res.evidence = make_evidence(res, cap, snap, project)
            eng_out.append(res)
            for r in res.results:
                all_results[r.requirement] = r
            findings += res.findings
            say(engine=e.name, state="done", status=res.status.value)
        load_errors = dict(ctx.load_errors)
    after = snapshot(project)
    changed = sorted(k for k in snap["artifacts"] if snap["artifacts"][k] != after["artifacts"].get(k))
    changed += sorted(k for k in snap["rules"] if snap["rules"][k] != after["rules"].get(k))
    if snap["intent"] != after["intent"] or snap["project"] != after["project"]:
        changed.append("intent or project file")
    ordered = [all_results[r.id] for r in project.intent.requirements]
    if changed:
        for r in ordered:
            if r.verdict in (Verdict.PASS, Verdict.FAIL):
                r.verdict, r.validity = Verdict.NOT_VERIFIED, Validity.STALE
                r.reason = f"files changed while the run was in progress ({', '.join(changed)}). {r.reason}"
    lineage_warnings, unproven = _withdraw_stale(project, all_results, {x.engine: x.inputs for x in eng_out})
    board_warnings, unrouted = _board_scope(project, all_results, findings)
    lineage_warnings += board_warnings
    unproven = [*unproven, *(["board"] if unrouted else [])]
    result = outcome(ordered)
    notes = [f"finding without a requirement that covers it: {f.message}" for f in _uncovered(project, findings)]
    if result == "pass" and (unproven or notes):
        result = "incomplete"      # every stated requirement passes, but not about files shown to be current, or not about everything found
    counts = {v.value: sum(1 for r in ordered if r.verdict is v) for v in Verdict}
    report = {
        "format": REPORT_FORMAT, "tool": "circuitique", "version": __version__, "code": code_digest(),
        "project": {"name": project.name, "title": project.intent.title, "source": project.intent.source},
        "started_utc": started, "runtime_s": round(time.monotonic() - t0, 3),
        "outcome": result, "counts": counts, "notes": notes[:20],
        "snapshot": snap, "missing_artifacts": missing, "load_errors": load_errors, "changed_during_run": changed,
        "lineage_warnings": lineage_warnings,
        "requirements": [{**plain(r), **_result(all_results[r.id])} for r in project.intent.requirements],
        "engines": [{"engine": x.engine, "origin": caps[x.engine].origin, "status": x.status.value, "message": x.message,
                     "version": x.version or caps[x.engine].version, "kinds": list(caps[x.engine].kinds),
                     "requirements": len(x.results), "findings": len(x.findings), "runtime_s": round(x.runtime_s, 3),
                     "evidence": plain(x.evidence)} for x in eng_out],
        "findings": [plain(f) for f in findings],
        "measurements": _measurements(eng_out, all_results),
        "waveforms": {k: plain(v) for x in eng_out for k, v in x.waveforms.items()},
    }
    report = json.loads(json.dumps(report))      # what is digested is exactly what will be read back
    # advice from the gaps of this run and the project file (recommend.py); the digest covers verdicts and evidence, not this
    from .recommend import attach
    attach(report, project)
    report["digest"] = report_digest(report)
    return report


def _measurements(eng_out, results: dict) -> list:
    """Every number of the run, with the requirement it belongs to and whether that one has a verdict (pass or fail): a number of a
    requirement without one is simulation output, not a verified result."""
    whose = {id(m): r for r in results.values() for m in r.measurements}
    out = []
    for x in eng_out:
        for m in x.measurements:
            r = whose.get(id(m)) or next((q for q in results.values() if m in q.measurements), None)
            out.append({**plain(m), "requirement": r.requirement if r else None, "verdict": r.verdict.value if r else None,
                        "verified": r.verdict in (Verdict.PASS, Verdict.FAIL) if r else None})
    return out


def _result(r: RequirementResult) -> dict:
    d = plain(r)
    d.pop("requirement")
    return d
