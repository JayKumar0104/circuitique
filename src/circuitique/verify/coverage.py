"""Which checks notice which defects: run the verification on mutants of the project and analyse the answers.

Columns are checks, not engines. Whether a check is in scope of a mutant is decided before its answer is looked at: it is iff
its declared aspects and the mutation's have one in common and one of its passing requirements reads a file that the mutation
changed. The denominator of a check is the number of mutants in scope, whatever it answered. A cell says what it did:

- ``detected``       in scope, and a requirement of the check went from pass to fail;
- ``noted``          in scope; no verdict changed, but there are new findings;
- ``withheld``       in scope; a pass became not verified / indeterminate: the check refuses to vouch but diagnoses nothing.
                     Never counted as detected;
- ``missed``         in scope, and it still passes;
- ``error``          the run itself failed or ran out of time (in scope or not);
- ``detected_outside``  a requirement failed although the check was not in scope; shown and counted apart, never in a ratio;
- ``out_of_scope``   the declared aspects have none in common with the mutation's; ``blind``: they do, but no file the check
                     reads was changed;
- ``not_evaluated``  the project states no requirement for the check, none passes on the unmutated project, or all of them read
                     files that are left out of this mutant (a board that would have to be laid out again);
- ``unavailable``    the tool is missing.

On controls a failing requirement is a ``false_alarm`` and an unchanged verdict is ``quiet``. If a requirement that a derived
file is current (``artifact.*``) fails on a mutant whose derived files were all exported again, the mutant is invalid. Everything
is a count over the mutants that were executed; nothing is extrapolated to defects that were not.

Exit code of the command: 0 when every stated requirement passes on the unmutated project (or does not apply to it), so all of
them were evaluated; 3 when some do not, when nothing passes, when no mutant could be executed, or when the campaign was
cancelled; 1 when files of the project changed meanwhile; 2 when the campaign could not be started.

A selection (``--select``, ``--target``, see selection.py) makes only the mutants it matches; its counts are about those
mutants alone. ``--engine`` runs only the engines named: the requirements of the others are not evaluated, neither credited
nor charged, and listed apart from those that do not pass; since they were not evaluated, the exit code is 3.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy as _copy
from dataclasses import dataclass, replace
import hashlib
import json
import os
import stat
import pickle
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

from ..model import LoadError
from . import kicad_cli, mutators
from .engines.base import Context, Engine, Signals, find_executable
from .evidence import assess
from .model import Capability, EngineResult, Status
from .mutators import BOARD_ROLES, CATEGORIES, Bench, Copy, Interrupted, Invalid, Mutation, Unavailable, tree_hashes
from .project import ROLES, Project, hash_artifact, hash_path, load_project
from .registry import all_engines, engines_by_kind
from .runner import _load_design, run_project
from .selection import CONFIRMED, KEYS, Selection, SelectionError
from .selection import build as build_selection

FORMAT = 2
OUTCOMES = ("detected", "noted", "withheld", "missed", "error", "detected_outside", "out_of_scope", "blind", "not_evaluated", "unavailable")
DEFECTS = ("design", "inconsistency")


@dataclass(frozen=True)
class Column:
    """A check. ``aspects`` says what it examines, ``roles`` what it reads (used when a result does not say itself), ``tools``
    which external program it rests on."""

    key: str
    title: str
    kinds: tuple          # requirement kinds; a trailing "*" matches any ending
    aspects: tuple
    roles: tuple
    tools: tuple = ()
    findings: tuple = ()  # prefixes of the finding kinds that belong to it, when they differ from its requirement kinds


# The aspects are what the check looks at in the files it reads, also where it can only notice a disagreement between them:
# such a check is in scope of a defect that is the same in every file, and is expected to miss it.
COLUMNS = (
    Column("structural_netlist", "structural netlist", ("structure.netlist",), ("value", "connectivity", "footprint", "population"),
           ("spec", "netlist")),
    Column("structural_board", "structural board", ("structure.board",), ("connectivity", "footprint"), ("spec", "netlist", "board")),
    Column("erc", "ERC", ("erc.*",), ("connectivity", "footprint"), ("schematic",), ("kicad-cli",)),
    # parity compares values, fields, footprints, nets and the do-not-populate mark; the rules look at copper and courtyards
    Column("drc", "DRC", ("drc.*",), ("connectivity", "geometry", "footprint", "layout", "value", "population", "position", "orientation", "rating"),
           ("board", "schematic"), ("kicad-cli",), ("drc.*", "unconnected.*", "parity.*")),
    Column("currency", "export currency", ("artifact.*",), ("freshness",), tuple(ROLES), ("kicad-cli",),
           ("netlist_stale", "bom_stale", "placement_stale", "fabrication_stale")),
    Column("deck", "deck cross-check", ("sim.deck_matches_kicad",), ("connectivity", "value", "population"), ("schematic", "netlist"), ("kicad-cli",)),
    Column("simulation", "simulation", ("sim.*",), ("value", "connectivity", "population", "orientation"), ("netlist",), ("ngspice",)),
    # a stress is computed from the circuit: values, connections and fitted parts count as much as the rating itself
    Column("ratings", "ratings", ("rating.*",), ("rating", "value", "connectivity", "population", "orientation"), ("netlist",), ("ngspice",)),
    Column("statistics", "statistics", ("stat.*", "fault.*"), ("value", "connectivity", "population", "orientation"), ("netlist",), ("ngspice",)),
    Column("bom", "BOM consistency", ("mfg.bom_consistency",), ("value", "footprint", "population"), ("bom", "netlist")),
    Column("bom_intent", "BOM intent", ("mfg.bom_intent",), ("value", "footprint", "population"), ("bom",)),
    Column("placement", "placement", ("mfg.placement*",), ("position", "orientation", "population", "value", "footprint"), ("placement", "board")),
    Column("mechanical", "mechanical", ("mfg.orientation", "mfg.edge", "mfg.board_size", "mfg.keepout"), ("position", "orientation", "geometry"), ("board",)),
    # net and pad attributes and the IPC-D-356 records carry nets; flashes carry pad positions and sizes
    Column("fabrication", "fabrication files", ("mfg.fab*",), ("files", "geometry", "connectivity", "position", "orientation", "footprint"),
           ("gerbers", "drill", "board", "ipc356", "netlist")),
)
GUARD = Column("evidence_guard", "evidence guard", (), ("intent", "evidence"), ())
# what each currency requirement compares (its result may say so itself)
KIND_ROLES = {"artifact.netlist_current": ("schematic", "netlist"), "artifact.bom_current": ("schematic", "bom"),
              "artifact.placement_current": ("board", "placement"), "artifact.fabrication_current": ("board", "gerbers", "drill")}


def _matches(kind: str, patterns) -> bool:
    return any(kind == p or (p.endswith("*") and kind.startswith(p[:-1])) for p in patterns)


def column_of(kind: str, columns=COLUMNS) -> Column:
    for c in columns:
        if _matches(kind, c.kinds):
            return c
    return Column(f"other:{kind}", kind, (kind,), (), ())     # undeclared: can detect, is never charged with a miss


class Deadline(threading.Event):
    """Set when the campaign is cancelled or the mutant's time is up."""

    def __init__(self, seconds: float, parent: threading.Event | None = None):
        super().__init__()
        self.end, self.parent = time.monotonic() + seconds, parent

    @property
    def expired(self) -> bool:
        return time.monotonic() > self.end

    def is_set(self) -> bool:
        return super().is_set() or self.expired or (self.parent is not None and self.parent.is_set())


# ---- running: unchanged engines are not executed twice

_COMPANION = re.compile(r"\.(kicad_sch|kicad_pro|kicad_dru|kicad_wks)\Z|(sym|fp)-lib-table\Z")


def roles_read(res: EngineResult) -> set:
    """Everything the engine says it read: in its own list or in the scope of any of its results."""
    return set(res.inputs).union(*((r.scope or {}).get("inputs") or () for r in res.results))


def input_key(project: Project, res: EngineResult) -> str | None:
    """Digest of every file the engine read according to its own baseline result, plus the KiCad files beside them. None if
    the result does not say what was read (then the engine is always executed)."""
    if res.status is not Status.COMPLETED or not res.inputs:
        return None
    items, dirs = [], set()
    for role in sorted(roles_read(res)):
        p = project.artifact(role)
        items.append((role, hash_artifact(role, p) if p else None))      # with the sub-sheets
        if p and role in ("schematic", "board", "project"):
            dirs.add(os.path.dirname(p))
    for d in sorted(dirs):
        items += [(f, hash_path(os.path.join(d, f))) for f in sorted(os.listdir(d)) if _COMPANION.search(f) and (
            not f.endswith(".kicad_sch") or "schematic" in roles_read(res))]
    for path in sorted(res.extra_inputs):
        items.append((path, hash_path(os.path.join(project.root, path))))
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


class Replay(Engine):
    """An engine that answers with its baseline result when every input is byte-identical to the baseline's."""

    def __init__(self, engine: Engine, baseline: "Replay | None" = None, *, force: bool = False, log: str | None = None, fresh_probe: bool = False):
        self.engine, self.baseline, self.force, self.log, self.fresh_probe = engine, baseline, force, log, fresh_probe
        self.name, self.kinds, self.origin = engine.name, engine.kinds, engine.origin
        self.runs_without_requirements = getattr(engine, "runs_without_requirements", False)
        self.result: EngineResult | None = None
        self.cap = None
        self.key: str | None = None
        self.replayed = False
        self.calls = 0

    def probe(self, project=None):
        if self.baseline is not None and not self.fresh_probe:
            return self.baseline.cap
        self.cap = self.engine.probe(project)
        return self.cap

    def validate(self, project):
        return self.engine.validate(project)

    def _calls(self) -> int:
        return os.path.getsize(self.log) if self.log and os.path.exists(self.log) else 0

    def run(self, ctx, requirements):
        base = self.baseline
        if base is not None and not self.force and base.result is not None and base.key is not None and input_key(ctx.project, base.result) == base.key:
            self.replayed = True
            res = _copy.deepcopy(base.result)
            res.runtime_s = 1e-9
            return res
        n = self._calls()
        res = self.engine.run(ctx, requirements)
        self.calls = self._calls() - n
        if base is None:
            self.result = _copy.deepcopy(res)
            self.key = input_key(ctx.project, res)
        return res


