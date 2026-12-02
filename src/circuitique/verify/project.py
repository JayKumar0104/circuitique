"""Project file (which files form the design) and intent file (what was independently required of it).

The two are separate files on purpose. The project file names the ACTUAL artifacts; the intent file states requirements,
operating scenarios and simulation model bindings that were established without reading the design::

    # project.yaml
    circuitique_project: 1
    name: opamp_buffer
    intent: requirements.yaml
    artifacts:
      spec: spec.yaml                 # connectivity specification (independent, see docs/METHODOLOGY.md)
      schematic: x.kicad_sch
      netlist: x.net
      board: x.kicad_pcb
      bom: fab/bom.csv
      placement: fab/assembly.csv     # what the assembler receives
      kicad_pos: fab/pos.csv          # KiCad's own position export, if kept
      gerbers: fab/gerbers            # directory
    coverage:                         # optional: named selections for ``coverage --target`` (see selection.py)
      targets:
        afe: {select: {part: [R10, C10]}, engines: [ngspice], text: gain and filter of the front end}
      critical: {R10: sets the gain}  # parts that matter most, with the reason (orders recommendations)

See docs/VERIFICATION.md for the intent file.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import re
import stat

import yaml

from ..model import LoadError, decode_input, read_input, short_repr
from ..sexp import ParseError, find, parse, uq
from ..spec import _StrictLoader, _check_depth
from .model import Requirement
from .selection import SelectionError, Target, condition

# role -> the artifact it is derived from (a change of the source makes the derived file, and evidence from it, suspect)
ROLES = {
    "spec": None, "schematic": None, "project": None, "netlist": "schematic", "board": "schematic", "bom": "schematic",
    "placement": "board", "kicad_pos": "board", "gerbers": "board", "drill": "board", "ipc356": "board",
}
DIR_ROLES = frozenset({"gerbers", "drill"})
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}\Z")
INTENT_SECTIONS = ("circuitique_intent", "title", "source", "models", "scenarios", "requirements", "components",
                   "tolerances", "manufacturing", "faults")


class ProjectError(LoadError):
    """The project or intent file is malformed."""


@dataclass
class Intent:
    title: str = ""
    source: str = ""
    models: dict = field(default_factory=dict)
    scenarios: dict = field(default_factory=dict)
    requirements: list = field(default_factory=list)   # Requirement
    components: dict = field(default_factory=dict)
    tolerances: dict = field(default_factory=dict)
    manufacturing: dict = field(default_factory=dict)
    faults: dict = field(default_factory=dict)

    def requirement(self, rid: str) -> Requirement | None:
        return next((r for r in self.requirements if r.id == rid), None)


@dataclass
class Project:
    name: str
    root: str                                          # directory of the project file
    path: str | None = None
    intent_path: str | None = None
    artifacts: dict = field(default_factory=dict)      # role -> absolute path
    intent: Intent = field(default_factory=Intent)
    engines: dict = field(default_factory=dict)        # engine name -> options
    loaded: dict = field(default_factory=dict)         # "project" / "intent" -> SHA-256 of the bytes that were parsed
    coverage: dict = field(default_factory=dict)       # "targets": name -> selection.Target, "critical": reference -> reason

    def artifact(self, role: str) -> str | None:
        return self.artifacts.get(role)

    def resolve(self, rel: str) -> str:
        return os.path.normpath(os.path.join(os.path.dirname(self.intent_path or self.path or self.root + "/x"), rel))


def load_yaml(path: str, what: str, data: bytes | None = None):
    text = decode_input(read_input(path, ProjectError) if data is None else data, path, what, ProjectError)
    try:
        obj = yaml.load(text, Loader=_StrictLoader)
    except (yaml.YAMLError, ValueError, RecursionError) as e:
        raise ProjectError(f"{what} {path}: invalid YAML: {e}") from e
    _check_depth(obj)
    return obj


def need_map(v, where: str) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ProjectError(f"{where}: expected a mapping, found {short_repr(v)}")
    return v


def need_keys(d: dict, where: str, allowed, required=()) -> dict:
    for k in d:
        if k not in allowed:
            raise ProjectError(f"{where}: unknown key {short_repr(k)} (allowed: {', '.join(sorted(allowed))})")
    for k in required:
        if d.get(k) in (None, ""):
            raise ProjectError(f"{where}: missing {k!r}")
    return d


def need_text(v, where: str) -> str:
    if not isinstance(v, str) or not v:
        raise ProjectError(f"{where}: expected text, found {short_repr(v)}")
    return v


def need_id(v, where: str) -> str:
    if not isinstance(v, str) or not _ID.match(v):
        raise ProjectError(f"{where}: {short_repr(v)} is not a valid identifier (letters, digits, '_', '-', '.')")
    return v


def parse_intent(obj, where: str = "intent") -> Intent:
    d = need_keys(need_map(obj, where), where, INTENT_SECTIONS)
    if d.get("circuitique_intent") != "1":
        raise ProjectError(f"{where}: needs 'circuitique_intent: 1'")
    reqs, seen = [], set()
    raw = d.get("requirements") or []
    if not isinstance(raw, list):
        raise ProjectError(f"{where}: requirements must be a list")
    scenarios = need_map(d.get("scenarios"), f"{where}: scenarios")
    for name in scenarios:
        need_id(name, f"{where}: scenario name")
    for i, r in enumerate(raw):
        w = f"{where}: requirement {i + 1}"
        r = dict(need_map(r, w))
        rid = need_id(r.pop("id", None), f"{w}: id")
        w = f"{where}: requirement {rid}"
        if rid in seen:
            raise ProjectError(f"{w}: the id is used twice")
        seen.add(rid)
        kind = need_text(r.pop("kind", None), f"{w}: kind")
        text = r.pop("text", None) or ""
        source = r.pop("source", None) or ""
        scenario = r.pop("scenario", None)
        for k, v in (("text", text), ("source", source)):
            if not isinstance(v, str):
                raise ProjectError(f"{w}: {k} must be text")
        if scenario is not None and scenario not in scenarios:
            raise ProjectError(f"{w}: scenario {short_repr(scenario)} is not defined")
        reqs.append(Requirement(rid, kind, text, source, scenario, r))
    sections = {k: need_map(d.get(k), f"{where}: {k}") for k in ("models", "components", "tolerances", "manufacturing", "faults")}
    for k in ("title", "source"):
        if d.get(k) is not None:
            need_text(d[k], f"{where}: {k}")
    return Intent(d.get("title") or "", d.get("source") or "", scenarios=scenarios, requirements=reqs, **sections)


def parse_coverage(obj, where: str) -> dict:
    """The optional ``coverage:`` section: ``targets`` (name -> {select: {KEY: [values]}, engines: [names], text}) and
    ``critical`` (reference -> why it matters). Selector keys and values are checked as on the command line; whether they
    name something the design has is checked when a campaign starts."""
    d = need_keys(need_map(obj, where), where, ("targets", "critical"))
    targets = {}
    for name, t in need_map(d.get("targets"), f"{where}: targets").items():
        w = f"{where}: target {short_repr(name)}"
        need_id(name, f"{where}: target name")
        t = need_keys(need_map(t, w), w, ("select", "engines", "text"), ("select",))
        conds = []
        for key, v in need_map(t["select"], f"{w}: select").items():
            values = v.split(",") if isinstance(v, str) else v
            if not isinstance(values, list) or not values or any(not isinstance(x, str) or "," in x for x in values):
                raise ProjectError(f"{w}: select {short_repr(key)}: expected a list of names, or one text of names separated by commas")
            try:
                conds.append(condition(key, values, f"{w}: select: "))
            except SelectionError as e:
                raise ProjectError(str(e)) from e
        if not conds:
            raise ProjectError(f"{w}: select states no condition, so it would select every mutant")
        engines = t.get("engines") or []
        if not isinstance(engines, list) or any(not isinstance(e, str) or not _ID.match(e) for e in engines):
            raise ProjectError(f"{w}: engines must be a list of engine names")
        text = t.get("text") or ""
        if not isinstance(text, str):
            raise ProjectError(f"{w}: text must be text")
        targets[name] = Target(name, tuple(conds), tuple(dict.fromkeys(engines)), text)
    critical = {}
    for ref, why in need_map(d.get("critical"), f"{where}: critical").items():
        if not isinstance(ref, str) or not ref.strip():
            raise ProjectError(f"{where}: critical: {short_repr(ref)} is not a reference")
        critical[ref] = need_text(why, f"{where}: critical {ref}: the reason")
    return {"targets": targets, "critical": critical}


def parse_project(obj, path: str, *, intent_obj=None) -> Project:
    """Build a Project from parsed YAML. Paths are relative to the project file's directory."""
    where = f"project {path}"
    d = need_keys(need_map(obj, where), where, ("circuitique_project", "name", "intent", "artifacts", "engines", "coverage"),
                  ("circuitique_project", "name", "artifacts"))
    if d["circuitique_project"] != "1":
        raise ProjectError(f"{where}: needs 'circuitique_project: 1'")
    root = os.path.dirname(os.path.abspath(path))
    arts = {}
    for role, rel in need_map(d["artifacts"], f"{where}: artifacts").items():
        if role not in ROLES:
            raise ProjectError(f"{where}: unknown artifact role {short_repr(role)} (known: {', '.join(ROLES)})")
        arts[role] = os.path.normpath(os.path.join(root, need_text(rel, f"{where}: artifact {role}")))
    engines = need_map(d.get("engines"), f"{where}: engines")
    for k, v in engines.items():
        need_map(v, f"{where}: engine {k}")
    cov = parse_coverage(d.get("coverage"), f"{where}: coverage")
    intent_path = None
    intent = Intent()
    if d.get("intent") is not None:
        intent_path = os.path.normpath(os.path.join(root, need_text(d["intent"], f"{where}: intent")))
        intent = parse_intent(load_yaml(intent_path, "intent") if intent_obj is None else intent_obj, f"intent {intent_path}")
    return Project(need_text(d["name"], f"{where}: name"), root, os.path.abspath(path), intent_path, arts, intent, engines, coverage=cov)


