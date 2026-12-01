"""Evidence identity: what exactly a verdict was based on, and whether that is still the case.

Invalidation is conservative and whole-file: an engine's evidence is valid only while every artifact it read, every
artifact those were derived from, the intent file, the project file, every model file and the Circuitique code itself
are unchanged. Nothing is reused because a change "looks local".
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re

from .. import __version__
from ..model import LoadError, read_input
from ..provenance import utc_now
from .model import Capability, EngineResult, Validity, plain
from .project import Project, hash_artifact, hash_path, lineage, rule_files


def code_digest() -> str:
    """SHA-256 over Circuitique's own Python sources, so evidence does not outlive a change of the checker."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    h = hashlib.sha256()
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if f.endswith(".py"):
                p = os.path.join(base, f)
                h.update(f"{os.path.relpath(p, root).replace(os.sep, '/')}\0{hashlib.sha256(read_input(p)).hexdigest()}\n".encode())
    return h.hexdigest()


def snapshot(project: Project) -> dict:
    """Hashes of every file the project names. A missing file is recorded as None."""
    return {
        "artifacts": {role: hash_artifact(role, p) for role, p in sorted(project.artifacts.items())},
        "intent": hash_path(project.intent_path) if project.intent_path else None,
        "project": hash_path(project.path) if project.path else None,
        "rules": {os.path.relpath(p, project.root).replace(os.sep, "/"): hash_path(p) for p in rule_files(project)},
        "env": {**_user_tables(), **{k: hashlib.sha256(v.encode("utf-8", "replace")).hexdigest()[:16] for k, v in sorted(os.environ.items())
                if re.fullmatch(r"KICAD\d*_\w+_DIR|SPICE_\w+|NGSPICE_\w+", k)}},
    }


def _user_tables() -> dict:
    """Hashes of the user's global KiCad library tables, which kicad-cli is given a copy of."""
    from . import kicad_cli
    exe = kicad_cli.find()
    v = kicad_cli.version(exe) if exe else None
    paths = {t: kicad_cli.user_table(v, t) for t in ("sym-lib-table", "fp-lib-table")} if v else {}
    return {f"global {t}": hash_path(p) for t, p in paths.items() if p}


def make_evidence(res: EngineResult, cap: Capability, snap: dict, project: Project) -> dict:
    """The identity of one engine's evidence. ``id`` is a hash over everything that identifies it."""
    roles = sorted({x for r in res.inputs for x in lineage(r) if x in project.artifacts})
    ident = {
        "engine": res.engine, "engine_version": res.version or cap.version, "circuitique": __version__, "code": code_digest(),
        "artifacts": {r: snap["artifacts"].get(r) for r in roles},
        "intent": snap["intent"], "project": snap["project"],
        "extra_inputs": dict(sorted(res.extra_inputs.items())), "config": plain(res.config),
        "rules": snap["rules"] if {"schematic", "board"} & set(roles) else {}, "env": snap["env"] if cap.origin == "external" else {},
        "executable": _executable_hash(cap),
    }
    blob = json.dumps(ident, sort_keys=True, ensure_ascii=True).encode()
    return {"id": hashlib.sha256(blob).hexdigest(), **ident, "read_roles": sorted(res.inputs),
            "created_utc": utc_now(), "python": platform.python_version(), "platform": platform.platform(terse=True)}


def _executable_hash(cap: Capability | None) -> str | None:
    """SHA-256 of the external program, so that swapping the binary under the same version number is noticed."""
    return _file_hash(cap.executable if cap else None)


def kicad_identity() -> dict:
    """Version and SHA-256 of the kicad-cli that is found now; both None if there is none. Recorded by an engine that uses it besides its own program."""
    from . import kicad_cli
    exe = kicad_cli.find()
    return {"version": kicad_cli.version(exe) if exe else None, "sha256": _file_hash(exe)}


def _file_hash(exe: str | None) -> str | None:
    try:
        return hash_path(os.path.realpath(exe)) if exe and os.path.isfile(exe) else None
    except LoadError:
        return None


def assess(project: Project, evidence: dict, current_version: str | None, snap: dict | None = None,
           code: str | None = None, cap: Capability | None = None) -> tuple:
    """(Validity, list of reasons) of recorded evidence against the files as they are now."""
    snap = snapshot(project) if snap is None else snap
    why = []
    for role, old in evidence.get("artifacts", {}).items():
        new = snap["artifacts"].get(role)
        if new is None:
            why.append(f"{role} no longer exists")
        elif new != old:
            why.append(f"{role} changed" + ("" if role in evidence.get("read_roles", []) else " (source of an input)"))
    for key, label in (("intent", "the intent file"), ("project", "the project file")):
        if snap[key] != evidence.get(key):
            why.append(f"{label} changed")
    for path, old in evidence.get("extra_inputs", {}).items():
        try:
            new = hash_path(os.path.join(project.root, path))
        except LoadError:
            new = None
        if new != old:
            why.append(f"{path} {'changed' if new else 'no longer exists'}")
    if evidence.get("rules"):
        for name in sorted(set(evidence["rules"]) | set(snap["rules"])):
            if evidence["rules"].get(name) != snap["rules"].get(name):
                why.append(f"{name} {'changed' if evidence['rules'].get(name) and snap['rules'].get(name) else 'appeared or disappeared'}")
    if cap is not None:
        if cap.origin == "external" and evidence.get("env") != snap["env"]:
            why.append("an environment variable that the external program reads changed")
        if evidence.get("executable") != _executable_hash(cap):
            why.append(f"the {evidence.get('engine')} program file changed")
    cross = (evidence.get("config") or {}).get("kicad_cli")
    if cross is not None:
        now = kicad_identity()
        if now != cross:
            why.append("kicad-cli, which the cross-check used, " + ("is no longer found" if now["sha256"] is None else
                       f"changed (version {cross.get('version')} -> {now['version']})" if now["version"] != cross.get("version") else "changed (program file)"))
    if evidence.get("engine_version") != current_version:
        why.append(f"{evidence.get('engine')} version {evidence.get('engine_version')} -> {current_version}")
    if evidence.get("code") != (code_digest() if code is None else code):
        why.append("Circuitique's own code changed")
    return (Validity.STALE if why else Validity.VALID), why


def recompute_id(evidence: dict) -> str:
    """The id an evidence record should carry; a mismatch means the record was edited or damaged."""
    keys = ("engine", "engine_version", "circuitique", "code", "artifacts", "intent", "project", "extra_inputs", "config", "rules", "env", "executable")
    blob = json.dumps({k: evidence.get(k) for k in keys}, sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(blob).hexdigest()


def report_digest(report: dict) -> str:
    """Digest over the verdicts and the evidence identities of a report. It shows that a report was edited or damaged; it
    does not show who made it."""
    body = {"requirements": report.get("requirements"), "evidence": [(e.get("engine"), e.get("status"), (e.get("evidence") or {}).get("id"))
                                                                     for e in report.get("engines", [])],
            "outcome": report.get("outcome"), "counts": report.get("counts"), "snapshot": report.get("snapshot")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