class Remote(Engine):
    """A registered engine run in a process of its own, so that a substituted tool and another temporary directory never show
    in this process (which may be a server, or may be running other mutants)."""

    def __init__(self, engine: Engine, env: dict, owned: str, timeout: float, cancel):
        self.engine, self.env, self.owned, self.timeout, self.cancel = engine, env, owned, timeout, cancel
        self.name, self.kinds, self.origin = engine.name, engine.kinds, engine.origin
        self.runs_without_requirements = getattr(engine, "runs_without_requirements", False)
        self.answer = None

    def _child(self, project: Project):
        if self.answer is None:
            out = os.path.join(self.owned, f"answer-{self.name}.pickle")
            args = json.dumps({"path": [os.path.abspath(x) for x in sys.path if x], "engine": self.name, "project": project.path, "timeout": self.timeout, "work": self.owned, "out": out})
            code = "import json, sys; a = json.loads(sys.stdin.read()); sys.path[:] = a['path']; from circuitique.verify.coverage import _serve; _serve(a)"
            try:
                p = subprocess.Popen([sys.executable, "-I", "-B", "-c", code], cwd=self.owned, env={**os.environ, **self.env, "TMPDIR": self.owned},
                                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
                p.stdin.write(args.encode())
                p.stdin.close()
            except OSError as e:
                raise Interrupted(f"the engine could not be started in a process of its own: {e}") from e
            while p.poll() is None:
                try:
                    p.wait(0.05)
                except subprocess.TimeoutExpired:
                    if self.cancel.is_set():
                        p.terminate()      # it cancels its engine, which ends its own programs
                        try:
                            p.wait(10)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait()
            try:
                with open(out, "rb") as fh:      # written by our own process into a directory made for it
                    self.answer = pickle.load(fh)
            except (OSError, EOFError, pickle.UnpicklingError) as e:
                raise Interrupted(f"the engine {self.name} in a process of its own gave no answer (exit code {p.returncode})") from e
        return self.answer

    def probe(self, project=None) -> Capability:
        return self._child(project)[0]

    def validate(self, project):
        return self.engine.validate(project)

    def run(self, ctx, requirements):
        _cap, res, problem = self._child(ctx.project)
        if problem:
            raise LoadError(problem)
        return res


def _serve(a: dict) -> None:
    """The other end of ``Remote``: run one engine on one project and write (capability, result, problem)."""
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    e = next(x for x in all_engines() if x.name == a["engine"])
    project = load_project(a["project"])
    cap, res, problem = e.probe(project), None, None
    reqs = [r for r in project.intent.requirements if r.kind in e.kinds]
    if cap.available:
        ctx = Context(project, workdir=tempfile.mkdtemp(prefix="engine-", dir=a["work"]), timeout=a["timeout"], cancel=stop)
        _load_design(ctx)
        try:
            res = e.run(ctx, reqs)
        except LoadError as err:
            problem = str(err)
    with open(a["out"] + ".part", "xb") as fh:
        pickle.dump((cap, res, problem), fh)
    os.replace(a["out"] + ".part", a["out"])


@dataclass
class Baseline:
    report: dict
    engines: dict            # name -> Replay
    columns: list            # Column, in order, only those with a requirement
    by_req: dict             # requirement id -> Column
    reqs: dict               # requirement id -> result dict
    engine_of: dict          # requirement id -> engine name
    skipped: frozenset = frozenset()     # engines this campaign does not run (--engine)

    def passing(self, col: Column) -> list:
        return [r for r, c in self.by_req.items() if c.key == col.key and self.reqs[r]["verdict"] == "pass"]


def finding_key(f: dict) -> str:
    return json.dumps([f["engine"], f["kind"], f["items"], f["message"] if not f["items"] else ""])


def _finding_columns(f: dict, base: Baseline) -> list:
    """Columns a finding belongs to: by the prefix of its kind, else the engine's column if it has only one. A finding that
    cannot be attributed counts for no column."""
    by_kind = [c.key for c in base.columns if _matches(f["kind"], (*c.kinds, *c.findings, *(k + ".*" for k in c.kinds if not k.endswith("*"))))][:1]
    own = sorted({base.by_req[r].key for r, e in base.engine_of.items() if e == f["engine"]})
    return by_kind or (own if len(own) == 1 else [])


def read_roles(col: Column, rid: str, base: Baseline) -> set:
    """What one requirement rests on, according to its result on the unmutated project, else by its kind or the column, as far
    as the engine read it."""
    stated = set((base.reqs[rid].get("scope") or {}).get("inputs") or ())
    if stated:
        return stated
    kind = base.reqs[rid]["kind"]
    roles = set(KIND_ROLES.get(kind) or col.roles)
    eng = base.engines.get(base.engine_of.get(rid))
    return roles & set(eng.result.inputs) if eng is not None and eng.result is not None and eng.result.inputs else roles


def scope_of(m: Mutation, col: Column, base: Baseline, changed, left_out: str = "") -> tuple:
    """(state, requirements, detail), decided from declarations and from the unmutated project alone. The state is ``in``, or the
    outcome of a cell that is not in scope."""
    rids = [r for r, c in base.by_req.items() if c.key == col.key]
    if not rids:
        return "not_evaluated", [], "the project states no requirement for this check"
    if base.skipped and all(base.engine_of.get(r) in base.skipped for r in rids):
        return "not_evaluated", [], "its engine is not run in this campaign"
    passing = base.passing(col)
    if not passing:
        if {base.reqs[r]["status"] for r in rids} == {"unavailable"}:
            return "unavailable", [], "the tool is not available"
        return "not_evaluated", [], "no requirement of this check passes on the unmutated project"
    read = {r: read_roles(col, r, base) for r in passing}
    if left_out:
        passing = [r for r in passing if not read[r] & set(BOARD_ROLES)]
        if not passing:
            return "not_evaluated", [], left_out
    if m.category.startswith("control"):
        return "control", passing, ""
    if m.tool is not None:
        return ("in" if m.tool in col.tools else "out_of_scope"), passing, ""
    if not set(m.aspects) & set(col.aspects):
        return "out_of_scope", passing, ""
    roles = set().union(*(read[r] for r in passing))
    if not roles & set(changed):
        return "blind", passing, f"reads {', '.join(sorted(roles)) or 'nothing declared'}"
    return "in", passing, ""


def judge(m: Mutation, col: Column, base: Baseline, rep: dict, changed, engines: dict, *, timed_out: bool = False, left_out: str = "") -> dict:
    """One cell of the matrix: the scope first, then the answer."""
    scope, passing, detail = scope_of(m, col, base, changed, left_out)
    if not passing:
        return {"outcome": scope, "in_scope": False, "detail": detail}
    inside = scope == "in"
    out = {"in_scope": inside}
    now = {r["id"]: r for r in rep["requirements"]}
    failed = [r for r in passing if r in now and now[r]["verdict"] == "fail"]
    if failed:
        o = "false_alarm" if scope == "control" else "detected" if inside else "detected_outside"
        return {**out, "outcome": o, "requirements": failed, "detail": now[failed[0]]["reason"][:200]}
    present = [r for r in passing if r in now]
    other = [r for r in present if now[r]["verdict"] != "pass"]
    if other:
        r0 = now[other[0]]
        reason = r0["reason"][:200]
        if timed_out or any(now[r]["status"] in ("timeout", "cancelled") for r in other) or "internal error" in reason:
            o = "error"
        elif r0["status"] == "unavailable" and m.tool is None:
            o = "unavailable"
        else:
            o = "withheld" if inside or scope == "control" else scope
        return {**out, "outcome": o, "requirements": other, "detail": reason if o != scope else f"a pass was withheld: {reason}"}
    if not present:
        return {"outcome": "not_evaluated", "in_scope": False, "detail": "its requirement is not in the mutated intent file"}
    old = {finding_key(f) for f in base.report["findings"]}
    failing_engines = {base.engine_of.get(r) for r, x in now.items() if x["verdict"] == "fail"}
    # an error that made another requirement of the same engine fail says nothing about this check
    new = [f for f in rep["findings"] if finding_key(f) not in old and col.key in _finding_columns(f, base)
           and (f["severity"] != "error" or f["engine"] not in failing_engines)]
    if new and (inside or scope == "control"):
        return {**out, "outcome": "noted", "detail": f"{len(new)} new finding(s), first: {new[0]['message'][:150]}", "findings": len(new)}
    if scope == "control":
        return {**out, "outcome": "quiet"}
    if not inside:
        return {**out, "outcome": scope, **({"detail": detail} if detail else {})}
    used = [engines[base.engine_of[r]] for r in present if base.engine_of.get(r) in engines]
    if m.tool is not None:
        if not sum(e.calls for e in used) and "missing" not in m.notes:
            return {"outcome": "blind", "in_scope": False, "detail": "the check did not start the tool"}
        return {**out, "outcome": "missed", "requirements": present, "detail": "passes although the tool did not work"}
    if used and all(e.replayed for e in used):     # cannot be: an input changed, so the answer may not be the old one
        return {**out, "outcome": "error", "detail": "the earlier answer was reused although an input changed"}
    return {**out, "outcome": "missed", "requirements": present}


class Campaign:
    """Everything needed to run one mutant. ``only``: the names of the engines that are run (None: all). ``selection``: a
    targeted campaign confirms, after the witness, that each mutant changed what it was selected for."""

    def __init__(self, bench: Bench, engines, *, timeout: float, limit: float, cancel, columns=COLUMNS, only=None, selection=None,
                 footprints=None):
        self.bench, self.engines, self.timeout, self.limit = bench, engines, timeout, limit
        self.cancel = cancel or threading.Event()
        self.columns = columns
        self.only = None if only is None else frozenset(only)
        self.selection, self.footprints = (selection if selection is not None and selection.selects else None), footprints or {}
        self.lock = threading.Lock()
        self.n = 0
        self.base = self._baseline()
        self.identity = hashlib.sha256(json.dumps({
            "format": FORMAT, "files": bench.hashes, "code": self.base.report["code"], "kicad": bench.kicad_version, "timeout": timeout,
            "engines": [[e["engine"], e["status"], e["version"]] for e in self.base.report["engines"]],
            "extra": {e["engine"]: (e["evidence"] or {}).get("extra_inputs") for e in self.base.report["engines"]},
            "root": os.path.relpath(bench.project.path, bench.root)}, sort_keys=True).encode()).hexdigest()

    def _baseline(self) -> Baseline:
        wrapped = {e.name: Replay(e) for e in self.engines}
        rep = run_project(self.bench.base.project, engines=list(wrapped.values()), timeout=self.timeout, cancel=self.cancel, only=self.only)
        table = engines_by_kind(self.engines)
        by_req = {r["id"]: column_of(r["kind"], self.columns) for r in rep["requirements"]}
        used = {c.key: c for c in by_req.values()}
        cols = [c for c in self.columns if c.key in used] + [used[k] for k in sorted(used) if k.startswith("other:")]
        if self.cancel.is_set():
            raise LoadError("cancelled before the first mutant")
        slow = [r["id"] for r in rep["requirements"] if r["status"] == "timeout"]
        if slow:
            raise LoadError(f"the unmutated project did not finish within the time limit ({', '.join(slow[:5])}); raise --timeout")
        return Baseline(rep, wrapped, cols, by_req, {r["id"]: r for r in rep["requirements"]},
                        {r["id"]: table[r["kind"]].name for r in rep["requirements"] if r["kind"] in table},
                        frozenset(e.name for e in self.engines if self.only is not None and e.name not in self.only))

    def new_copy(self) -> Copy:
        with self.lock:
            self.n += 1
            n = self.n
        return self.bench.copy(os.path.join(self.bench.workdir, f"m{n}"))

    def verify(self, project: Project, *, force=(), log=None, fresh=False, only=None, remote=None):
        dl = Deadline(self.limit, self.cancel)
        # remote: the forced engines run in a process of their own, the others answer with their result on the unmutated project
        far = {e.name: Remote(e, remote[0], remote[1], self.timeout, dl) for e in self.engines if e.name in force} if remote else {}
        eng = {e.name: Replay(far.get(e.name, e), self.base.engines[e.name], force=force is True or e.name in (force or ()), log=log,
                              fresh_probe=e.name in far or fresh and not remote) for e in self.engines}
        if self.only is not None:
            only = self.only if only is None else set(only) & self.only
        rep = run_project(project, engines=list(eng.values()), timeout=self.timeout, cancel=dl, only=only)
        return rep, eng, dl

    def info(self, m: Mutation) -> dict:
        """The record's description of a mutant; in a targeted campaign with what it was selected by."""
        if self.selection is None:
            return m.info()
        return {**m.info(), "subjects": {k: list(v) for k, v in m.subjects.items()},
                "selected_by": [" and ".join(c.text for c in self.selection.clauses[i]) for i in m.selected or ()]}

    def run(self, m: Mutation) -> dict:
        """Make, witness and judge one mutant. Never raises for a problem of the mutant itself."""
        rec = {**self.info(m), "state": "executed", "reason": "", "changed": [], "observed": [], "cells": {}, "verdicts": {}, "engines": {}}
        t0 = time.monotonic()
        copy = self.new_copy()
        try:
            try:
                rec["changed"] = m.apply(copy)
                w = m.witness(copy)
            except Unavailable as e:
                w = mutators.Witness("unavailable", str(e))
            except (Invalid, LoadError, ValueError, OSError) as e:
                w = mutators.Witness("invalid", f"{e}"[:300])
            rec["reason"], rec["observed"], rec["left_out"] = w.reason, copy.observed[:6], copy.left_out
            rec["parts"] = list(m.parts or copy.touched)
            if w.state != "valid":
                rec["state"] = w.state
                return rec
            if self.selection is not None:
                why = self._confirm(m, copy, rec)
                if why:
                    rec["state"], rec["reason"] = "invalid", why
                    return rec
            if m.status_only:
                rec["cells"] = {c.key: {"outcome": "out_of_scope", "in_scope": False} for c in self.base.columns}
                rec["cells"][GUARD.key] = self._guard(m, copy, rec)
                return rec
            self._evaluate(m, copy, rec)
        except Interrupted as e:
            rec["state"], rec["reason"], rec["cells"] = "error", f"interrupted: {e}"[:300], {}
        except Exception as e:     # a bug in an engine or here must not end the campaign or look like a result
            rec["state"], rec["reason"], rec["cells"] = "error", f"{type(e).__name__}: {e}"[:300], {}
        finally:
            copy.cleanup()
            rec["runtime_s"] = round(time.monotonic() - t0, 3)
        return rec

    def _confirm(self, m: Mutation, copy: Copy, rec: dict) -> str:
        """"" when what the witness confirmed involves what the mutant was selected for (a part, pin, net, footprint or pad
        of the selection among the changes the independent readings show), else why not. Selected by its operator, category,
        artifact, requirement or scenario alone, the witness's own confirmation is enough."""
        clauses = m.selected or ()
        if not any(c.key in CONFIRMED for i in clauses for c in self.selection.clauses[i]):
            rec["target_confirmed"] = True
            return ""
        try:
            seen = mutators.confirmed_subjects(copy)
        except (Unavailable, Invalid, LoadError, ValueError, OSError) as e:
            rec["target_confirmed"] = False
            return f"the confirmed change does not involve the selected target: the changes could not be read ({e})"[:300]
        rec["confirmed"] = seen
        rec["target_confirmed"] = self.selection.confirms(m, clauses, seen, lambda r: self.footprints.get(r, ()))
        if rec["target_confirmed"]:
            return ""
        shown = "; ".join(f"{k} {', '.join(v[:4])}" for k, v in seen.items() if v) or "nothing that a selector names"
        return f"the confirmed change does not involve the selected target (it shows {shown})"[:300]

    def _substitute(self, m: Mutation, copy: Copy) -> tuple:
        """Run with a tool replaced. Registered engines run in a process of their own. Others cannot, so for them the environment
        of this process is changed and restored while no other mutant runs (see ``alone``)."""
        d = copy.root + "-tool"
        owned = mutators.owned_directory(self.bench.workdir)
        env = m.env(d, owned)
        log = os.path.join(d, "calls.log")
        force = {self.base.engine_of[r] for r, c in self.base.by_req.items() if m.tool in c.tools and r in self.base.engine_of}
        try:
            if not alone(m, self.engines):
                return (*self.verify(copy.project, force=force, log=log, remote=(env, owned)), os.path.exists(os.path.join(d, "refused.log")))
            saved, before, versions = {k: os.environ.get(k) for k in env}, tempfile.tempdir, dict(kicad_cli._versions)
            # the runner's scratch directory goes into the owned directory, the only place where a stand-in may change a file
            os.environ.update(env)
            tempfile.tempdir = owned
            try:
                return (*self.verify(copy.project, force=force, log=log, fresh=True), os.path.exists(os.path.join(d, "refused.log")))
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                tempfile.tempdir = before
                kicad_cli._versions.clear()
                kicad_cli._versions.update(versions)
        finally:
            self.bench.discard(d)
            self.bench.discard(owned)

    def _evaluate(self, m: Mutation, copy: Copy, rec: dict) -> None:
        refused = False
        if m.env is not None:
            rep, eng, dl, refused = self._substitute(m, copy)
        else:
            project = copy.project
            if copy.left_out:     # what would have to be laid out again is no part of the mutant
                project = replace(project, artifacts={r: p for r, p in project.artifacts.items() if r not in BOARD_ROLES})
            force = m.operator == "control_none" or bool({"intent", "project file"} & set(rec["changed"]))
            rep, eng, dl = self.verify(project, force=force or ())
        if self.cancel.is_set():
            rec["state"], rec["reason"] = "cancelled", "the campaign was cancelled"
            return
        rec["verdicts"] = {r["id"]: r["verdict"] for r in rep["requirements"] if not copy.left_out or r["id"] not in self.base.reqs
                           or not read_roles(self.base.by_req[r["id"]], r["id"], self.base) & set(BOARD_ROLES)}
        rec["engines"] = {n: {"replayed": e.replayed, "status": next((x["status"] for x in rep["engines"] if x["engine"] == n), "not_run"),
                              "runtime_s": next((x["runtime_s"] for x in rep["engines"] if x["engine"] == n), 0.0)} for n, e in eng.items()}
        if refused:
            rec["state"], rec["reason"] = "error", "the stand-in tool refused a call outside the campaign's directory"
            return
        if dl.expired:
            rec["state"], rec["reason"] = "error", f"not finished within {self.limit:g} s"
            return
        # every derived file was exported again, so a stale one is a mistake of the mutation, whoever notices it
        stale = [r for r in failing(rec, self.base) if self.base.reqs[r]["kind"].startswith("artifact.")] if m.current else []
        if stale:
            why = next(x["reason"] for x in rep["requirements"] if x["id"] == stale[0])
            rec["state"], rec["reason"], rec["verdicts"] = "invalid", f"propagation error, not a detection: {stale[0]}: {why}"[:300], {}
            return
        for c in self.base.columns:
            rec["cells"][c.key] = judge(m, c, self.base, rep, rec["changed"], eng, left_out=copy.left_out)
        if not m.category.startswith("control"):
            rec["cells"][GUARD.key] = self._guard(m, copy, rec)
        if m.category == "infrastructure":
            rec["infrastructure"] = self._infra(m, rec)

    def _guard(self, m: Mutation, copy: Copy, rec: dict) -> dict:
        """What the status command would say about the unmutated project's report next to the mutated files."""
        if m.category != "infrastructure" or m.tool is not None:
            return {"in_scope": False, "outcome": "out_of_scope"}
        hit, total, why = 0, 0, []
        for e in self.base.report["engines"]:
            if not e["requirements"] or e["status"] != "completed":
                continue
            ev = e["evidence"]
            rep = self.base.engines[e["engine"]]
            # what the evidence rests on, or what a result says it read (then evidence that omits it is a miss)
            if m.status_only and not set(rec["changed"]) & (set(ev["artifacts"]) | (roles_read(rep.result) if rep.result else set())):
                continue
            total += 1
            # the code digest of the report, so that editing Circuitique during a campaign cannot look like a detection
            validity, reasons = assess(copy.project, ev, rep.cap.version, code=self.base.report["code"])
            if validity.value != "valid":
                hit += 1
                why += [r for r in reasons if r not in why]
        if not total:
            return {"in_scope": False, "outcome": "blind", "detail": "no evidence rests on this file"}
        if hit < total:
            return {"in_scope": True, "outcome": "missed", "detail": f"{total - hit} of {total} engine report(s) still count as valid"}
        # a changed intent or specification is reported, but nothing says that the change is wrong
        return {"in_scope": True, "outcome": "detected" if m.status_only else "noted", "detail": "; ".join(why)[:200]}

    def _infra(self, m: Mutation, rec: dict) -> str:
        """failing | withheld | reported | silent: what a user would see of a defect in the verification itself."""
        cells = [c["outcome"] for k, c in rec["cells"].items() if k != GUARD.key]
        if "detected" in cells or "detected_outside" in cells:
            return "failing"
        if m.tool is not None:
            return "silent" if "missed" in cells else "withheld" if "withheld" in cells else "no check rests on it"
        if "withheld" in cells:
            return "withheld"
        return "reported" if rec["cells"][GUARD.key]["outcome"] in ("noted", "detected") else "silent"

    def weakened(self, m: Mutation, records: list, limit: int = 3) -> dict:
        """Sensitivity loss: defects the affected requirements noticed before, tried again with the damaged intent."""
        path = m.id.split(":", 1)[1]
        if m.requirement:
            hurt = [m.requirement]
        elif path.startswith("scenarios."):
            name = path.split(".")[1]
            hurt = [r for r, x in self.base.reqs.items() if x.get("scenario") == name]
        else:
            hurt = [r for r, c in self.base.by_req.items() if "ngspice" in c.tools]
        hurt = [r for r in hurt if r in self.base.reqs and self.base.reqs[r]["verdict"] == "pass"]
        seen = [x for x in records if x["state"] == "executed" and x["category"] in DEFECTS and any(x["verdicts"].get(r) == "fail" for r in hurt)]
        others = {x["id"]: [r for r in failing(x, self.base) if r not in hurt] for x in seen}
        seen.sort(key=lambda x: (len(others[x["id"]]), x["id"]))
        out = {"requirements": hurt, "noticed_before": len(seen), "tried": [], "lost": [], "undetected_now": [], "withheld_now": [], "interrupted": 0}
        for x in (seen if m.operator == "requirement_deleted" else seen[:limit]):
            if self.cancel.is_set():
                break
            out["tried"].append(x["id"])
            if m.operator == "requirement_deleted":     # nothing to run: without the requirement its verdict is gone
                now = {}
            else:
                got = self._both(x, m, hurt)
                if got is None:
                    out["tried"].pop()
                    out["interrupted"] += 1
                    continue
                now = got
            if not any(v == "fail" for v in now.values()):
                out["lost"].append(x["id"])
                if any(v != "pass" for v in now.values()):
                    out["withheld_now"].append(x["id"])
                if not others[x["id"]]:
                    out["undetected_now"].append(x["id"])
        return out

    def _both(self, x: dict, m: Mutation, hurt: list) -> dict | None:
        d = self.by_id.get(x["id"])
        copy = self.new_copy()
        try:
            d.apply(copy)
            m.edit(copy)
            project = copy.reload()
            if copy.left_out:
                project = replace(project, artifacts={r: p for r, p in project.artifacts.items() if r not in BOARD_ROLES})
            rep, _eng, dl = self.verify(project, force=True, only={self.base.engine_of[r] for r in hurt})
            if dl.is_set() or any(r["status"] in ("timeout", "cancelled") for r in rep["requirements"] if r["id"] in hurt):
                return None
            return {r["id"]: r["verdict"] for r in rep["requirements"] if r["id"] in hurt}
        except (Unavailable, Invalid, Interrupted, LoadError, ValueError, OSError, KeyError):
            return None
        finally:
            copy.cleanup()


def alone(m: Mutation, engines) -> bool:
    """Whether a mutant changes this process and so must run with nothing beside it: a substituted tool and an engine that is
    not one of the registered ones, which a process of its own could not make."""
    known = {type(e) for e in all_engines()}
    return m.env is not None and any(type(e) not in known for e in engines)


def failing(rec: dict, base: Baseline) -> list:
    """Requirements that pass on the unmutated project and fail on this mutant."""
    return [r for r, v in rec["verdicts"].items() if v == "fail" and r in base.reqs and base.reqs[r]["verdict"] == "pass"]


def settled(rec: dict) -> bool:
    """Worth keeping: neither cancelled nor an error (a time limit under load), which a resumed campaign tries again."""
    return rec["state"] not in ("cancelled", "error") and all(c["outcome"] != "error" for c in rec["cells"].values())


# ---- checkpoint

class Checkpoint:
    """Results so far as one JSON line each, keyed by mutation and by the identity of everything they rest on."""

    def __init__(self, path: str | None, identity: str):
        self.path, self.identity, self.lock, self.known = path, identity, threading.Lock(), {}
        if path and os.path.lexists(path):
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise LoadError(f"{path} is a link or not a regular file; nothing is appended to it")
            with open(path, "rb") as raw:
                if raw.read(8) not in (b"", b'{"key": '):
                    raise LoadError(f"{path} is not a coverage checkpoint; nothing is appended to it")
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                        if d["identity"] == identity:
                            self.known[d["key"]] = d["record"]
                    except (ValueError, KeyError, TypeError):
                        continue     # a line cut off by an interruption

    def get(self, key: str):
        return _copy.deepcopy(self.known.get(key))

    def put(self, key: str, record: dict) -> None:
        if not self.path:
            return
        line = json.dumps({"key": key, "identity": self.identity, "record": record}) + "\n"
        with self.lock, os.fdopen(os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), "a+b") as fh:
            if fh.tell():
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    fh.write(b"\n")
            fh.write(line.encode())