def load_project(path: str) -> Project:
    """Read the project and intent files once each; ``loaded`` identifies exactly the bytes that were parsed."""
    require_regular(path)
    data = read_input(path, ProjectError)
    obj = load_yaml(path, "project", data)
    loaded, intent_obj = {"project": hashlib.sha256(data).hexdigest()}, None
    rel = obj.get("intent") if isinstance(obj, dict) else None
    if isinstance(rel, str) and rel:
        ipath = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), rel))
        require_regular(ipath)
        idata = read_input(ipath, ProjectError)
        loaded["intent"] = hashlib.sha256(idata).hexdigest()
        intent_obj = load_yaml(ipath, "intent", idata)
        if intent_obj is None:
            intent_obj = {}
    project = parse_project(obj, path, intent_obj=intent_obj)
    for p in project.artifacts.values():
        if p:
            require_regular(p)
            for base, _, names in os.walk(p) if os.path.isdir(p) else ():
                for f in names:
                    require_regular(os.path.join(base, f))
    project.loaded = loaded
    return project


MAX_INPUT = 512 * 1024 * 1024      # no design file is larger; a project may name anything


def require_regular(path: str) -> None:
    """Refuse what cannot be read like a file: a pipe blocks for ever, a device never ends. What does not exist is no matter here."""
    try:
        st = os.stat(path)
    except OSError:
        return
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        raise LoadError(f"{path} is neither a regular file nor a directory")
    if stat.S_ISREG(st.st_mode) and st.st_size > MAX_INPUT:
        raise LoadError(f"{path} is larger than {MAX_INPUT // 1024 ** 2} MiB")


