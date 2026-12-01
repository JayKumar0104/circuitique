"""Which checks notice which defects: run the verification on mutants of the project and analyse the answers.

Columns are checks, not engines. A cell says what one check did about one mutant:

- ``detected``       a requirement of the check went from pass to fail;
- ``noted``          no verdict changed, but there are new findings;
- ``withheld``       a pass became not verified / indeterminate: the check refuses to vouch but diagnoses nothing. Never
                     counted as detected;
- ``missed``         the check examines this kind of defect, read a file the mutation changed, and still passes;
- ``out_of_scope``   the check does not examine this kind of defect;
- ``blind``          none of the files the check reads was changed;
- ``not_evaluated``  the project states no requirement for the check, or none that passes on the unmutated project;
- ``unavailable``    the tool is missing; ``error``: the run itself failed.

On controls a failing requirement is a ``false_alarm`` and an unchanged verdict is ``quiet``. Everything is a count over the
mutants that were executed; nothing is extrapolated to defects that were not.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy as _copy
from dataclasses import dataclass
import hashlib
import json
import os
import re
import tempfile
import threading
import time

from ..model import LoadError
from . import mutators
from .engines.base import Engine, find_executable
from .evidence import assess, code_digest
from .model import EngineResult, Status, Verdict
from .mutators import CATEGORIES, Bench, Copy, Interrupted, Invalid, Mutation, Unavailable, tree_hashes
from .project import ROLES, Project, hash_path
from .registry import all_engines, engines_by_kind
from .runner import run_project

FORMAT = 1
OUTCOMES = ("detected", "noted", "withheld", "missed", "out_of_scope", "blind", "not_evaluated", "unavailable", "error")
DEFECTS = ("design", "inconsistency")


@dataclass(frozen=True)
class Column:
    """A check. ``aspects`` and ``categories`` say what it is meant to examine, ``roles`` what it reads (used when a result
    does not say itself), ``tools`` which external program it rests on."""

    key: str
    title: str
    kinds: tuple          # requirement kinds; a trailing "*" matches any ending
    aspects: tuple
    roles: tuple
    categories: tuple = DEFECTS
    tools: tuple = ()
    findings: tuple = ()  # prefixes of the finding kinds that belong to it, when they differ from its requirement kinds


# A check that only compares artifacts with each other is not meant to notice a defect that is in all of them, so its
# categories are limited to "inconsistency". If it fails on a design defect anyway, that counts as detected.
_INCONSISTENCY = ("inconsistency",)
COLUMNS = (
    Column("structural_netlist", "structural netlist", ("structure.netlist",), ("value", "connectivity", "footprint"), ("spec", "netlist")),
    Column("structural_board", "structural board", ("structure.board",), ("connectivity", "footprint"), ("spec", "netlist", "board"), _INCONSISTENCY),
    Column("erc", "ERC", ("erc.*",), ("connectivity",), ("schematic",), tools=("kicad-cli",)),
    Column("drc", "DRC", ("drc.*",), ("connectivity", "geometry", "footprint"), ("board", "schematic"), tools=("kicad-cli",),
           findings=("drc.*", "unconnected.*", "parity.*")),
    Column("currency", "export currency", ("artifact.*",), ("freshness",), tuple(ROLES), _INCONSISTENCY, ("kicad-cli",),
           ("netlist_stale", "bom_stale", "placement_stale", "fabrication_stale")),
    Column("deck", "deck cross-check", ("sim.deck_matches_kicad",), ("connectivity", "value"), ("schematic", "netlist"), _INCONSISTENCY, ("kicad-cli",)),
    Column("simulation", "simulation", ("sim.*",), ("value", "connectivity", "population"), ("netlist",), tools=("ngspice",)),
    Column("ratings", "ratings", ("rating.*",), ("rating",), ("netlist",), tools=("ngspice",)),
    Column("statistics", "statistics", ("stat.*", "fault.*"), ("value",), ("netlist",), tools=("ngspice",)),
    Column("bom", "BOM consistency", ("mfg.bom_consistency",), ("value", "footprint", "population"), ("bom", "netlist"), _INCONSISTENCY),
    Column("bom_intent", "BOM intent", ("mfg.bom_intent",), ("value", "footprint", "population", "rating"), ("bom",)),
    Column("placement", "placement", ("mfg.placement*",), ("position", "orientation", "population"), ("placement", "board"), _INCONSISTENCY),
    Column("mechanical", "mechanical", ("mfg.orientation", "mfg.edge", "mfg.board_size", "mfg.keepout"), ("position", "orientation", "geometry"), ("board",)),
    Column("fabrication", "fabrication files", ("mfg.fab*",), ("files", "geometry"), ("gerbers", "drill", "board", "ipc356"), _INCONSISTENCY),
)
GUARD = Column("evidence_guard", "evidence guard", (), ("intent", "evidence"), (), ("infrastructure",))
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
        items.append((role, hash_path(p) if p else None))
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


@dataclass
class Baseline:
    report: dict
    engines: dict            # name -> Replay
    columns: list            # Column, in order, only those with a requirement
    by_req: dict             # requirement id -> Column
    reqs: dict               # requirement id -> result dict
    engine_of: dict          # requirement id -> engine name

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


def read_roles(col: Column, rid: str, result: dict, base: Baseline) -> set:
    """What one requirement rests on: stated by its result, else by the kind or the column, as far as the engine read it."""
    stated = {r for x in (base.reqs[rid], result) for r in (x.get("scope") or {}).get("inputs") or ()}
    if stated:
        return stated
    kind = base.reqs[rid]["kind"]
    roles = set(KIND_ROLES.get(kind) or col.roles)
    eng = base.engines.get(base.engine_of.get(rid))
    return roles & set(eng.result.inputs) if eng is not None and eng.result is not None and eng.result.inputs else roles


def judge(m: Mutation, col: Column, base: Baseline, rep: dict, changed, engines: dict, *, timed_out: bool = False) -> dict:
    """One cell of the matrix."""
    control = m.category.startswith("control")
    rids = [r for r, c in base.by_req.items() if c.key == col.key]
    if not rids:
        return {"outcome": "not_evaluated", "detail": "the project states no requirement for this check"}
    passing = base.passing(col)
    if not passing:
        st = {base.reqs[r]["status"] for r in rids}
        if st == {"unavailable"}:
            return {"outcome": "unavailable", "detail": "the tool is not available"}
        return {"outcome": "not_evaluated", "detail": "no requirement of this check passes on the unmutated project"}
    now = {r["id"]: r for r in rep["requirements"]}
    failed = [r for r in passing if r in now and now[r]["verdict"] == "fail"]
    if failed:
        return {"outcome": "false_alarm" if control else "detected", "requirements": failed, "detail": now[failed[0]]["reason"][:200]}
    present = [r for r in passing if r in now]
    other = [r for r in present if now[r]["verdict"] != "pass"]
    if other:
        r0 = now[other[0]]
        reason = r0["reason"][:200]
        status = r0["status"]
        if timed_out or any(now[r]["status"] in ("timeout", "cancelled") for r in other) or "internal error" in reason:
            out = "error"
        elif status == "unavailable" and m.tool is None:
            out = "unavailable"
        else:
            out = "withheld"
        return {"outcome": out, "requirements": other, "detail": reason}
    if not present:
        return {"outcome": "not_evaluated", "detail": "its requirement is not in the mutated intent file"}
    old = {finding_key(f) for f in base.report["findings"]}
    failing_engines = {base.engine_of.get(r) for r, x in now.items() if x["verdict"] == "fail"}
    # an error that made another requirement of the same engine fail says nothing about this check
    new = [f for f in rep["findings"] if finding_key(f) not in old and col.key in _finding_columns(f, base)
           and (f["severity"] != "error" or f["engine"] not in failing_engines)]
    if new:
        return {"outcome": "noted", "detail": f"{len(new)} new finding(s), first: {new[0]['message'][:150]}", "findings": len(new)}
    if control:
        return {"outcome": "quiet"}
    if m.tool is not None:
        if m.tool not in col.tools:
            return {"outcome": "out_of_scope"}
        calls = sum(e.calls for r in present for e in [engines.get(base.engine_of[r])] if e)
        if not calls and "missing" not in m.notes:
            return {"outcome": "blind", "detail": "the check did not start the tool"}
        return {"outcome": "missed", "requirements": present, "detail": "passes although the tool did not work"}
    scoped = m.based_on.category if m.based_on is not None else m.category
    if scoped not in col.categories or not set(m.aspects) & set(col.aspects):
        return {"outcome": "out_of_scope"}
    read = set().union(*(read_roles(col, r, now[r], base) for r in present))
    if not read & set(changed) or all(engines[base.engine_of[r]].replayed for r in present if base.engine_of[r] in engines):
        return {"outcome": "blind", "detail": f"reads {', '.join(sorted(read)) or 'nothing declared'}"}
    return {"outcome": "missed", "requirements": present}


class Campaign:
    """Everything needed to run one mutant."""

    def __init__(self, bench: Bench, engines, *, timeout: float, limit: float, cancel, columns=COLUMNS):
        self.bench, self.engines, self.timeout, self.limit = bench, engines, timeout, limit
        self.cancel = cancel or threading.Event()
        self.columns = columns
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
        rep = run_project(self.bench.base.project, engines=list(wrapped.values()), timeout=self.timeout, cancel=self.cancel)
        table = engines_by_kind(self.engines)
        by_req = {r["id"]: column_of(r["kind"], self.columns) for r in rep["requirements"]}
        used = {c.key: c for c in by_req.values()}
        cols = [c for c in self.columns if c.key in used] + [used[k] for k in sorted(used) if k.startswith("other:")]
        slow = [r["id"] for r in rep["requirements"] if r["status"] == "timeout"]
        if slow:
            raise LoadError(f"the unmutated project did not finish within the time limit ({', '.join(slow[:5])}); raise --timeout")
        return Baseline(rep, wrapped, cols, by_req, {r["id"]: r for r in rep["requirements"]},
                        {r["id"]: table[r["kind"]].name for r in rep["requirements"] if r["kind"] in table})

    def new_copy(self) -> Copy:
        with self.lock:
            self.n += 1
            n = self.n
        return self.bench.copy(os.path.join(self.bench.workdir, f"m{n}"))

    def verify(self, project: Project, *, force=(), log=None, fresh=False, only=None):
        dl = Deadline(self.limit, self.cancel)
        eng = {e.name: Replay(e, self.base.engines[e.name], force=force is True or e.name in (force or ()), log=log, fresh_probe=fresh)
               for e in self.engines}
        rep = run_project(project, engines=list(eng.values()), timeout=self.timeout, cancel=dl, only=only)
        return rep, eng, dl

    def run(self, m: Mutation) -> dict:
        """Make, witness and judge one mutant. Never raises for a problem of the mutant itself."""
        rec = {**m.info(), "state": "executed", "reason": "", "changed": [], "observed": [], "cells": {}, "verdicts": {}, "engines": {}}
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
            rec["reason"], rec["observed"] = w.reason, copy.observed[:6]
            rec["parts"] = list(m.parts or copy.touched)
            if w.state != "valid":
                rec["state"] = w.state
                return rec
            if m.status_only:
                rec["cells"] = {c.key: {"outcome": "out_of_scope"} for c in self.base.columns}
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

    def _evaluate(self, m: Mutation, copy: Copy, rec: dict) -> None:
        saved: dict = {}
        log = before = None
        refused = False
        force: object = ()
        if m.env is not None:
            d = copy.root + "-tool"
            owned = mutators.owned_directory(self.bench.workdir)
            env = m.env(d, owned)
            log = os.path.join(d, "calls.log")
            force = {self.base.engine_of[r] for r, c in self.base.by_req.items() if m.tool in c.tools and r in self.base.engine_of}
            saved = {k: os.environ.get(k) for k in env}
            # only while no other mutant runs: these mutants are executed one at a time. The runner's scratch directory goes
            # into the owned directory, because that is the only place where a stand-in may change a file.
            os.environ.update(env)
            before, tempfile.tempdir = tempfile.tempdir, owned
        elif m.operator == "control_none" or {"intent", "project file"} & set(rec["changed"]):
            force = True
        try:
            rep, eng, dl = self.verify(copy.project, force=force, log=log, fresh=m.env is not None)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            if m.env is not None:
                tempfile.tempdir = before
                refused = os.path.exists(os.path.join(d, "refused.log"))
                self.bench.discard(d)
                self.bench.discard(owned)
        if self.cancel.is_set():
            rec["state"], rec["reason"] = "cancelled", "the campaign was cancelled"
            return
        rec["verdicts"] = {r["id"]: r["verdict"] for r in rep["requirements"]}
        rec["engines"] = {n: {"replayed": e.replayed, "status": next((x["status"] for x in rep["engines"] if x["engine"] == n), "not_run"),
                              "runtime_s": next((x["runtime_s"] for x in rep["engines"] if x["engine"] == n), 0.0)} for n, e in eng.items()}
        if refused:
            rec["state"], rec["reason"] = "error", "the stand-in tool refused a call outside the campaign's directory"
            return
        if dl.expired:
            rec["state"], rec["reason"] = "error", f"not finished within {self.limit:g} s"
            return
        for c in self.base.columns:
            rec["cells"][c.key] = judge(m, c, self.base, rep, rec["changed"], eng)
        if not m.category.startswith("control"):
            rec["cells"][GUARD.key] = self._guard(m, copy, rec)
        if m.category == "infrastructure":
            rec["infrastructure"] = self._infra(m, rec)

    def _guard(self, m: Mutation, copy: Copy, rec: dict) -> dict:
        """What the status command would say about the unmutated project's report next to the mutated files."""
        if m.category != "infrastructure" or m.tool is not None:
            return {"outcome": "out_of_scope"}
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
            return {"outcome": "blind", "detail": "no evidence rests on this file"}
        if hit < total:
            return {"outcome": "missed", "detail": f"{total - hit} of {total} engine report(s) still count as valid"}
        # a changed intent or specification is reported, but nothing says that the change is wrong
        return {"outcome": "detected" if m.status_only else "noted", "detail": "; ".join(why)[:200]}

    def _infra(self, m: Mutation, rec: dict) -> str:
        """failing | withheld | reported | silent: what a user would see of a defect in the verification itself."""
        cells = [c["outcome"] for k, c in rec["cells"].items() if k != GUARD.key]
        if "detected" in cells:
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
            rep, _eng, dl = self.verify(copy.reload(), force=True, only={self.base.engine_of[r] for r in hurt})
            if dl.is_set() or any(r["status"] in ("timeout", "cancelled") for r in rep["requirements"] if r["id"] in hurt):
                return None
            return {r["id"]: r["verdict"] for r in rep["requirements"] if r["id"] in hurt}
        except (Unavailable, Invalid, Interrupted, LoadError, ValueError, OSError, KeyError):
            return None
        finally:
            copy.cleanup()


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
        if path and os.path.exists(path):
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
        with self.lock, open(self.path, "a+b") as fh:
            if fh.tell():
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    fh.write(b"\n")
            fh.write(line.encode())