# ---- analysis (pure: from records to counts)

def _ids(recs) -> list:
    return [r["id"] for r in recs]


# what to add, by the artifact that is wrong and by aspect: (requirement kinds, what one of them would have to do)
SUGGEST = {
    "design": {
        "value": [("structure.netlist", "states the value"), ("sim.*", "depends on the value")],
        "connectivity": [("structure.netlist", "states the pins"), ("sim.*", "depends on the connection")],
        "footprint": [("structure.netlist", "states the footprint"), ("mfg.bom_intent", "states the footprint")],
        "population": [("mfg.bom_intent", "states whether the part is fitted")],
        "rating": [("rating.*", "covers the part")],
        "position": [("mfg.edge", "covers the part"), ("drc.*", "covers it")],
        "geometry": [("drc.*", "covers it"), ("mfg.edge", "covers it")],
        "orientation": [("structure.netlist", "states the pins"), ("mfg.orientation", "covers the part")],
    },
    "schematic": {"": [("artifact.netlist_current", "compares the netlist with the schematic")]},
    "bom": {"": [("mfg.bom_consistency", "compares the BOM with the netlist"), ("artifact.bom_current", "compares the BOM with the schematic"),
                 ("mfg.bom_intent", "states what the BOM must say")]},
    "placement": {"": [("mfg.placement_rows", "compares the rows with the board"), ("mfg.placement_position", "compares the positions with the board"),
                       ("artifact.placement_current", "compares the file with an export of the board")]},
    "board": {"connectivity": [("structure.board", "compares the pads with the netlist"), ("drc.*", "checks the board")],
              "layout": [("drc.*", "checks the copper against the pads")],
              "": [("artifact.placement_current", "compares the placement file with the board"),
                   ("artifact.fabrication_current", "compares the fabrication files with the board"), ("drc.*", "checks the board")]},
    "gerbers": {"": [("mfg.fab_files", "compares the files with the board"), ("artifact.fabrication_current", "compares the files with an export")]},
}
SUGGEST["drill"] = SUGGEST["gerbers"]


