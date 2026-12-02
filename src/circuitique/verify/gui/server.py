"""``circuitique gui``: a browser application served to this machine only.

The server binds the loopback interface, answers only requests that carry the session's random token and the right Host and
Origin, reads nothing outside the directory tree it was started in, and writes only the project, intent and specification
file being edited (atomically, with a backup, refused if the file changed on disk meanwhile) and reports in ``.circuitique``.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import tempfile
import threading
import time

from ... import __version__
from ...model import LoadError, decode_input, read_input
from ...netlist import load_netlist
from ...provenance import utc_now
from .. import html_report
from ..cli import load_report, report_text, status_of
from ..evidence import code_digest, snapshot
from ..mutators import CATEGORIES
from ..kicad_cli import _COMPANIONS as COMPANIONS, _TABLES as TABLES
from ..project import (DIR_ROLES, ROLES, Project, hash_path, library_files, lineage, load_project, parse_intent, parse_project, require_regular,
                       rule_files,
                       sheet_files)
from ..quantity import show
from ..registry import all_engines
from ..recommend import targeted
from ..runner import CURRENCY, run_project
from ..selection import SelectionError, build as build_selection
from . import kinds, spec_tools

MAX_BODY = 2 * 1024 * 1024
STATIC = {"/": ("index.html", "text/html"), **{f"/{n}": (n, t) for n, t in (
    ("report.css", "text/css"), ("app.css", "text/css"), ("charts.js", "text/javascript"), ("app.js", "text/javascript"),
    ("editors.js", "text/javascript"), ("runs.js", "text/javascript"))}}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
STORE = ".circuitique"
_REPORT = re.compile(r"(verify|coverage)-[0-9]{8}T[0-9]{6}Z(-[0-9]+)?\.json\Z")
_PROBLEM = re.compile(r"(requirement|scenario|model|component|tolerance) ([^\s:]+):? ?(.*)", re.S)
_SECTION = {"requirement": "requirements", "scenario": "scenarios", "model": "models", "component": "components", "tolerance": "tolerances"}
_FIELD = re.compile(r"(?:missing '?|unknown key '?)?([a-z_]+)'?")
_NAMES = (("bom", "bom", (".csv",)), ("assembly", "placement", (".csv",)), ("cpl", "placement", (".csv",)), ("placement", "placement", (".csv", ".pos")),
          ("pos", "kicad_pos", (".csv", ".pos")))
_EXT = {".kicad_sch": "schematic", ".kicad_pcb": "board", ".kicad_pro": "project", ".net": "netlist", ".ipc": "ipc356", ".d356": "ipc356"}
_PLOTS = (".gbr", ".gtl", ".gbl", ".gts", ".gko", ".gm1", ".gbrjob")


class Refused(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def etag(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "absent"


class Job:
    """One run in the background. At most one exists at a time."""

    def __init__(self, kind: str):
        self.id, self.kind, self.state, self.error, self.report = secrets.token_hex(8), kind, "running", "", None
        self.cancel, self.log, self.done, self.total, self.t0, self.t1 = threading.Event(), [], 0, 0, time.monotonic(), None
        self.thread: threading.Thread | None = None

    def view(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state, "error": self.error, "report": self.report, "done": self.done, "total": self.total,
                "cancelling": self.cancel.is_set() and self.state == "running", "log": self.log[-60:], "seconds": round((self.t1 or time.monotonic()) - self.t0, 1)}


class App:
    """What the browser can ask for. Every ``do_`` method is one API call: JSON object in, JSON object out."""

    def __init__(self, path: str = ".", engines=None):
        full = os.path.realpath(path)
        if not os.path.exists(full):
            raise LoadError(f"{path} does not exist")
        self.root = full if os.path.isdir(full) else os.path.dirname(full)
        self.engines = engines or all_engines
        self.lock, self.job, self.caps, self.current, self._private = threading.RLock(), None, None, None, None
        if not os.path.isdir(full):
            load_project(full)
            self.current = full
        else:
            found = [f["path"] for f in self._scan()["files"] if f["role"] == "circuitique_project"]
            self.current = self.inside(found[0]) if len(found) == 1 else None

    # ---- files

    def inside(self, rel: str) -> str:
        """Absolute path of ``rel``; refused unless it is inside the directory tree after resolving links."""
        if not isinstance(rel, str) or not rel or "\0" in rel:
            raise Refused("not a file name")
        full = os.path.realpath(os.path.join(self.root, rel))
        if os.path.commonpath([full, self.root]) != self.root:
            raise Refused(f"{os.path.basename(rel)} is outside the opened directory", 403)
        return full

    def rel(self, path: str) -> str:
        return os.path.relpath(path, self.root).replace(os.sep, "/")

    def project(self) -> Project:
        if not self.current:
            raise Refused("no project is open", 409)
        obj = spec_tools.load(decode_input(read_input(self.current), self.current, "project"), "project")
        self._intent_inside(obj)
        return load_project(self.current)

    def _intent_inside(self, obj) -> None:
        """Refuse a project whose intent file is outside the opened tree, before anything of that file is read."""
        rel = obj.get("intent") if isinstance(obj, dict) else None
        if isinstance(rel, str) and rel:
            self.inside(os.path.join(os.path.dirname(self.current or ""), rel))

    def _target(self, which: str) -> str:
        """The file ``which`` names, if it may be read and written."""
        if not self.current:
            raise Refused("no project is open", 409)
        if which == "project":
            return self.inside(self.current)
        obj = spec_tools.load(decode_input(read_input(self.current), self.current, "project"), "project")
        rel = (obj.get("intent") if which == "intent" else (obj.get("artifacts") or {}).get("spec") if which == "spec" else None) if isinstance(obj, dict) else None
        if not isinstance(rel, str) or not rel:
            raise Refused(f"the project names no {'intent file' if which == 'intent' else 'specification'}; add it on the Project screen", 409)
        full = self.inside(os.path.join(os.path.dirname(self.current), rel))
        if os.path.splitext(full)[1].lower() not in (".yaml", ".yml"):
            raise Refused(f"{rel} is not a YAML file, so it is not edited here", 403)
        return full

    def _read(self, path: str) -> bytes | None:
        return read_input(path) if os.path.isfile(path) else None

    def _store(self, make: bool = True) -> str:
        d = self.inside(os.path.join(os.path.dirname(self.current or ""), STORE))
        if make:
            os.makedirs(d, exist_ok=True)
        return d

    def _checkpoint(self, project: Project) -> str:
        """Where a campaign keeps its results so far: a private directory of this server. A file inside the project could have been
        shipped with it, with results nobody computed or as a link to somewhere else."""
        if self._private is None:
            self._private = tempfile.TemporaryDirectory(prefix="circuitique-gui-")
        return os.path.join(self._private.name, hashlib.sha256(project.path.encode()).hexdigest()[:16] + ".jsonl")

    def _write(self, path: str, data: bytes, expect: str | None = None) -> None:
        """Replace ``path`` atomically. With ``expect``, only if its content still has that etag; the remaining window
        between this comparison and the replacement is a few microseconds."""
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".circuitique-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
            if expect is not None and etag(self._read(path)) != expect:
                raise Refused("not saved: the file changed on disk while it was being saved. Reload it and apply the change again.", 409)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise

    def _scan(self) -> dict:
        files, dirs, n = [], set(), 0
        for base, sub, names in os.walk(self.root):
            depth = 0 if base == self.root else self.rel(base).count("/") + 1
            sub[:] = sorted(d for d in sub if not d.startswith(".") and not d.endswith("-backups") and d != "__pycache__") if depth < 5 else []
            for f in sorted(names):
                n += 1
                low, ext = f.lower(), os.path.splitext(f)[1].lower()
                role = _EXT.get(ext) or next((r for part, r, exts in _NAMES if part in low and ext in exts), None)
                if f.startswith(".") or n > 20000:
                    continue
                if ext in _PLOTS:
                    dirs.add((self.rel(base), "gerbers"))
                elif ext in (".drl", ".xln"):
                    dirs.add((self.rel(base), "drill"))
                elif ext in (".yaml", ".yml"):
                    try:
                        require_regular(self.inside(os.path.join(base, f)))
                        with open(self.inside(os.path.join(base, f)), "rb") as fh:
                            head = fh.read(65536)
                    except (OSError, Refused, LoadError):      # a broken link, a link out of the tree, a pipe, no permission
                        continue
                    role = next((r for key, r in ((rb"circuitique_project", "circuitique_project"), (rb"circuitique_intent", "intent"), (rb"nets", "spec"))
                                 if re.search(rb"^" + key + rb"\s*:", head, re.M)), None)
                if role:
                    files.append({"path": self.rel(os.path.join(base, f)), "role": role})
        plotted = {p for p, r in dirs if r == "gerbers"}
        files += [{"path": p, "role": r} for p, r in sorted(dirs) if r == "gerbers" or p not in plotted]
        return {"files": files, "truncated": n > 20000}

    # ---- project

    def do_state(self, a) -> dict:
        out = {"version": __version__, "root": os.path.basename(self.root) or self.root, "root_path": self.root, "project": self.rel(self.current) if self.current else None,
               "job": self.job.view() if self.job else None, "roles": list(ROLES), "categories": list(CATEGORIES)}
        if self.current:
            try:
                p = self.project()
                out |= {"name": p.name, "title": p.intent.title, "requirements": len(p.intent.requirements)}
            except (LoadError, Refused) as e:
                out["error"] = str(e)
        return out

    def do_files(self, a) -> dict:
        return self._scan()

    def do_open(self, a) -> dict:
        path = self.inside(a.get("path"))
        with self.lock:
            self._idle()
            require_regular(path)
            obj = spec_tools.load(decode_input(read_input(path), path, "project"), "project")
            if not isinstance(obj, dict) or "circuitique_project" not in obj:
                raise Refused("not a Circuitique project file")
            self.current = path
        return self.do_state(a)

    def do_create(self, a) -> dict:
        arts = {r: p for r, p in (a.get("artifacts") or {}).items() if p}
        rel, name, intent = a.get("path") or "project.yaml", a.get("name"), a.get("intent")
        full = self.inside(rel)
        base = os.path.dirname(full)
        if os.path.splitext(full)[1] not in (".yaml", ".yml"):
            raise Refused("the project file needs a .yaml name")
        if not os.path.isdir(base):
            raise Refused(f"the directory of {rel} does not exist")
        obj = {"circuitique_project": "1", "name": name, "artifacts": {r: os.path.relpath(self.inside(p), base).replace(os.sep, "/") for r, p in arts.items()}}
        if intent:
            obj["intent"] = os.path.relpath(self.inside(intent), base).replace(os.sep, "/")
            if os.path.splitext(intent)[1] not in (".yaml", ".yml"):
                raise Refused("the intent file needs a .yaml name")
        have = intent and os.path.exists(self.inside(intent))
        parse_project(obj, full, intent_obj=None if have else {"circuitique_intent": "1"})
        with self.lock:
            self._idle()
            for path, text, skip in ((full, spec_tools.dump(obj) + "\n", False), (intent and self.inside(intent), "circuitique_intent: 1\nrequirements: []\n", have)):
                if path and not skip:
                    try:
                        with open(path, "x", encoding="utf-8") as fh:
                            fh.write(text)
                    except FileExistsError:
                        raise Refused(f"{self.rel(path)} already exists", 409) from None
            self.current = full
        return self.do_state(a)

    def do_artifacts(self, a) -> dict:
        p = self.project()
        rows = []
        for role, path in p.artifacts.items():
            real = os.path.realpath(path)
            ok = os.path.commonpath([real, self.root]) == self.root
            rows.append({"role": role, "path": os.path.relpath(path, p.root).replace(os.sep, "/"), "inside": ok, "exists": ok and os.path.exists(real),
                         "directory": role in DIR_ROLES, "sha256": hash_path(real) if ok else None, "derived_from": lineage(role)[1:],
                         "currency": [k for k, r in CURRENCY.items() if r == role or role == "kicad_pos" and r == "placement"],
                         "checked": [r.id for r in p.intent.requirements if (r.params.get("role", "placement") if CURRENCY.get(r.kind) == "placement" else
                                                                             CURRENCY.get(r.kind)) == role]})
        return {"name": p.name, "artifacts": rows, "intent": self.rel(p.intent_path) if p.intent_path else None}

    def do_engines(self, a) -> dict:
        eng = self.engines()
        if self.caps is None or a.get("refresh"):
            self.caps = {e.name: e.probe(None) for e in eng}
        try:
            reqs = self.project().intent.requirements if self.current else []
        except LoadError:
            reqs = []
        return {"engines": [{**self.caps[e.name].__dict__, "kinds": list(e.kinds), "requirements": [r.id for r in reqs if r.kind in e.kinds]} for e in eng],
                "unclaimed": [r.id for r in reqs if not any(r.kind in e.kinds for e in eng)]}

    # ---- editing

    def do_kinds(self, a) -> dict:
        return {"kinds": kinds.table(self.engines()), "snippets": {k: {"title": t, "help": h, "fields": f} for k, (t, h, f) in spec_tools.SNIPPETS.items()}}

    def do_read(self, a) -> dict:
        path = self._target(a.get("which"))
        data = self._read(path)
        return {"path": self.rel(path), "project": self.rel(self.current), "etag": etag(data), "text": "" if data is None else decode_input(data, path, "file").replace("\r\n", "\n"), "exists": data is not None}

    def do_check(self, a) -> dict:
        """Problems of a draft, found by the real loaders and the engines' own validation."""
        which, text = a.get("which"), _text(a)
        fatal, problems = [], []
        try:
            if which == "project":
                obj = spec_tools.load(text, "project")
                self._intent_inside(obj)
                rel = obj.get("intent") if isinstance(obj, dict) else None
                fresh = isinstance(rel, str) and not os.path.exists(os.path.join(os.path.dirname(self.current), rel))
                parse_project(obj, self.current, intent_obj={"circuitique_intent": "1"} if fresh else None)
                if fresh:
                    problems = [{"message": f"{rel} does not exist yet; write it on the Requirements screen", "section": None, "id": None, "field": "intent"}]
            elif which == "spec":
                fatal = spec_tools.spec_problems(text)
                problems = [{"message": m, "id": None, "section": None, "kind": "independence"} for m in spec_tools.independence_notes(text, self._design())]
            else:
                obj = spec_tools.load(text, "intent")
                parse_intent(obj)
                project = parse_project(spec_tools.load(decode_input(read_input(self.current), self.current, "project"), "project"), self.current, intent_obj=obj)
                for e in self.engines():
                    problems += [{**_locate(m), "engine": e.name} for m in e.validate(project)]
                known = {k for e in self.engines() for k in e.kinds}
                problems += [{"message": f"no engine evaluates requirement kind {r.kind}", "section": "requirements", "id": r.id, "field": "kind"}
                             for r in project.intent.requirements if r.kind not in known]
        except (LoadError, Refused) as e:
            fatal = [_locate(str(e))]
        return {"fatal": fatal, "problems": problems, "entries": self._entries(which, text)}

    def _entries(self, which, text) -> dict | None:
        try:
            obj = spec_tools.load(text) or {}
        except LoadError:
            return None
        out: dict = {"data": obj, "yaml": {}}
        for sec, v in (obj.items() if isinstance(obj, dict) else ()):
            pairs = v.items() if isinstance(v, dict) else [(r.get("id"), r) for r in v if isinstance(r, dict)] if isinstance(v, list) else ()
            out["yaml"][str(sec)] = {str(k): spec_tools.dump(x) for k, x in pairs}
        return out

    def do_edit(self, a) -> dict:
        """One entry of a draft changed as text. Nothing is written; the new draft and the comments it loses come back."""
        value = _unyaml(a["value"]) if a.get("value") is not None else None
        text, lost = spec_tools.edit(_text(a), str(a.get("section")), a.get("key"), value, a.get("rename"))
        return {"text": text, "lost": lost}

    def do_connect(self, a) -> dict:
        joins, values = (spec_tools.snippet(a["snippet"], a.get("fields") or {}) if a.get("snippet") else (a.get("joins") or {}, a.get("values") or {}))
        text, lost = spec_tools.connect(_text(a), joins, values)
        return {"text": text, "lost": lost}

    def do_save(self, a) -> dict:
        which, text = a.get("which"), _text(a)
        with self.lock:
            self._idle()
            if a.get("project") is not None and a["project"] != self.rel(self.current or ""):
                raise Refused("not saved: another project was opened in the meantime", 409)
            path = self._target(which)
            fatal = self.do_check({"which": which, "text": text})["fatal"]
            if fatal and (which == "project" or not a.get("anyway")):
                raise Refused(f"not saved, the file would not load: {fatal[0]['message']}", 422)
            old = self._read(path)
            if a.get("etag") != etag(old):
                raise Refused("not saved: the file changed on disk since it was loaded. Reload it and apply the change again.", 409)
            if old is not None and b"\r\n" in old:
                text = text.replace("\n", "\r\n")
            backup = None
            if old is not None:
                d = os.path.join(self._store(), "backup")
                self.inside(d)
                os.makedirs(d, exist_ok=True)
                backup = os.path.join(d, f"{os.path.basename(path)}.{_stamp()}.{etag(old)[:8]}")
                self._write(backup, old)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._write(path, text.encode("utf-8"), expect=a["etag"])
        return {"etag": etag(text.encode("utf-8")), "backup": self.rel(backup) if backup else None}

    def _design(self):
        try:
            path = self.project().artifact("netlist")
            return load_netlist(self.inside(path)) if path else None
        except (LoadError, Refused):
            return None

    def do_vocabulary(self, a) -> dict:
        """References, pin numbers and pin names of the netlist. Deliberately nothing else of it leaves this function."""
        path = self.project().artifact("netlist")
        if not path:
            raise Refused("the project names no netlist", 409)
        data = read_input(self.inside(path))
        design = load_netlist(path, data)
        out = {"parts": spec_tools.vocabulary(design), "file": os.path.basename(path), "sha256": etag(data)}
        if a.get("text") is not None:
            out["text"] = spec_tools.mark_vocabulary(_text(a), out["file"], out["sha256"], utc_now()[:10])
        return out

    # ---- runs

    def _idle(self) -> None:
        if self.job and self.job.state == "running":
            raise Refused("a run is in progress; wait for it or cancel it", 409)

    def _contained(self, p: Project) -> None:
        """Engines read what the project and the intent name, so all of it has to be inside the opened tree."""
        named = [*p.artifacts.items(), ("intent", p.intent_path)]
        named += [(f"model {k}", p.resolve(m["include"])) for k, m in p.intent.models.items() if isinstance(m, dict) and isinstance(m.get("include"), str)]
        for role, path in p.artifacts.items():
            if path and os.path.isdir(path):
                named += [(f"a file of {role}", os.path.join(base, f)) for base, dirs, names in os.walk(path) for f in [*dirs, *names]]
        if p.artifact("schematic"):
            named += [("a sub-sheet", s) for s in sheet_files(p.artifact("schematic"))]
        for d in {os.path.dirname(x) for x in p.artifacts.values() if x}:      # KiCad also reads what lies beside the design
            named += [(f"the link {f}", os.path.join(d, f)) for f in (os.listdir(d) if os.path.isdir(d) else ())
                      if os.path.islink(os.path.join(d, f)) and (f.endswith(COMPANIONS) or f in TABLES)]
        for f in rule_files(p):
            if os.path.lexists(f):
                named += [("a library, rule or project file", f)] + [("a library file", x) for x in (library_files([f]) if os.path.isdir(f) else [])]
        for what, path in named:
            if path:
                try:
                    self.inside(path)
                except Refused:
                    raise Refused(f"{what} is outside the opened directory; start circuitique gui in a directory that contains all files of the project", 403) from None

    def _start(self, kind: str, work) -> dict:
        with self.lock:
            self._idle()
            project = self.project()
            self._contained(project)
            self._store()
            job = self.job = Job(kind)

            def go():
                try:
                    rep = work(job, project)
                    job.report = self._keep(kind, rep)
                    job.state = "cancelled" if job.cancel.is_set() else "done"
                except (LoadError, Refused, OSError) as e:
                    job.error, job.state = str(e), "failed"
                except Exception as e:     # shown to the user; must not leave the job running for ever
                    job.error, job.state = f"internal error: {type(e).__name__}: {e}", "failed"
                finally:
                    job.t1 = time.monotonic()
            job.thread = threading.Thread(target=go, daemon=True)
            job.thread.start()
            return job.view()

    def _keep(self, kind: str, rep: dict) -> str:
        d, stamp, n = self._store(), _stamp(), 0
        name = f"{kind}-{stamp}.json"
        while os.path.exists(os.path.join(d, name)):
            n += 1
            name = f"{kind}-{stamp}-{n}.json"
        self._write(os.path.join(d, name), (json.dumps(rep, indent=1) + "\n").encode())
        return name

    def do_verify(self, a) -> dict:
        names = a.get("engines")
        known = {e.name for e in self.engines()}
        if not isinstance(names, list) or not names or not set(names) <= known:
            raise Refused("choose at least one engine")
        timeout = _number(a.get("timeout", 60), 1, 86400, "timeout")

        def work(job, project):
            def progress(engine, state, **k):
                job.log.append(f"{engine}: {state}" + (f" ({k['status']})" if "status" in k else f", {k['requirements']} requirement(s)" if "requirements" in k else ""))
                job.done += state == "done"
            job.total = len(known)
            return run_project(project, engines=self.engines(), only=set(names), timeout=timeout, cancel=job.cancel, progress=progress)
        return self._start("verify", work)

    def _selection(self, a):
        """The selection of a coverage run (selection.py) from ``select`` ({KEY: "V,V" or [V, ...]}, or ["KEY=V,V", ...]) and ``engines``
        (names; none: all). Malformed selectors and unknown engines are refused here; whether each value names something the project
        has is checked when the run starts, before anything is made, and a mismatch ends the run with that message."""
        sel, names = a.get("select"), a.get("engines")
        texts: list = []
        if isinstance(sel, dict):
            for key, v in sel.items():
                vals = v.split(",") if isinstance(v, str) else v
                if not isinstance(vals, list) or not all(isinstance(x, str) for x in vals):
                    raise Refused(f"select: {key}: expected text or a list of texts")
                vals = [x.strip() for x in vals if x.strip()]
                if vals:
                    texts.append(f"{key}={','.join(vals)}")
        elif isinstance(sel, list) and all(isinstance(x, str) for x in sel):
            texts = sel
        elif sel is not None:
            raise Refused("select: expected {KEY: values} or a list of KEY=VALUE[,VALUE...] texts")
        if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)):
            raise Refused("engines: expected a list of engine names")
        try:
            out = build_selection(texts, (), names or ())
            if out is not None:
                out.check_engines([e.name for e in self.engines()])
        except SelectionError as e:
            raise Refused(str(e)) from None
        return out

    def do_coverage(self, a) -> dict:
        from ..coverage import run_coverage
        cats = a.get("categories") or list(CATEGORIES)
        if not isinstance(cats, list) or not set(cats) <= set(CATEGORIES):
            raise Refused("unknown category")
        selection = self._selection(a)
        # with selectors every matching target is made, unless a limit is asked for (as on the command line)
        seed = int(_number(a.get("seed", 0), 0, 1e6, "seed"))
        cap = int(_number(a["cap"], 0, 1e5, "limit per operator")) if "cap" in a else 0 if selection is not None and selection.selects else 4
        workers, timeout = int(_number(a.get("workers", 4), 1, 32, "workers")), _number(a.get("timeout", 60), 1, 86400, "timeout")

        def work(job, project):
            snap = snapshot(project)

            def progress(done, total, id, state):
                job.done, job.total = done, total
                job.log.append(f"{id}: {state}")
            rep = run_coverage(project, seed=seed, cap=cap, workers=workers, engines=self.engines(), categories=cats, timeout=timeout, progress=progress,
                               cancel=job.cancel, checkpoint=self._checkpoint(project), selection=selection)
            return {**rep, "snapshot": snap, "code": code_digest(), "created_utc": utc_now()}
        return self._start("coverage", work)

    def do_job(self, a) -> dict:
        return {"job": self.job.view() if self.job else None}

    def do_cancel(self, a) -> dict:
        if self.job and (a.get("id") in (None, self.job.id)):
            self.job.cancel.set()
        return self.do_job(a)

    # ---- reports

    def _report(self, name) -> dict:
        if not isinstance(name, str) or not _REPORT.match(name):
            raise Refused("not a report name", 404)
        path = self.inside(os.path.join(self._store(False), name))
        if not os.path.isfile(path):
            raise Refused(f"{name} does not exist", 404)
        if name.startswith("verify-"):
            return load_report(path)
        try:
            rep = json.loads(read_input(path))
        except ValueError as e:
            raise LoadError(f"{name}: invalid JSON: {e}") from e
        if not isinstance(rep, dict) or rep.get("kind") != "coverage":
            raise LoadError(f"{name}: not a coverage report")
        return rep

    def do_reports(self, a) -> dict:
        d = self._store(False)
        names = [n for n in os.listdir(d) if _REPORT.match(n)] if os.path.isdir(d) else []
        rows = []
        for n in sorted(names, key=lambda n: n.split("-", 1)[1], reverse=True)[:200]:
            row = {"name": n, "kind": n.split("-")[0]}
            try:
                r = self._report(n)
                row |= {"outcome": r.get("outcome"), "counts": r.get("counts"), "utc": r.get("started_utc") or r.get("created_utc")} if row["kind"] == "verify" else {
                    "utc": r.get("created_utc"), "cancelled": r.get("cancelled"), "detected": r["analysis"]["defects_detected"], "executed": r["analysis"]["defects_executed"],
                    "targeted": targeted(r)}
            except (LoadError, KeyError, Refused) as e:
                row["error"] = str(e)
            rows.append(row)
        return {"reports": rows, "directory": self.rel(d)}

    def do_report(self, a) -> dict:
        rep = self._report(a.get("name"))
        if a["name"].startswith("coverage-"):
            snap = snapshot(self.project())
            changed = [k for k in ("intent", "project") if snap[k] != (rep.get("snapshot") or {}).get(k)]
            changed += [k for k, v in snap["artifacts"].items() if v != (rep.get("snapshot") or {}).get("artifacts", {}).get(k)]
            if rep.get("code") != code_digest():
                changed.append("Circuitique's own code")
            return {"name": a["name"], "sections": [["coverage", "Coverage", html_report.coverage(rep, actions=True)]], "changed": changed}
        secs = [s for s in html_report.sections(rep, actions=True) if s[0] != "coverage"]
        ms = [{"requirement": r["id"], "name": m.get("name"), "value": show(m["value"], m.get("unit") or "") if isinstance(m.get("value"), (int, float)) else str(m.get("value")),
               "detail": m.get("detail") or "", "basis": _basis_of(r)} for r in rep["requirements"] for m in r.get("measurements") or []]
        return {"name": a["name"], "outcome": rep.get("outcome"), "sections": [list(s) for s in secs], "kinds": sorted({r["kind"] for r in rep["requirements"]}), "measurements": ms}

    def do_evidence(self, a) -> dict:
        return {"rows": status_of(self.project(), self._report(a.get("name")))}

    def do_export(self, a) -> dict:
        rep = self._report(a.get("name"))
        cov = self._report(a["coverage"]) if a.get("coverage") else None
        fmt, stem = a.get("format"), a["name"].removesuffix(".json")
        if fmt == "html":
            content, ext = html_report.render(rep, cov), "html"
        elif fmt == "json":
            content, ext = json.dumps(rep, indent=1) + "\n", "json"
        elif fmt == "text":
            content, ext = report_text(rep) + "\n", "txt"
            if cov:
                from ..coverage import render_text
                content += "\n" + render_text(cov) + "\n"
        elif fmt == "csv":
            content, ext = requirements_csv(rep), "csv"
        else:
            raise Refused("unknown format")
        saved = None
        if a.get("save"):
            path = os.path.join(self._store(), f"{stem}-export.{ext}")
            self.inside(path)
            self._write(path, content.encode("utf-8", "backslashreplace"))
            saved = self.rel(path)
        return {"filename": f"{stem}.{ext}", "content": content, "saved": saved}

    def close(self) -> None:
        if self.job and self.job.state == "running":
            self.job.cancel.set()
            self.job.thread.join(10)
        if self._private is not None:
            self._private.cleanup()
            self._private = None