def hash_path(path: str) -> str | None:
    """SHA-256 of a file, or of a directory's sorted (relative name, file hash) list; None if it does not exist.

    Hidden files are skipped in directories (editor and OS droppings); everything else counts."""
    if os.path.isdir(path):
        h = hashlib.sha256()
        for base, dirs, files in os.walk(path):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for f in sorted(files):
                if f.startswith("."):
                    continue
                full = os.path.join(base, f)
                rel = os.path.relpath(full, path).replace(os.sep, "/")
                require_regular(full)
                h.update(f"{rel}\0{hashlib.sha256(read_input(full)).hexdigest()}\n".encode())
        return h.hexdigest()
    if not os.path.exists(path):
        return None
    require_regular(path)
    return hashlib.sha256(read_input(path)).hexdigest()


def sheet_names(data: bytes) -> list:
    """The file names of the sub-sheets a schematic refers to, as written."""
    try:
        root = parse(data.decode("utf-8", "replace"))
    except (ParseError, RecursionError):
        return []
    out = []
    for sheet in find(root, "sheet"):
        for prop in find(sheet, "property"):
            if len(prop) > 2 and isinstance(prop[1], str) and isinstance(prop[2], str) and uq(prop[1]).lower() in ("sheetfile", "sheet file"):
                out.append(uq(prop[2]))
    return out