def suggestion(where: str, aspect: str, stated: dict | None = None) -> str:
    """What could be added. ``stated`` maps the project's requirement kinds to their verdicts on the unmutated project: what is
    stated already is never proposed as new, but named with what keeps it from noticing."""
    d = SUGGEST.get(where, {})
    options = d.get(aspect) or d.get("") or []
    stated = stated or {}
    have = {p: [v for k, vs in stated.items() if _matches(k, (p,)) for v in vs] for p, _ in options}
    new = [(p, text) for p, text in options if not have[p]]
    failing_ones = [p for p, _ in options if have[p] and "pass" not in have[p]]
    passing = [p for p, _ in options if "pass" in have[p]]
    out = []
    if failing_ones:
        out.append(f"{', '.join(failing_ones)} is stated but does not pass on the unmutated project, so it could not be evaluated: resolve that first")
    if new:
        out.append("a requirement that could be added: " + " or ".join(f"{p} that {text}" for p, text in new[:2]))
    if passing:
        out.append(f"{', '.join(passing)} is stated and passes; it did not notice this, so see whether what it states covers it")
    return "; ".join(out) or "no kind of requirement that examines this is known here"


def analyse(records: list, columns: list, base_reqs: dict, by_req: dict, facts_parts: dict, with_pins=(), stated: dict | None = None) -> dict:
    """Counts and lists only. ``columns`` are column keys in reporting order."""
    defects = [r for r in records if r["category"] in DEFECTS and r["state"] == "executed"]
    controls = [r for r in records if r["category"].startswith("control") and r["state"] == "executed"]
    cell = lambda r, c: r["cells"].get(c, {}).get("outcome", "not_evaluated")  # noqa: E731
    inside = lambda r, c: bool(r["cells"].get(c, {}).get("in_scope"))  # noqa: E731
    hits = {c: {r["id"] for r in defects if cell(r, c) == "detected"} for c in columns}
    everything = set().union(*hits.values()) if hits else set()
    outside = {c: {r["id"] for r in defects if cell(r, c) == "detected_outside"} for c in columns}
    only_outside = (set().union(*outside.values()) if outside else set()) - everything

    per = {}
    for c in columns:
        n = {o: sum(1 for r in defects if cell(r, c) == o) for o in OUTCOMES}
        split = {cat: {"detected": sum(1 for r in defects if r["category"] == cat and cell(r, c) == "detected"),
                       "in_scope": sum(1 for r in defects if r["category"] == cat and inside(r, c))} for cat in DEFECTS}
        per[c] = {"detected": n["detected"], "in_scope": sum(1 for r in defects if inside(r, c)), "counts": n, "by_category": split,
                  "detected_outside": _ids(r for r in defects if r["id"] in outside[c]),
                  "false_alarms": _ids(r for r in controls if cell(r, c) == "false_alarm"),
                  "withheld_on_controls": _ids(r for r in controls if cell(r, c) == "withheld"),
                  "noted_on_controls": _ids(r for r in controls if cell(r, c) == "noted"),
                  "quiet": sum(1 for r in controls if cell(r, c) == "quiet"),
                  "unique": sorted(hits[c] - set().union(*(hits[o] for o in columns if o != c))) if len(columns) > 1 else sorted(hits[c])}
    overlap = [{"a": a, "b": b, "both": len(hits[a] & hits[b]), "only_a": len(hits[a] - hits[b]), "only_b": len(hits[b] - hits[a])}
               for i, a in enumerate(columns) for b in columns[i + 1:]]
    order, seen = [], set()
    for c in columns:
        order.append({"check": c, "adds": len(hits[c] - seen), "total": len(seen | hits[c])})
        seen |= hits[c]
    greedy, covered, left = [], set(), list(columns)
    while left:
        best = max(left, key=lambda c: (len(hits[c] - covered), -columns.index(c)))
        if not hits[best] - covered:
            break
        greedy.append({"check": best, "adds": len(hits[best] - covered), "total": len(covered | hits[best])})
        covered |= hits[best]
        left.remove(best)

    def residual_kind(r) -> str:
        o = {cell(r, c) for c in columns}
        return ("withheld" if "withheld" in o else "noted" if "noted" in o else "missed" if "missed" in o else
                "error" if "error" in o else "nothing in scope")
    residual = [{"id": r["id"], "defect_class": r["defect_class"], "description": r["description"], "kind": residual_kind(r),
                 "missed_by": [c for c in columns if cell(r, c) == "missed"], "withheld_by": [c for c in columns if cell(r, c) == "withheld"]}
                for r in defects if r["id"] not in everything and r["id"] not in only_outside]
    classes: dict = {}
    for r in defects:
        d = classes.setdefault((r["category"], r["defect_class"]), {"mutants": 0, "detected": 0, "detected_outside": 0, "withheld_only": 0, "scope": set()})
        d["mutants"] += 1
        d["detected"] += r["id"] in everything
        d["detected_outside"] += r["id"] in only_outside
        d["withheld_only"] += r["id"] not in everything | only_outside and any(cell(r, c) == "withheld" for c in columns)
        d["scope"] |= {c for c in columns if inside(r, c)}
    class_rows = [{"category": k[0], "defect_class": k[1], "mutants": d["mutants"], "detected": d["detected"], "detected_outside": d["detected_outside"], "withheld_only": d["withheld_only"],
                   "checks_in_scope": [c for c in columns if c in d["scope"]]} for k, d in sorted(classes.items())]

    reqs = []
    for rid, x in base_reqs.items():
        if x["verdict"] != "pass":
            reqs.append({"id": rid, "check": by_req[rid], "baseline": x["verdict"], "state": "not passing on the unmutated project", "failed_on": []})
            continue
        fails = _ids(r for r in defects if r["verdicts"].get(rid) == "fail")
        c = by_req[rid]
        scoped = sum(1 for r in defects if inside(r, c))
        reqs.append({"id": rid, "check": c, "baseline": "pass", "failed_on": fails, "in_scope_mutants_of_its_check": scoped,
                     "state": "sensitive" if fails else "never failed on an executed mutant"})
    twins = []
    sens = [r for r in reqs if r["failed_on"]]
    for i, a in enumerate(sens):
        for b in sens[i + 1:]:
            if a["failed_on"] == b["failed_on"]:
                twins.append({"a": a["id"], "b": b["id"], "mutants": len(a["failed_on"])})
    covered_by = [{"check": c, "by": [o for o in columns if o != c and hits[o] >= hits[c]]} for c in columns
                  if hits[c] and any(hits[o] >= hits[c] for o in columns if o != c)]

    return {
        "defects_executed": len(defects), "defects_detected": len(everything),
        "withheld_only": sum(1 for x in residual if x["kind"] == "withheld"),
        "detected_only_outside": _ids(r for r in defects if r["id"] in only_outside),
        "controls_executed": len(controls),
        "controls_with_false_alarm": _ids(r for r in controls if any(cell(r, c) == "false_alarm" for c in columns)),
        "checks": per, "overlap": overlap, "fixed_order": order, "greedy_cover": greedy, "residual": residual,
        "defect_classes": class_rows,
        "classes_without_a_check": [f"{x['category']}: {x['defect_class']}" for x in class_rows if not x["checks_in_scope"]],
        "requirements": reqs, "same_detections": twins, "covered_by_another_check": covered_by,
        "parts": part_table(defects, columns, facts_parts, with_pins, stated),
    }