# ---- analysis (pure: from records to counts)

def _ids(recs) -> list:
    return [r["id"] for r in recs]


# what to add, by the artifact that is wrong and by aspect
SUGGEST = {
    "design": {
        "value": "state the value in the specification, or add a requirement that depends on it",
        "connectivity": "state the pins in the specification, or add a requirement that depends on them",
        "footprint": "state the footprint in the specification",
        "population": "add a requirement that states whether the part is fitted",
        "rating": "add a rating requirement",
        "position": "add a board geometry requirement (drc.*) that covers it",
        "geometry": "add a board geometry requirement (drc.*) that covers it",
        "orientation": "state the pins in the specification, or add a requirement that depends on them",
    },
    "schematic": {"": "add artifact.netlist_current, which compares the netlist with the schematic"},
    "bom": {"": "add a BOM requirement (mfg.bom) or artifact.bom_current"},
    "placement": {"": "add a placement requirement (mfg.placement.*) or artifact.placement_current"},
    "board": {"connectivity": "add structure.board or a board rule check (drc.*)",
              "": "add requirements that the files made from the board are current (artifact.placement_current, artifact.fabrication_current)"},
    "gerbers": {"": "add a fabrication file requirement (mfg.fab.*) or artifact.fabrication_current"},
    "drill": {"": "add a fabrication file requirement (mfg.fab.*) or artifact.fabrication_current"},
}