def sheet_tree(path: str) -> tuple:
    """(existing sub-sheet files in a fixed order, references to files that do not exist), recursively."""
    out, missing, todo, seen = [], [], [path], set()
    while todo:
        cur = todo.pop(0)
        key = os.path.abspath(cur)
        if key in seen:
            continue
        seen.add(key)
        if cur != path:
            out.append(cur)
        for name in sheet_names(read_input(cur)):
            sub = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(cur)), name))
            if os.path.isfile(sub):
                todo.append(sub)
            else:
                missing.append(name)
    return out, missing


def sheet_files(path: str) -> list:
    return sheet_tree(path)[0] if os.path.isfile(path) else []


_URI = re.compile(r'\(\s*uri\s+"?((?:[^"\\)]|\\.)*)"?\s*\)')


def local_libraries(directory: str) -> list:
    """Symbol files and footprint directories a design brings along: those its own library tables name (``${KIPRJMOD}``,
    which may lead outside the directory) and those found beside it, up to three levels down. Sorted real content, links
    followed."""
    out = set()
    for t in ("sym-lib-table", "fp-lib-table"):
        f = os.path.join(directory, t)
        if os.path.isfile(f):
            for uri in _URI.findall(read_input(f).decode("utf-8", "replace")):
                if uri.startswith("${KIPRJMOD}"):
                    target = os.path.normpath(directory + "/" + uri[len("${KIPRJMOD}"):].lstrip("/\\"))
                    if (target.endswith(".kicad_sym") and os.path.isfile(target)) or (t == "fp-lib-table" and os.path.isdir(target) and
                                                                                      any(f.endswith(".kicad_mod") for f in os.listdir(target))):
                        out.add(target)
    for base, dirs, names in os.walk(directory):
        depth = 0 if base == directory else os.path.relpath(base, directory).count(os.sep) + 1
        out |= {os.path.join(base, d) for d in dirs if d.endswith(".pretty")}
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not d.endswith(("-backups", ".pretty"))) if depth < 3 else []
        out |= {os.path.join(base, f) for f in names if f.endswith(".kicad_sym")}
    return sorted(out)


def library_files(libraries: list) -> list:
    """The files of the given libraries that KiCad reads: a symbol file itself, the footprints directly inside a directory."""
    out = []
    for lib in libraries:
        if os.path.isdir(lib):
            out += [os.path.join(lib, f) for f in sorted(os.listdir(lib)) if f.endswith(".kicad_mod") and os.path.isfile(os.path.join(lib, f))]
        else:
            out.append(lib)
    total = 0
    for f in out:
        require_regular(f)
        total += os.path.getsize(f)
    if total > MAX_INPUT:
        raise LoadError(f"the libraries of the project are larger than {MAX_INPUT // 1024 ** 2} MiB")
    return out


def rule_files(project: Project) -> list:
    """Files beside the board and the schematic that change what KiCad reports, whether or not they
    exist: rules, library tables and the libraries a design brings along."""
    out = set()
    for role in ("board", "schematic"):
        p = project.artifact(role)
        if p:
            out |= {os.path.splitext(p)[0] + ext for ext in (".kicad_pro", ".kicad_dru")}
            out |= {os.path.join(os.path.dirname(p), t) for t in ("sym-lib-table", "fp-lib-table")}
            out |= set(local_libraries(os.path.dirname(p)))
    return sorted(out)


def hash_artifact(role: str, path: str) -> str | None:
    """As ``hash_path``; a schematic's hash covers its sub-sheets too."""
    h = hash_path(path)
    subs = sheet_files(path) if role == "schematic" and h is not None and os.path.isfile(path) else []
    if not subs:
        return h
    return hashlib.sha256("\n".join([h, *(f"{os.path.relpath(s, os.path.dirname(path))} {hash_path(s)}" for s in subs)]).encode()).hexdigest()


def lineage(role: str) -> list:
    """The role and every artifact it is derived from."""
    out = []
    cur: str | None = role
    while cur is not None:
        out.append(cur)
        cur = ROLES.get(cur)
    return out