def gap_text(parts: list, aspect: str, where: str, d: dict, stated: dict | None = None) -> str:
    """Factual wording: what was tried, that nothing failed, and what could be added."""
    place = " (consistent in every artifact)" if where == "design" else f" in the {where} only"
    n = len(d["unnoticed"])
    held = f"; in {len(d['withheld'])} of them a pass was withheld without a diagnosis" if d["withheld"] else ""
    some = f"{n} of {n + len(d['noticed'])} executed changes" if d["noticed"] else f"none of the {n} executed change(s)" if n > 1 else "the executed change"
    verb = "were noticed by no check" if d["noticed"] else "was noticed by any check" if n > 1 else "was noticed by no check"
    return f"{', '.join(parts)}: {some} of {aspect}{place} {verb}{held}; {suggestion(where, aspect, stated)}"


def part_table(defects: list, columns: list, facts_parts: dict, with_pins=(), stated: dict | None = None) -> dict:
    """Per part and aspect: which checks demonstrably noticed a change to it, and which facts nothing noticed.

    Only mutants of a single part (or of one BOM row, which stands for all parts in it) are evidence about a part. Here a
    detection counts whether or not the check was in scope: the point is whether anything would have noticed."""
    rows: dict = {}
    for r in defects:
        if len(r["parts"]) != 1 and r["where"] != "bom":
            continue
        aspects = [a for a in r["aspects"] if a != "freshness"] or list(r["aspects"])
        for p in r["parts"]:
            d = rows.setdefault((p, aspects[0], r["where"]), {"noticed": {}, "unnoticed": [], "withheld": []})
            by = [c for c in columns if r["cells"].get(c, {}).get("outcome") in ("detected", "detected_outside")]
            if by:
                d["noticed"][r["id"]] = by
            else:
                d["unnoticed"].append(r["id"])
                if any(r["cells"].get(c, {}).get("outcome") == "withheld" for c in columns):
                    d["withheld"].append(r["id"])
    table, gaps = [], []
    for (p, a, where), d in sorted(rows.items()):
        state = "noticed" if not d["unnoticed"] else "partly noticed" if d["noticed"] else "not noticed"
        table.append({"part": p, "aspect": a, "where": where, "state": state, "checks": sorted({c for v in d["noticed"].values() for c in v}),
                      "mutants": sorted([*d["noticed"], *d["unnoticed"]]), "unnoticed": sorted(d["unnoticed"])})
        if d["unnoticed"]:
            gaps.append({"part": p, "aspect": a, "where": where, "mutants": sorted(d["unnoticed"]), "noticed": sorted(d["noticed"]),
                         "withheld": len(d["withheld"]), "suggest": suggestion(where, a, stated), "text": gap_text([p], a, where, d, stated)})
    untested = []
    for p, f in sorted(facts_parts.items()):
        want = (["connectivity"] if p in with_pins else []) + ["footprint"] + ([] if "property:exclude_from_bom" in f else ["population"]) + (["value"] if mutators.passive_kind(p, f) else []) + (
            ["rating"] if mutators._voltage_field(f) else [])
        miss = [a for a in want if (p, a, "design") not in rows]
        if miss:
            untested.append({"part": p, "aspects": miss})
    return {"table": table, "gaps": gaps, "untested": untested}


# ---- the campaign