def _basis_of(r: dict) -> str:
    """What a number of a requirement is: part of a verified verdict, or simulation output only (see spice.contract)."""
    if r.get("verdict") in ("pass", "fail"):
        return "verified " + r["verdict"]
    return "simulation output only" if r.get("evaluation") else r.get("verdict", "").replace("_", " ")


def requirements_csv(rep: dict) -> str:
    """One row per measurement (or per requirement without one). Text that a spreadsheet would run as a formula is defused."""
    def safe(v):
        s = "" if v is None else str(v)
        return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.match(r"[+-]?[0-9.]+(e[+-]?[0-9]+)?\Z", s) else s
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["id", "kind", "text", "scenario", "source", "verdict", "reason", "engine", "execution", "evidence", "measurement", "value", "unit", "min", "max",
                "basis", "caveats"])
    for r in rep["requirements"]:
        lim = r.get("limits") or {}
        for m in r.get("measurements") or [{}]:
            w.writerow([safe(x) for x in (r["id"], r["kind"], r["text"], r["scenario"], r["source"], r["verdict"], r["reason"], r["engine"], r["status"], r["validity"],
                                          m.get("name"), m.get("value"), m.get("unit"), lim.get("min"), lim.get("max"), _basis_of(r), "; ".join(r.get("caveats") or []))])
    return out.getvalue()


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _text(a: dict) -> str:
    if not isinstance(a.get("text"), str):
        raise Refused("text is missing")
    if any("\ud800" <= c <= "\udfff" for c in a["text"]):
        raise Refused("the text contains an invalid character")
    return a["text"]