def suggestion(where: str, aspect: str) -> str:
    d = SUGGEST.get(where, {})
    return d.get(aspect) or d.get("") or "add a requirement that depends on it"


def analyse(records: list, columns: list, base_reqs: dict, by_req: dict, facts_parts: dict, with_pins=()) -> dict:
    """Counts and lists only. ``columns`` are column keys in reporting order."""
    defects = [r for r in records if r["category"] in DEFECTS and r["state"] == "executed"]
    controls = [r for r in records if r["category"].startswith("control") and r["state"] == "executed"]
    cell = lambda r, c: r["cells"].get(c, {}).get("outcome", "not_evaluated")  # noqa: E731
    hits = {c: {r["id"] for r in defects if cell(r, c) == "detected"} for c in columns}
    everything = set().union(*hits.values()) if hits else set()

    per = {}
    for c in columns:
        n = {o: sum(1 for r in defects if cell(r, c) == o) for o in OUTCOMES}
        examined = n["detected"] + n["noted"] + n["withheld"] + n["missed"]
        per[c] = {"detected": n["detected"], "in_scope": examined, "counts": n,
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
                for r in defects if r["id"] not in everything]
    classes: dict = {}
    for r in defects:
        d = classes.setdefault((r["category"], r["defect_class"]), {"mutants": 0, "detected": 0, "withheld_only": 0, "scope": set()})
        d["mutants"] += 1
        d["detected"] += r["id"] in everything
        d["withheld_only"] += r["id"] not in everything and any(cell(r, c) == "withheld" for c in columns)
        d["scope"] |= {c for c in columns if cell(r, c) in ("detected", "noted", "withheld", "missed")}
    class_rows = [{"category": k[0], "defect_class": k[1], "mutants": d["mutants"], "detected": d["detected"], "withheld_only": d["withheld_only"],
                   "checks_in_scope": [c for c in columns if c in d["scope"]]} for k, d in sorted(classes.items())]

    reqs = []
    for rid, x in base_reqs.items():
        if x["verdict"] != "pass":
            reqs.append({"id": rid, "check": by_req[rid], "baseline": x["verdict"], "state": "not passing on the unmutated project", "failed_on": []})
            continue
        fails = _ids(r for r in defects if r["verdicts"].get(rid) == "fail")
        c = by_req[rid]
        scoped = sum(1 for r in defects if cell(r, c) in ("detected", "noted", "withheld", "missed"))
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
        "controls_executed": len(controls),
        "controls_with_false_alarm": _ids(r for r in controls if any(cell(r, c) == "false_alarm" for c in columns)),
        "checks": per, "overlap": overlap, "fixed_order": order, "greedy_cover": greedy, "residual": residual,
        "defect_classes": class_rows,
        "classes_without_a_check": [f"{x['category']}: {x['defect_class']}" for x in class_rows if not x["checks_in_scope"]],
        "requirements": reqs, "same_detections": twins, "covered_by_another_check": covered_by,
        "parts": part_table(defects, columns, facts_parts, with_pins),
    }