def _tools(engines) -> dict:
    out = {"ngspice": find_executable("ngspice", "CIRCUITIQUE_NGSPICE")}
    for e in engines:
        cap = e.probe(None)
        if cap.executable and cap.available:
            for t in mutators.TOOLS:
                if t in os.path.basename(cap.executable):
                    out[t] = cap.executable
    return out


def _own_file(path: str, project: Project) -> bool:
    """Whether ``path`` can be left out as a file of the campaign: it is new, or an earlier checkpoint or coverage report."""
    if not os.path.exists(path):
        return True
    if os.path.abspath(path) in {os.path.abspath(p) for p in (project.path, project.intent_path, *project.artifacts.values()) if p}:
        return False
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return head[:8] in (b"", b'{"key": ') or b'"kind": "coverage"' in head


class NoMutation(SelectionError):
    """The selection matches no mutation. ``unmatched``: {operator, reason} for every operator."""

    def __init__(self, selection: Selection, unmatched: list, unused=()):
        groups: dict = {}
        for x in unmatched:
            groups.setdefault(x["reason"], []).append(x["operator"])
        lines = [f"  {u['selector']} selected no mutant: {u['reason']}" for u in unused]
        lines += [f"  {', '.join(ops[:8])}{f' and {len(ops) - 8} more' if len(ops) > 8 else ''}: {why}" for why, ops in groups.items()]
        super().__init__(f"not started: the selection matches no mutation ({selection.text()})" + "".join("\n" + x for x in lines[:40]))
        self.unmatched, self.unused = unmatched, list(unused)


def run_coverage(project: Project, *, seed: int = 0, cap: int = 4, workers: int = 4, engines=None, categories=None, operators=None,
                 timeout: float = 60.0, mutant_limit: float = 900.0, progress=None, cancel: threading.Event | None = None,
                 checkpoint: str | None = None, columns=COLUMNS, sensitivity_cap: int = 3, outputs=(), selection: Selection | None = None) -> dict:
    """Mutate ``project`` and report, as plain data, what each check noticed. The project's own files are only read.

    ``cap`` limits the targets per operator (0: all). ``checkpoint`` names a JSON-lines file that results are appended to and
    reused from when nothing they rest on has changed. ``outputs`` are files this campaign writes; like the checkpoint they are no
    part of the project, wherever they lie. ``progress`` is called as progress(done=, total=, id=, state=). ``selection`` (see
    selection.py) restricts the mutants and the engines; it is checked against the project before anything runs, and a
    selection that matches no mutation raises NoMutation."""
    engines = all_engines() if engines is None else engines
    say = progress or (lambda **k: None)
    t0 = time.monotonic()
    if selection is not None:
        selection.check_engines([e.name for e in engines])
    targeted = selection is not None and selection.selects
    with tempfile.TemporaryDirectory(prefix="circuitique-coverage-") as work:
        plan = mutators.generate(project, workdir=work, seed=seed, cap=cap, categories=categories, operators=operators, tools=_tools(engines),
                                 timeout=max(timeout, 120.0), skip=[p for p in (checkpoint, *outputs) if p and _own_file(p, project)], cancel=cancel,
                                 selection=selection)
        if targeted and not plan.mutations:
            raise NoMutation(selection, plan.unmatched, plan.unused)
        camp = Campaign(plan.bench, engines, timeout=timeout, limit=mutant_limit, cancel=cancel, columns=columns,
                        only=(selection.engines or None) if selection is not None else None, selection=selection,
                        footprints=mutators.design_names(plan.bench)["footprints of"] if targeted else None)
        camp.by_id = {m.id: m for m in plan.mutations}
        stated: dict = {}
        for r in camp.base.reqs.values():
            stated.setdefault(r["kind"], []).append(r["verdict"])
        store = Checkpoint(checkpoint, camp.identity)
        done = [0]
        total = len(plan.mutations)

        def one(m: Mutation) -> dict:
            # a targeted record says what was confirmed for this selection, so it is kept apart from the others
            key = f"{m.id}@{selection.digest}" if targeted else m.id
            rec = store.get(key)
            if rec is None:
                if camp.cancel.is_set():
                    rec = {**camp.info(m), "state": "cancelled", "reason": "the campaign was cancelled", "cells": {}, "verdicts": {}, "engines": {},
                           "changed": [], "observed": [], "runtime_s": 0.0}
                else:
                    rec = camp.run(m)
                    if settled(rec):
                        store.put(key, rec)
            with camp.lock:
                done[0] += 1
                say(done=done[0], total=total, id=m.id, state=rec["state"])
            return rec

        together = [m for m in plan.mutations if not alone(m, engines)]
        with ThreadPoolExecutor(max(1, workers)) as pool:
            got = dict(zip([m.id for m in together], pool.map(one, together)))
        for m in plan.mutations:     # one at a time, nothing beside them
            if alone(m, engines):
                got[m.id] = one(m)
        records = [got[m.id] for m in plan.mutations]
        weak = [m for m in plan.mutations if m.category == "infrastructure" and m.where == "intent" and got[m.id]["state"] == "executed"]

        def loss(m: Mutation) -> dict:
            # what the other mutants answered decides what there is to lose, so it is part of the key
            seen = json.dumps(sorted([i, r["state"], sorted(r["verdicts"].items())] for i, r in got.items()))
            key = f"loss:{m.id}:{hashlib.sha256(seen.encode()).hexdigest()[:16]}:{sensitivity_cap}"
            rec = store.get(key)
            if rec is None:
                rec = camp.weakened(m, records, sensitivity_cap)
                if not camp.cancel.is_set() and not rec["interrupted"]:
                    store.put(key, rec)
            return rec
        with ThreadPoolExecutor(max(1, workers)) as pool:
            for m, r in zip(weak, pool.map(loss, weak)):
                got[m.id]["sensitivity_loss"] = r
        known = plan.bench.exe and plan.bench.has("schematic") and "schematic (facts)" not in plan.recipes
        facts = plan.bench.facts.parts if known else {}
        pinned = {r for r, _ in plan.bench.facts.pin_net()} if known else set()
        if targeted:      # what was not tried is told of the selected parts only
            chosen = {p for m in plan.mutations for p in m.subjects.get("parts", ())}
            facts, pinned = {r: f for r, f in facts.items() if r in chosen}, pinned & chosen
        base = camp.base
        keys = [c.key for c in base.columns]
        analysis = analyse(records, keys, base.reqs, {r: c.key for r, c in base.by_req.items()}, facts, pinned, stated)
        states = {s: sum(1 for r in records if r["state"] == s) for s in ("executed", "equivalent", "invalid", "unavailable", "error", "cancelled")}
        runtime = {}
        for n in base.engines:
            runs = [r["engines"][n] for r in records if n in r["engines"]]
            runtime[n] = {"executed": sum(1 for x in runs if not x["replayed"] and x["status"] != "not_run"), "reused": sum(1 for x in runs if x["replayed"]),
                          "runtime_s": round(sum(x["runtime_s"] for x in runs if not x["replayed"]), 3)}
        skipped = lambda r: base.engine_of.get(r) in base.skipped  # noqa: E731 - requirements of engines that are not run
        idle = [c.key for c in base.columns if all(skipped(r) for r, x in base.by_req.items() if x.key == c.key)] if base.skipped else []
        baseline = {"outcome": base.report["outcome"], "counts": base.report["counts"], "engines": [
            {k: e[k] for k in ("engine", "status", "version", "message")} for e in base.report["engines"]],
            "not_passing": [{"id": r, "kind": x["kind"], "check": base.by_req[r].key, "verdict": x["verdict"], "reason": x["reason"]}
                            for r, x in base.reqs.items() if x["verdict"] not in ("pass", "not_applicable") and not skipped(r)],
            "checks_without_a_pass": [c.key for c in base.columns if not base.passing(c) and c.key not in idle], "stated": stated}
        if base.skipped:
            baseline.update(not_run=[r for r in base.reqs if skipped(r)], checks_not_run=idle)
        rep = {
            "format": FORMAT, "tool": "circuitique", "kind": "coverage", "project": project.name, "seed": seed, "cap": cap,
            "identity": camp.identity, "kicad_cli": plan.bench.kicad_version, "cancelled": camp.cancel.is_set(),
            "originals_unchanged": tree_hashes(plan.bench.root, plan.bench.skip) == plan.bench.hashes,
            "columns": [{"key": c.key, "title": c.title, "aspects": list(c.aspects), "roles": list(c.roles),
                         "tools": list(c.tools), "requirements": [r for r, x in base.by_req.items() if x.key == c.key], "passing": base.passing(c),
                         "reads": {r: sorted(read_roles(c, r, base)) for r, x in base.by_req.items() if x.key == c.key}}
                        for c in [*base.columns, GUARD]],
            "baseline": baseline,
            "planned": total, "states": states, "inapplicable": plan.inapplicable, "unavailable": plan.unavailable, "sampled": plan.sampled,
            "recipes": plan.recipes, "mutants": records, "analysis": analysis,
            "runtime": {"total_s": round(time.monotonic() - t0, 1), "engines": runtime},
            "selection": None if selection is None else {
                **selection.describe(), "cap": cap, "operators": plan.selected, "unmatched_operators": plan.unmatched, "unused_values": plan.unused,
                "about": f"the counts are about {'this selected mutant' if total == 1 else f'these {total} selected mutants'} only, not about the project" if targeted else
                         "every mutant of an untargeted campaign; only the engines named were run"},
        }
    from .recommend import attach      # advice about the gaps above (recommend.py); no count changes
    return attach(rep, project)


_SYM = {"detected": "D", "noted": "n", "withheld": "w", "missed": "M", "detected_outside": "o", "out_of_scope": ".", "blind": "b", "not_evaluated": "-",
        "unavailable": "u", "error": "E", "false_alarm": "!", "quiet": "q"}


