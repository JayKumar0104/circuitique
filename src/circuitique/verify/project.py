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

See docs/VERIFICATION.md for the intent file.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import re

import yaml

from ..model import LoadError, decode_input, read_input, short_repr
from ..spec import _StrictLoader, _check_depth
from .model import Requirement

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


def parse_project(obj, path: str, *, intent_obj=None) -> Project:
    """Build a Project from parsed YAML. Paths are relative to the project file's directory."""
    where = f"project {path}"
    d = need_keys(need_map(obj, where), where, ("circuitique_project", "name", "intent", "artifacts", "engines"),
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
    intent_path = None
    intent = Intent()
    if d.get("intent") is not None:
        intent_path = os.path.normpath(os.path.join(root, need_text(d["intent"], f"{where}: intent")))
        intent = parse_intent(load_yaml(intent_path, "intent") if intent_obj is None else intent_obj, f"intent {intent_path}")
    return Project(need_text(d["name"], f"{where}: name"), root, os.path.abspath(path), intent_path, arts, intent, engines)


def load_project(path: str) -> Project:
    return parse_project(load_yaml(path, "project"), path)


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
                h.update(f"{rel}\0{hashlib.sha256(read_input(full)).hexdigest()}\n".encode())
        return h.hexdigest()
    if not os.path.exists(path):
        return None
    return hashlib.sha256(read_input(path)).hexdigest()


_SHEET = re.compile(r'\(property\s+"Sheet ?file"\s+"((?:[^"\\]|\\.)*)"')


def sheet_files(path: str) -> list:
    """The sub-sheet files of a schematic, recursively, as existing paths in a fixed order."""
    out, todo, seen = [], [path], set()
    while todo:
        cur = todo.pop(0)
        real = os.path.realpath(cur)
        if real in seen or not os.path.isfile(cur):
            continue
        seen.add(real)
        if cur != path:
            out.append(cur)
        for name in _SHEET.findall(read_input(cur).decode("utf-8", "replace")):
            todo.append(os.path.join(os.path.dirname(cur), re.sub(r"\\(.)", r"\1", name)))
    return out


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