def gap_text(parts: list, aspect: str, where: str, d: dict) -> str:
    """Factual wording: what was tried, that nothing failed, and what could be added."""
    place = " (consistent in every artifact)" if where == "design" else f" in the {where} only"
    n = len(d["unnoticed"])
    held = f"; in {len(d['withheld'])} of them a pass was withheld without a diagnosis" if d["withheld"] else ""
    some = f"{n} of {n + len(d['noticed'])} executed changes" if d["noticed"] else f"none of the {n} executed change(s)" if n > 1 else "the executed change"
    verb = "were noticed by no check" if d["noticed"] else "was noticed by any check" if n > 1 else "was noticed by no check"
    return f"{', '.join(parts)}: {some} of {aspect}{place} {verb}{held}; {suggestion(where, aspect)}"


def part_table(defects: list, columns: list, facts_parts: dict, with_pins=()) -> dict:
    """Per part and aspect: which checks demonstrably noticed a change to it, and which facts nothing noticed.

    Only mutants of a single part (or of one BOM row, which stands for all parts in it) are evidence about a part."""
    rows: dict = {}
    for r in defects:
        if len(r["parts"]) != 1 and r["where"] != "bom":
            continue
        aspects = [a for a in r["aspects"] if a != "freshness"] or list(r["aspects"])
        for p in r["parts"]:
            d = rows.setdefault((p, aspects[0], r["where"]), {"noticed": {}, "unnoticed": [], "withheld": []})
            by = [c for c in columns if r["cells"].get(c, {}).get("outcome") == "detected"]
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
                         "withheld": len(d["withheld"]), "suggest": suggestion(where, a), "text": gap_text([p], a, where, d)})
    untested = []
    for p, f in sorted(facts_parts.items()):
        want = (["connectivity"] if p in with_pins else []) + ["footprint"] + ([] if "property:exclude_from_bom" in f else ["population"]) + (["value"] if re.match(r"[RCL]\d", p) else []) + (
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


def run_coverage(project: Project, *, seed: int = 0, cap: int = 4, workers: int = 4, engines=None, categories=None, operators=None,
                 timeout: float = 60.0, mutant_limit: float = 900.0, progress=None, cancel: threading.Event | None = None,
                 checkpoint: str | None = None, columns=COLUMNS, sensitivity_cap: int = 3) -> dict:
    """Mutate ``project`` and report, as plain data, what each check noticed. The project's own files are only read.

    ``cap`` limits the targets per operator (0: all). ``checkpoint`` names a JSON-lines file that results are appended to and
    reused from when nothing they rest on has changed. ``progress`` is called as progress(done=, total=, id=, state=)."""
    engines = all_engines() if engines is None else engines
    say = progress or (lambda **k: None)
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="circuitique-coverage-") as work:
        plan = mutators.generate(project, workdir=work, seed=seed, cap=cap, categories=categories, operators=operators, tools=_tools(engines),
                                 timeout=max(timeout, 120.0))
        camp = Campaign(plan.bench, engines, timeout=timeout, limit=mutant_limit, cancel=cancel, columns=columns)
        camp.by_id = {m.id: m for m in plan.mutations}
        store = Checkpoint(checkpoint, camp.identity)
        done = [0]
        total = len(plan.mutations)

        def one(m: Mutation) -> dict:
            rec = store.get(m.id)
            if rec is None:
                if camp.cancel.is_set():
                    rec = {**m.info(), "state": "cancelled", "reason": "the campaign was cancelled", "cells": {}, "verdicts": {}, "engines": {},
                           "changed": [], "observed": [], "runtime_s": 0.0}
                else:
                    rec = camp.run(m)
                    if settled(rec):
                        store.put(m.id, rec)
            with camp.lock:
                done[0] += 1
                say(done=done[0], total=total, id=m.id, state=rec["state"])
            return rec

        together = [m for m in plan.mutations if m.env is None]
        with ThreadPoolExecutor(max(1, workers)) as pool:
            got = dict(zip([m.id for m in together], pool.map(one, together)))
        for m in plan.mutations:     # tool substitutions change the process environment: one at a time, nothing beside them
            if m.env is not None:
                got[m.id] = one(m)
        records = [got[m.id] for m in plan.mutations]
        weak = [m for m in plan.mutations if m.category == "infrastructure" and m.where == "intent" and got[m.id]["state"] == "executed"]

        def loss(m: Mutation) -> dict:
            key = f"loss:{m.id}:{hashlib.sha256(json.dumps(sorted(got)).encode()).hexdigest()[:16]}:{sensitivity_cap}"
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
        base = camp.base
        keys = [c.key for c in base.columns]
        analysis = analyse(records, keys, base.reqs, {r: c.key for r, c in base.by_req.items()}, facts, pinned)
        states = {s: sum(1 for r in records if r["state"] == s) for s in ("executed", "equivalent", "invalid", "unavailable", "error", "cancelled")}
        runtime = {}
        for n in base.engines:
            runs = [r["engines"][n] for r in records if n in r["engines"]]
            runtime[n] = {"executed": sum(1 for x in runs if not x["replayed"] and x["status"] != "not_run"), "reused": sum(1 for x in runs if x["replayed"]),
                          "runtime_s": round(sum(x["runtime_s"] for x in runs if not x["replayed"]), 3)}
        return {
            "format": FORMAT, "tool": "circuitique", "kind": "coverage", "project": project.name, "seed": seed, "cap": cap,
            "identity": camp.identity, "kicad_cli": plan.bench.kicad_version, "cancelled": camp.cancel.is_set(),
            "originals_unchanged": tree_hashes(plan.bench.root) == plan.bench.hashes,
            "columns": [{"key": c.key, "title": c.title, "aspects": list(c.aspects), "categories": list(c.categories), "roles": list(c.roles),
                         "tools": list(c.tools), "requirements": [r for r, x in base.by_req.items() if x.key == c.key], "passing": base.passing(c)}
                        for c in [*base.columns, GUARD]],
            "baseline": {"outcome": base.report["outcome"], "counts": base.report["counts"], "engines": [
                {k: e[k] for k in ("engine", "status", "version", "message")} for e in base.report["engines"]]},
            "planned": total, "states": states, "inapplicable": plan.inapplicable, "unavailable": plan.unavailable, "sampled": plan.sampled,
            "recipes": plan.recipes, "mutants": records, "analysis": analysis,
            "runtime": {"total_s": round(time.monotonic() - t0, 1), "engines": runtime},
        }