def _matrix(records: list, cols: list) -> list:
    """One row per operator; a cell counts the outcomes of its mutants, for example ``3D 1M``."""
    ops: dict = {}
    for r in records:
        if r["state"] == "executed":
            ops.setdefault((CATEGORIES.index(r["category"]), r["operator"]), []).append(r)
    head = ["operator", "n", *(c["title"] for c in cols)]
    rows = [head]
    for (_cat, name), recs in sorted(ops.items(), key=lambda kv: kv[0][0]):
        row = [name, str(len(recs))]
        for c in cols:
            n: dict = {}
            for r in recs:
                o = r["cells"].get(c["key"], {}).get("outcome", "not_evaluated")
                n[o] = n.get(o, 0) + 1
            row.append(" ".join(f"{k}{_SYM[o]}" if len(recs) > 1 else _SYM[o] for o, k in sorted(n.items(), key=lambda x: list(_SYM).index(x[0]))))
        rows.append(row)
    width = [max(len(r[i]) for r in rows) for i in range(len(head))]
    return ["  " + "  ".join(x.ljust(w) for x, w in zip(r, width)).rstrip() for r in rows]


def baseline_text(rep: dict, limit: int = 25) -> list:
    """What does not pass before anything was changed, and what that takes away from everything below."""
    b, title = rep["baseline"], {c["key"]: c["title"] for c in rep["columns"]}
    n = sum(b["counts"].values())
    bad = b["not_passing"]
    out = ["", "  1. Before any mutation"]
    if b.get("not_run"):
        idle = ", ".join(title.get(c, c) for c in b.get("checks_not_run") or [])
        out.append(f"    not evaluated: {len(b['not_run'])} requirement(s) of engines this campaign does not run ({', '.join(b['not_run'][:limit])})"
                   + (f"; checks not run: {idle}" if idle else ""))
        n -= len(b["not_run"])
    if not n:
        return [*out, "    the project states no requirement, so there is nothing to evaluate"]
    if not bad:
        return [*out, f"    every requirement passes or does not apply ({b['counts']['pass']} of {n} pass)"]
    out += [f"    NOT PASSING: {len(bad)} of {n} requirements do not pass on the unmutated project. A mutant cannot make them fail, so they were",
            "    not evaluated: they get no credit and no miss below, and what only they could notice is listed as noticed by nothing."]
    out += [f"      {x['id']} ({x['kind']}): {x['verdict'].replace('_', ' ')}: {x['reason'][:140]}" for x in bad[:limit]]
    if len(bad) > limit:
        out.append(f"      ... {len(bad) - limit} more in the JSON report")
    if b["checks_without_a_pass"]:
        out.append(f"    checks with no passing requirement at all: {', '.join(title[c] for c in b['checks_without_a_pass'])}")
    return out


def render_text(rep: dict, *, limit: int = 25) -> str:
    if (rep.get("selection") or {}).get("clauses"):
        return render_targeted(rep, limit=limit)
    a = rep["analysis"]
    st = rep["states"]
    title = {c["key"]: c["title"] for c in rep["columns"]}
    out = [f"Circuitique coverage: {rep['project']}", ""]
    if rep.get("selection"):
        out.append(f"  ENGINES RUN: {', '.join(rep['selection']['engines'])} only; the checks of the other engines were not evaluated")
    if rep["cancelled"]:
        out.append("  CANCELLED before all mutants were run; the numbers cover the executed ones only")
    if not rep["originals_unchanged"]:
        out.append("  WARNING: files of the project changed while the campaign ran")
    out += [f"  design and consistency defects: {a['defects_detected']} of {a['defects_executed']} executed mutants made a requirement in scope fail; "
            f"{len(a['detected_only_outside'])} more only one outside its declared scope, {a['withheld_only']} more only had passes withheld",
            f"  controls: {len(a['controls_with_false_alarm'])} of {a['controls_executed']} raised a false alarm",
            f"  mutants: {rep['planned']} made, {st['executed']} executed, {st['equivalent']} equivalent, {st['invalid']} invalid, "
            f"{st['unavailable']} unavailable, {st['error']} error, {st['cancelled']} cancelled (seed {rep['seed']}, at most "
            f"{rep['cap'] or 'all'} per operator)",
            f"  operators without a target: {len(rep['inapplicable'])}; operators that need a missing tool: {len(rep['unavailable'])}",
            "  All numbers count the operators and targets chosen for each artifact; they are not probabilities."]
    out += baseline_text(rep, limit)

    def section(name, items, fmt, always=""):
        if items or always:
            out.extend(["", f"  {name} ({len(items)}):", *(f"    {fmt(x)}" for x in items[:limit])])
            if not items:
                out.append(f"    {always}")
            if len(items) > limit:
                out.append(f"    ... {len(items) - limit} more in the JSON report")
    executed = a["defects_executed"]
    section("2. Defects that no check detected", a["residual"], lambda x: f"{x['id']}: {x['description']} [{x['kind']}]",
            "none" if executed else "no defect was executed, so this says nothing")
    section("detected only by a check outside its declared scope", a["detected_only_outside"], lambda i: f"{i}: " + ", ".join(
        title[c] for c, d in a["checks"].items() if i in d["detected_outside"]))
    section("defect classes no check examines", a["classes_without_a_check"], str)
    section("3. Requirements that never failed on an executed mutant (possibly vacuous, possibly not exercised)",
            [r for r in a["requirements"] if r["state"].startswith("never")],
            lambda r: f"{r['id']} ({title[r['check']]}; {r['in_scope_mutants_of_its_check']} mutants in scope of this check)", "none")
    groups: dict = {}
    for g in a["parts"]["gaps"]:
        groups.setdefault((g["where"], g["aspect"]), []).append(g)
    section("4. Facts that nothing noticed", sorted(groups.items()), lambda kv: gap_text(sorted({g["part"] for g in kv[1]}), kv[0][1], kv[0][0], {
        "unnoticed": sorted({m for g in kv[1] for m in g["mutants"]}), "noticed": sorted({m for g in kv[1] for m in g["noticed"]}),
        "withheld": range(sum(g["withheld"] for g in kv[1]))}, rep["baseline"]["stated"]), "none" if a["parts"]["table"] else "no mutant of a single part was executed, so this says nothing")
    section("parts with facts no executed mutant changed", a["parts"]["untested"], lambda x: f"{x['part']}: {', '.join(x['aspects'])}")
    section("false alarms", a["controls_with_false_alarm"], str)
    out += ["", "  5. Checks and mutants", "    D detected, n noted, w withheld, M missed in scope, o detected outside declared scope, . out of scope,",
            "    b blind (no input changed), - not evaluated, u unavailable, E error, ! false alarm, q quiet; numbers count mutants", ""]
    out += _matrix(rep["mutants"], rep["columns"])
    # the scope was fixed before the answers; a check that only compares files is in scope of a defect that is in all of them
    out += ["", "  detected / in scope   design defects  one file differs  outside scope  withheld  error  only this check  false alarms  withheld on controls"]
    for c, d in a["checks"].items():
        x, y = d["by_category"]["design"], d["by_category"]["inconsistency"]
        out.append(f"  {title[c]:<20}  {x['detected']:>6} / {x['in_scope']:<5}  {y['detected']:>7} / {y['in_scope']:<6}  {len(d['detected_outside']):>13}  "
                   f"{d['counts']['withheld']:>8}  {d['counts']['error']:>5}  {len(d['unique']):>15}  {len(d['false_alarms']):>12}  {len(d['withheld_on_controls']):>20}")
    if a["greedy_cover"]:
        out += ["", "  greedy set cover: " + ", ".join(f"{title[g['check']]} (+{g['adds']} = {g['total']})" for g in a["greedy_cover"])]
    section("requirements with identical detections", a["same_detections"], lambda x: f"{x['a']} and {x['b']} ({x['mutants']} mutants)")
    infra = [r for r in rep["mutants"] if r["category"] == "infrastructure" and r["state"] == "executed"]

    def infra_text(r):
        loss = r.get("sensitivity_loss")
        extra = f"; of {len(loss['tried'])} defects tried again {len(loss['lost'])} are no longer noticed by {', '.join(loss['requirements']) or 'it'}, " \
                f"{len(loss['undetected_now'])} by nothing" if loss else ""
        seen = r.get("infrastructure") or r["cells"].get(GUARD.key, {}).get("outcome", "?")
        return f"{r['id']}: {seen}{extra}"
    section("damage to the verification itself", infra, infra_text)
    section("executed without the board", [r for r in rep["mutants"] if r["state"] == "executed" and r.get("left_out")], lambda r: f"{r['id']}: {r['left_out']}")
    section("how derived files are made again for consistent mutants", sorted(rep["recipes"].items()), lambda x: f"{x[0]}: {x[1]}")
    section("not executed", [r for r in rep["mutants"] if r["state"] not in ("executed", "equivalent")], lambda r: f"{r['id']}: {r['state']}: {r['reason']}")
    section("equivalent", [r for r in rep["mutants"] if r["state"] == "equivalent"], lambda r: f"{r['id']}: {r['reason']}")
    section("operators that need a missing tool", rep["unavailable"], lambda x: f"{x['operator']}: {x['reason']}")
    section("operators without a target", rep["inapplicable"], lambda x: f"{x['operator']}: {x['reason']}")
    out += ["", "  runtime " + f"{rep['runtime']['total_s']} s; " + "; ".join(
        f"{n}: {x['executed']} runs, {x['reused']} reused, {x['runtime_s']} s" for n, x in rep["runtime"]["engines"].items())]
    out += _advice(rep)
    out += ["", "  These are counts over the mutants listed above. They say nothing about defects that were not tried."]
    return "\n".join(out)


def _advice(rep: dict) -> list:
    """The first recommendations of the report (recommend.py), observed ones before general ones; nothing for a report without them."""
    if "recommendations" not in rep:
        return []
    from .recommend import brief
    return ["", *brief(rep["recommendations"], rep.get("recommendation_notes") or [],
                       source="each with its template in the JSON report, or from `circuitique recommend` on it")]