def _number(v, lo, hi, what) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise Refused(f"{what}: expected a number from {lo:g} to {hi:g}")
    return v


def _unyaml(v):
    """Form values: {"$yaml": text} stands for what the text loads to, "$merge" adds a mapping; empty values are left out."""
    if isinstance(v, dict):
        if set(v) == {"$yaml"}:
            return spec_tools.load(str(v["$yaml"]), "field")
        more = _unyaml(v.get("$merge")) or {}
        if not isinstance(more, dict):
            raise LoadError("other parameters: expected a mapping")
        return {k: y for k, x in v.items() if k != "$merge" and (y := _unyaml(x)) not in (None, "", [])} | more
    if isinstance(v, list):
        return [_unyaml(x) for x in v]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return v


def _locate(message: str) -> dict:
    """Which entry and field a validation message is about, as far as its wording says."""
    m = _PROBLEM.search(message)
    if not m:
        return {"message": message, "section": None, "id": None, "field": None}
    f = _FIELD.match(m.group(3))
    return {"message": message, "section": _SECTION[m.group(1)], "id": m.group(2), "field": f.group(1) if f else None}


# ---- HTTP

class Handler(BaseHTTPRequestHandler):
    server: "Server"
    protocol_version = "HTTP/1.1"
    server_version, sys_version, timeout = "circuitique", "", 30

    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str, close: bool = False) -> None:
        self.send_response(code)
        for k, v in (("Content-Type", f"{ctype}; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("Content-Security-Policy", CSP),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                     ("Cross-Origin-Resource-Policy", "same-origin"), ("Cross-Origin-Opener-Policy", "same-origin")):
            self.send_header(k, v)
        if close or code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _local(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0] in self.server.hosts

    def do_GET(self):
        if not self._local():
            return self._json(403, {"error": "wrong Host"})
        name = STATIC.get(self.path)
        if name is None:
            return self._json(404, {"error": "no such page"})
        with open(os.path.join(html_report.STATIC, name[0]), "rb") as fh:
            self._send(200, fh.read(), name[1])

    def do_POST(self):
        if not self._local():
            return self._json(403, {"error": "wrong Host"})
        origin = self.headers.get("Origin")
        if (origin is not None and origin not in {f"http://{h}" for h in self.server.hosts}) or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
            return self._json(403, {"error": "cross-origin request"})
        if not hmac.compare_digest((self.headers.get("X-Circuitique-Token") or "").encode(), self.server.token.encode()):
            return self._json(401, {"error": "this page is not from the running session; use the address printed by circuitique gui"})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"error": "expected application/json"})
        length = self.headers.get("Content-Length") or ""
        if self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,12}", length):
            return self._json(411, {"error": "expected a Content-Length"})
        if int(length) > MAX_BODY:
            return self._json(413, {"error": f"the request is larger than {MAX_BODY} bytes"})
        try:
            args = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (ValueError, RecursionError):
            return self._json(400, {"error": "not valid JSON"})
        m = re.fullmatch(r"/api/([a-z]+)", self.path)
        call = getattr(self.server.app, f"do_{m.group(1)}", None) if m else None
        if call is None or not isinstance(args, dict):
            return self._json(404 if call is None else 400, {"error": "no such call" if call is None else "expected a JSON object"})
        try:
            out, code = call(args), 200
        except Refused as e:
            out, code = {"error": str(e)}, e.status
        except LoadError as e:
            out, code = {"error": str(e)}, 422
        except Exception as e:     # a bug must reach the user as a message, not as a dropped connection
            out, code = {"error": f"internal error: {type(e).__name__}: {e}"}, 500
        return self._json(code, out)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, app: App, port: int = 0):
        self.app, self.token = app, secrets.token_urlsafe(32)
        super().__init__(("localhost", port), Handler)

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        host, port = self.socket.getsockname()[:2]
        if not ipaddress.ip_address(host).is_loopback:
            raise OSError("localhost does not resolve to the loopback interface on this machine")
        self.server_address, self.server_name, self.server_port = (host, port), "localhost", port
        self.hosts = {f"localhost:{port}", f"{host}:{port}"}

    @property
    def url(self) -> str:
        # the address that was bound: "localhost" may also name the other address family, where somebody else can listen
        return f"http://{self.server_address[0]}:{self.server_port}/#token={self.token}"


def cmd_gui(args) -> int:
    server = Server(App(args.path), args.port)
    for sig in (signal.SIGINT, signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):      # all end the run in progress and the programs it started
        signal.signal(sig, signal.default_int_handler)
    print(f"Circuitique is running at {server.url}\nOnly this machine can reach it. Stop it with Ctrl-C.", flush=True)
    if not args.no_browser:
        import webbrowser
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):      # a second signal must not interrupt the ending of the programs
            signal.signal(sig, signal.SIG_IGN)
        server.app.close()
        server.server_close()
    return 0


def add_gui_command(sub) -> None:
    import argparse

    def port(text: str) -> int:
        if not text.isdecimal() or int(text) > 65535:
            raise argparse.ArgumentTypeError(f"{text!r} is not a port number")
        return int(text)
    g = sub.add_parser("gui", help="open the local browser application")
    g.add_argument("path", nargs="?", default=".", help="project YAML, or a directory to look for one in (default: here)")
    g.add_argument("--port", type=port, default=0, help="port on the loopback interface (default: a free one)")
    g.add_argument("--no-browser", action="store_true", help="only print the address")
    g.set_defaults(func=cmd_gui)