_SYM = {"detected": "D", "noted": "n", "withheld": "w", "missed": "M", "out_of_scope": ".", "blind": "b", "not_evaluated": "-",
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


def render_text(rep: dict, *, limit: int = 25) -> str:
    a = rep["analysis"]
    st = rep["states"]
    title = {c["key"]: c["title"] for c in rep["columns"]}
    out = [f"Circuitique coverage: {rep['project']}", "",
           f"  mutants: {rep['planned']} made, {st['executed']} executed, {st['equivalent']} equivalent, {st['invalid']} invalid, "
           f"{st['unavailable']} unavailable, {st['error']} error, {st['cancelled']} cancelled (seed {rep['seed']}, at most "
           f"{rep['cap'] or 'all'} per operator)",
           f"  operators without a target: {len(rep['inapplicable'])}; operators that need a missing tool: {len(rep['unavailable'])}",
           f"  design and consistency defects: {a['defects_detected']} of {a['defects_executed']} executed mutants made a requirement fail; "
           f"{a['withheld_only']} more only had passes withheld",
           f"  controls: {len(a['controls_with_false_alarm'])} of {a['controls_executed']} raised a false alarm"]
    if rep["cancelled"]:
        out.append("  CANCELLED before all mutants were run; the numbers cover the executed ones only")
    if not rep["originals_unchanged"]:
        out.append("  WARNING: files of the project changed while the campaign ran")
    out += ["", "  D detected, n noted, w withheld, M missed in scope, . out of scope, b blind (no input changed), - not evaluated,",
            "  u unavailable, E error, ! false alarm, q quiet; numbers count mutants", ""]
    out += _matrix(rep["mutants"], rep["columns"])
    out += ["", "  check                 detected  in scope  blind  only this check  false alarms  withheld on controls"]
    for c, d in a["checks"].items():
        out.append(f"  {title[c]:<20}  {d['detected']:>8}  {d['in_scope']:>8}  {d['counts']['blind']:>5}  {len(d['unique']):>15}  "
                   f"{len(d['false_alarms']):>12}  {len(d['withheld_on_controls']):>20}")
    if a["greedy_cover"]:
        out += ["", "  greedy set cover: " + ", ".join(f"{title[g['check']]} (+{g['adds']} = {g['total']})" for g in a["greedy_cover"])]
    for o in a["overlap"]:
        if o["both"] + o["only_a"] + o["only_b"]:
            out.append(f"  {title[o['a']]} / {title[o['b']]}: both {o['both']}, only the first {o['only_a']}, only the second {o['only_b']}")

    def section(head, items, fmt):
        if items:
            out.extend(["", f"  {head} ({len(items)}):", *(f"    {fmt(x)}" for x in items[:limit])])
            if len(items) > limit:
                out.append(f"    ... {len(items) - limit} more in the JSON report")
    section("not detected by any check", a["residual"], lambda x: f"{x['id']}: {x['description']} [{x['kind']}]")
    section("defect classes no check examines", a["classes_without_a_check"], str)
    section("false alarms", a["controls_with_false_alarm"], str)
    section("requirements that never failed on an executed mutant (possibly vacuous, possibly not exercised)",
            [r for r in a["requirements"] if r["state"].startswith("never")],
            lambda r: f"{r['id']} ({title[r['check']]}; {r['in_scope_mutants_of_its_check']} mutants in scope of this check)")
    section("requirements with identical detections", a["same_detections"], lambda x: f"{x['a']} and {x['b']} ({x['mutants']} mutants)")
    groups: dict = {}
    for g in a["parts"]["gaps"]:
        groups.setdefault((g["where"], g["aspect"]), []).append(g)
    section("verification gaps", sorted(groups.items()), lambda kv: gap_text(sorted({g["part"] for g in kv[1]}), kv[0][1], kv[0][0], {
        "unnoticed": sorted({m for g in kv[1] for m in g["mutants"]}), "noticed": sorted({m for g in kv[1] for m in g["noticed"]}),
        "withheld": range(sum(g["withheld"] for g in kv[1]))}))
    section("parts with facts no executed mutant changed", a["parts"]["untested"], lambda x: f"{x['part']}: {', '.join(x['aspects'])}")
    infra = [r for r in rep["mutants"] if r["category"] == "infrastructure" and r["state"] == "executed"]

    def infra_text(r):
        loss = r.get("sensitivity_loss")
        extra = f"; of {len(loss['tried'])} defects tried again {len(loss['lost'])} are no longer noticed by {', '.join(loss['requirements']) or 'it'}, " \
                f"{len(loss['undetected_now'])} by nothing" if loss else ""
        seen = r.get("infrastructure") or r["cells"].get(GUARD.key, {}).get("outcome", "?")
        return f"{r['id']}: {seen}{extra}"
    section("damage to the verification itself", infra, infra_text)
    section("how derived files are made again for consistent mutants", sorted(rep["recipes"].items()), lambda x: f"{x[0]}: {x[1]}")
    section("not executed", [r for r in rep["mutants"] if r["state"] not in ("executed", "equivalent")], lambda r: f"{r['id']}: {r['state']}: {r['reason']}")
    section("equivalent", [r for r in rep["mutants"] if r["state"] == "equivalent"], lambda r: f"{r['id']}: {r['reason']}")
    section("operators that need a missing tool", rep["unavailable"], lambda x: f"{x['operator']}: {x['reason']}")
    section("operators without a target", rep["inapplicable"], lambda x: f"{x['operator']}: {x['reason']}")
    out += ["", "  runtime " + f"{rep['runtime']['total_s']} s; " + "; ".join(
        f"{n}: {x['executed']} runs, {x['reused']} reused, {x['runtime_s']} s" for n, x in rep["runtime"]["engines"].items()),
        "", "  These are counts over the mutants listed above. They say nothing about defects that were not tried."]
    return "\n".join(out)


# ---- command line

def cmd_coverage(args) -> int:
    from ..cli import _write_line
    from ..report import write_json
    from .cli import EXIT_FAIL, EXIT_INCOMPLETE, EXIT_OK, _guard_outputs
    from .project import load_project
    import sys
    project = load_project(args.project)
    _guard_outputs(project, [args.json, args.checkpoint])

    def progress(done, total, id, state):
        if sys.stderr.isatty():
            print(f"\r{done}/{total} {id[:50]:<50}", end="" if done < total else "\n", file=sys.stderr, flush=True)
    rep = run_coverage(project, seed=args.seed, cap=args.max_per_operator, workers=args.workers, categories=args.category,
                       timeout=args.timeout, progress=progress, checkpoint=args.checkpoint)
    _write_line(render_text(rep))
    if args.json:
        write_json(args.json, rep)
    if not any(c["passing"] for c in rep["columns"]):
        return EXIT_INCOMPLETE
    return EXIT_FAIL if not rep["originals_unchanged"] else EXIT_OK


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
    c = sub.add_parser("coverage", help="mutate copies of the project and report which checks notice which defects")
    c.add_argument("project", help="project YAML")
    c.add_argument("--seed", type=count, default=0, help="chooses the targets when an operator has more than the limit (default 0)")
    c.add_argument("--max-per-operator", type=count, default=4, metavar="N", help="targets per operator (default 4; 0 = all)")
    c.add_argument("--category", action="append", choices=CATEGORIES, help="only this category (repeatable)")
    c.add_argument("--workers", type=workers, default=4, metavar="N", help="mutants run at the same time (default 4)")
    c.add_argument("--timeout", type=_seconds, default=60.0, metavar="S", help="limit per external process in seconds (default 60)")
    c.add_argument("--json", metavar="OUT", help="write the full report to OUT")
    c.add_argument("--checkpoint", metavar="FILE", help="append results to FILE and reuse the ones that still apply")
    c.set_defaults(func=cmd_coverage)