_SAID = {"detected": "detected by", "detected_outside": "failed outside its declared scope", "withheld": "pass withheld by",
         "missed": "missed (in scope, still passes)", "false_alarm": "false alarm by", "noted": "new findings from", "error": "error in"}


def mutant_text(r: dict, title: dict) -> list:
    """One mutant of a targeted campaign: what it is, and which requirements of which check answered how."""
    out = [f"{r['id']} ({r['state']}): {r['description']}"]
    if r["state"] != "executed":
        return out + ([f"  {r['reason']}"] if r.get("reason") else [])
    by: dict = {}
    for k, c in r["cells"].items():
        o = c.get("outcome")
        if o in _SAID:
            reqs = ", ".join(c.get("requirements") or []) if o not in ("noted", "error") else ""
            by.setdefault(o, []).append(f"{reqs} ({title.get(k, k)})" if reqs else title.get(k, k))
    out += [f"  {_SAID[o]}: {'; '.join(by[o])}" for o in _SAID if o in by]
    if len(out) == 1:
        out.append("  quiet: no check raised anything" if r["category"].startswith("control") else "  no check was in scope")
    return out


def render_targeted(rep: dict, *, limit: int = 25) -> str:
    """A campaign of selected mutants. Every count is about them alone, and the text says so before any count."""
    a, st, s = rep["analysis"], rep["states"], rep["selection"]
    title = {c["key"]: c["title"] for c in rep["columns"]}
    n = rep["planned"]
    per = f"at most {rep['cap']}" if rep["cap"] else "all matching"
    engines = ", ".join(s["engines"]) + "; the checks of the other engines were not evaluated" if s["engines"] else "all"
    out = [f"Circuitique coverage: {rep['project']}, selected mutants only", "",
           "  SELECTION: " + " or ".join(" and ".join(k) for k in s["clauses"])]
    out += [f"    target {t['name']}" + (f": {t['text']}" if t["text"] else "") for t in s["named"]]
    out += [f"  engines run: {engines}",
            f"  COUNTS ARE ABOUT {'THIS MUTANT' if n == 1 else f'THESE {n} MUTANTS'} ONLY. They are not the coverage of the project and say nothing "
            "about what was not selected."]
    if rep["cancelled"]:
        out.append("  CANCELLED before all mutants were run; the numbers cover the executed ones only")
    if not rep["originals_unchanged"]:
        out.append("  WARNING: files of the project changed while the campaign ran")
    out += [f"  of these, design and consistency defects: {a['defects_detected']} of {a['defects_executed']} executed made a requirement in scope fail; "
            f"{len(a['detected_only_outside'])} more only one outside its declared scope, {a['withheld_only']} more only had passes withheld",
            f"  controls among them: {len(a['controls_with_false_alarm'])} of {a['controls_executed']} raised a false alarm",
            f"  mutants: {n} made, {st['executed']} executed, {st['equivalent']} equivalent, {st['invalid']} invalid, {st['unavailable']} unavailable, "
            f"{st['error']} error, {st['cancelled']} cancelled (seed {rep['seed']}, {per} per operator)",
            "", "  operator                    targets  matched  made"]
    out += [f"  {x['operator']:<26}  {x['targets']:>7}  {x['matched']:>7}  {x['made']:>4}" for x in s["operators"] if x["matched"]]
    if s["unmatched_operators"]:
        out.append(f"  {len(s['unmatched_operators'])} operator(s) made no mutant for this selection (reasons in the JSON report)")
    out += [f"  {u['selector']} selected no mutant: {u['reason']}" for u in s.get("unused_values") or []]
    out += baseline_text(rep, limit)
    out += ["", f"  2. The selected mutants ({n})"]
    for r in rep["mutants"][:limit * 4]:
        out += ["    " + x for x in mutant_text(r, title)]
    if n > limit * 4:
        out.append(f"    ... {n - limit * 4} more in the JSON report")
    groups: dict = {}
    for g in a["parts"]["gaps"]:
        groups.setdefault((g["where"], g["aspect"]), []).append(g)
    out += ["", f"  3. Facts of the selected parts that nothing noticed ({len(groups)})"]
    out += ["    " + gap_text(sorted({g["part"] for g in v}), aspect, where, {
        "unnoticed": sorted({m for g in v for m in g["mutants"]}), "noticed": sorted({m for g in v for m in g["noticed"]}),
        "withheld": range(sum(g["withheld"] for g in v))}, rep["baseline"]["stated"]) for (where, aspect), v in sorted(groups.items())[:limit]]
    if not groups:
        out.append("    none" if a["parts"]["table"] else "    no executed mutant changes a single part, so this says nothing")
    quiet = [r for r in a["requirements"] if r["state"].startswith("never") and r["in_scope_mutants_of_its_check"]]
    if quiet:
        out += ["", f"  requirements whose check was in scope of some of these mutants, and that failed on none of them ({len(quiet)})"]
        out += [f"    {r['id']} ({title[r['check']]}; {r['in_scope_mutants_of_its_check']} of these mutants in scope of its check)" for r in quiet[:limit]]
    out += ["", "  4. Checks and mutants", "    D detected, n noted, w withheld, M missed in scope, o detected outside declared scope, . out of scope,",
            "    b blind (no input changed), - not evaluated, u unavailable, E error, ! false alarm, q quiet; numbers count mutants", ""]
    out += _matrix(rep["mutants"], rep["columns"])
    out += _advice(rep)
    out += ["", "  These counts are about the selected mutants listed above. They say nothing about the rest of the design or about defects that were "
            "not tried."]
    return "\n".join(out)


# ---- command line

def exit_code(rep: dict) -> int:
    """0 everything stated was evaluated, 3 not everything could be, 1 the project changed meanwhile (see the module text)."""
    from .cli import EXIT_FAIL, EXIT_INCOMPLETE, EXIT_OK
    if not rep["originals_unchanged"]:
        return EXIT_FAIL
    # requirements of engines that were not run (--engine) were not evaluated either
    whole = not rep["baseline"]["not_passing"] and not rep["baseline"].get("not_run") and any(c["passing"] for c in rep["columns"]) and \
        rep["states"]["executed"] and not rep["cancelled"]
    return EXIT_OK if whole else EXIT_INCOMPLETE


def cmd_coverage(args) -> int:
    from ..cli import _refuse_output_over_input, _write_line
    from ..report import write_json
    from .cli import _guard_outputs
    project = load_project(args.project)
    _guard_outputs(project, [args.json])
    if args.checkpoint:      # appended to, if it is one (see Checkpoint), so it may exist
        _refuse_output_over_input([args.checkpoint], [p for p in (project.path, project.intent_path, *project.artifacts.values()) if p and os.path.exists(p)])
    selection = build_selection(args.select, args.target, args.engine, (project.coverage or {}).get("targets"))
    # with a selection every matching target is made, unless a limit is asked for
    cap = args.max_per_operator if args.max_per_operator is not None else 0 if selection is not None and selection.selects else 4
    cancel = threading.Event()

    def progress(done, total, id, state):
        if sys.stderr.isatty():
            print(f"\r{done}/{total} {id[:50]:<50}", end="" if done < total else "\n", file=sys.stderr, flush=True)
    with Signals(cancel):
        rep = run_coverage(project, seed=args.seed, cap=cap, workers=args.workers, categories=args.category, cancel=cancel,
                           timeout=args.timeout, progress=progress, checkpoint=args.checkpoint, outputs=[args.json], selection=selection)
    _write_line(render_text(rep))
    if args.json:
        write_json(args.json, rep)
    return exit_code(rep)


def add_coverage_command(sub) -> None:
    import argparse
    from .cli import _seconds

    def count(text: str) -> int:
        if not text.isdecimal() or not int(text) <= 100000:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number between 0 and 100000")
        return int(text)

    def workers(text: str) -> int:
        if not text.isdecimal() or not 1 <= int(text) <= 32:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number between 1 and 32")
        return int(text)
    c = sub.add_parser("coverage", help="mutate copies of the project and report which checks notice which defects",
                       epilog="Exit code: 0 every stated requirement passes on the unmutated project and was evaluated; 3 some do not (or nothing could be "
                              "executed, or it was cancelled, or --engine left some unevaluated), so the report is incomplete; 1 files of the project "
                              "changed meanwhile; 2 not started "
                              "(also when a selector names nothing the project has, or the selection matches no mutation). Selector keys: "
                              + ", ".join(KEYS) + "; values are globs, separated by commas.")
    c.add_argument("project", help="project YAML")
    c.add_argument("--seed", type=count, default=0, help="chooses the targets when an operator has more than the limit (default 0)")
    c.add_argument("--max-per-operator", type=count, default=None, metavar="N",
                   help="targets per operator (default 4; 0 = all; with --select or --target all matching)")
    c.add_argument("--select", action="append", metavar="KEY=V[,V]", help="make only the mutants that match (repeatable; all must hold), "
                   "for example part=R10,C10 or operator=value_x10")
    c.add_argument("--target", action="append", metavar="NAME", help="a selection named in the project file's coverage section (repeatable)")
    c.add_argument("--engine", action="append", metavar="NAME", help="run only this engine (repeatable); the checks of the others are not evaluated")
    c.add_argument("--category", action="append", choices=CATEGORIES, help="only this category (repeatable)")
    c.add_argument("--workers", type=workers, default=4, metavar="N", help="mutants run at the same time (default 4)")
    c.add_argument("--timeout", type=_seconds, default=60.0, metavar="S", help="limit per external process in seconds (default 60)")
    c.add_argument("--json", metavar="OUT", help="write the full report to OUT")
    c.add_argument("--checkpoint", metavar="FILE", help="append results to FILE and reuse the ones that still apply")
    c.set_defaults(func=cmd_coverage)
