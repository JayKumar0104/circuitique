"""Placement conventions: which point of a part a placement file gives, where the assembler's zero rotation is, and how
that is known.

They are stated in the intent (``manufacturing.placement``: for single parts, for groups of parts and for the whole file) or
in a convention file that several projects can share, one per assembler say::

    circuitique_convention: 1
    name: assembler X, top and bottom
    source: assembler X, placement file guide, issue 3
    frame: {origin: drill_origin, y_axis: up, units: mm, rotation: ccw, bottom: {mirror_x: true, rotation: mirrored, offset: part_frame}}
    default: {point: body_centre, derive_from: fab_outline, status: user}
    groups:
      - {match: {footprint: "Package_SO:SOIC-*"}, rotation_offset: 270, status: documented, reference: "guide, issue 3, table 2"}
    parts: {J3: {point: pad_centre, status: derived, source: drawing of J3}}

For each compared part and each field, the first level that states it wins: intent parts, intent groups, convention parts,
convention groups, convention default, the placement block. Tolerances are acceptance limits and come from the intent only.
Every entry says how its convention is known (``status``: documented, with a reference; derived; user). What no level states
is not established, and nothing that depends on it is compared.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import hashlib
import os

from ...model import read_input, short_repr
from ..project import ProjectError, load_yaml
from .common import EPS, angle, choice, flag, keys, length, lengths, ref_map, text, texts

POINTS = ("anchor", "body_centre", "pad_centre")
DERIVE = {"fab_outline": "Fab", "courtyard": "CrtYd"}
BOTTOM_ROTATION = ("as_stored", "negated", "mirrored")
BOTTOM_OFFSET = ("part_frame", "file_frame")       # a bottom part's zero-rotation offset: before the bottom rule, or after it
STATUS = ("documented", "derived", "user")
STRENGTH = {"user": 0, "derived": 1, "documented": 2}
RULE_KEYS = ("point", "derive_from", "offset", "rotation_offset", "status", "reference", "source")
LIMIT_KEYS = ("tolerance", "rotation_tolerance")
FRAME_KEYS = ("origin", "y_axis", "units", "rotation", "bottom")
FRAME_NAMES = {"origin": "origin", "y_axis": "y_axis", "units": "units", "rotation": "rotation", "mirror_x": "bottom: mirror_x",
               "bottom_rotation": "bottom: rotation", "bottom_offset": "bottom: offset"}
FIELDS = ("point", "centre", "rotation_offset", "tolerance", "rotation_tolerance")
FILE_KEYS = ("circuitique_convention", "name", "source", "frame", "default", "groups", "parts")
MAX_FILE = 1_000_000


@dataclass
class Rule:
    """What one entry states for the parts it covers; None: not stated by this entry."""

    where: str = ""                   # parts J3, group 2, convention parts J3, convention groups 1, convention default, placement block
    point: str | None = None          # body_centre also when the entry gives only an offset or derive_from
    derive: str | None = None
    offset: tuple | None = None
    rotation_offset: float | None = None
    tolerance: float | None = None
    rotation_tolerance: float | None = None
    status: str = "user"
    reference: str = ""
    source: str = ""
    parts: tuple = ()                 # groups: reference globs
    footprints: tuple = ()            # groups: footprint globs, on lib:name or on name

    def get(self, name: str):
        """The value this entry states for a field of FIELDS. ``centre`` is how a body centre is found: an offset or derive_from."""
        if name == "centre":
            return ("offset", self.offset) if self.offset is not None else ("derive_from", self.derive) if self.derive else None
        return getattr(self, name)

    def matches(self, ref: str, footprint: str) -> bool:
        """Both globs of a group must hold where both are given; a footprint glob may name the library or not."""
        name = footprint.rsplit(":", 1)[-1]
        return ((not self.parts or any(fnmatch.fnmatchcase(ref, g) for g in self.parts)) and
                (not self.footprints or any(fnmatch.fnmatchcase(footprint, g) or fnmatch.fnmatchcase(name, g) for g in self.footprints)))

    def describe(self) -> dict:
        out = {k: v for k, v in (("point", self.point), ("derive_from", self.derive), ("offset", self.offset),
                                 ("rotation_offset", self.rotation_offset), ("tolerance_mm", self.tolerance),
                                 ("rotation_tolerance_deg", self.rotation_tolerance)) if v is not None}
        if self.parts or self.footprints:
            out["match"] = {k: list(v) for k, v in (("parts", self.parts), ("footprint", self.footprints)) if v}
        return {**out, "status": self.status, **({"reference": self.reference} if self.reference else {}),
                **({"source": self.source} if self.source else {})}


def parse_origin(v, where: str):
    if v is None or v in ("page", "drill_origin", "lower_left"):
        return v
    if isinstance(v, list):
        return lengths(v, where, 2)
    raise ProjectError(f"{where}: expected page, drill_origin, lower_left or [x, y] in board file coordinates (mm)")


def parse_frame(d: dict, where: str) -> dict:
    """origin, y_axis, units, rotation (sense), mirror_x, bottom_rotation and bottom_offset, as far as ``d`` states them."""
    out = {}
    for key, allowed in (("y_axis", ("up", "down")), ("units", ("mm", "inch")), ("rotation", ("ccw", "cw"))):
        if d.get(key) is not None:
            out[key] = choice(d[key], f"{where}: {key}", allowed)
    if d.get("origin") is not None:
        out["origin"] = parse_origin(d["origin"], f"{where}: origin")
    b = keys(d.get("bottom"), f"{where}: bottom", ("mirror_x", "rotation", "offset"))
    if b.get("mirror_x") is not None:
        out["mirror_x"] = flag(b["mirror_x"], f"{where}: bottom: mirror_x")
    if b.get("rotation") is not None:
        out["bottom_rotation"] = choice(b["rotation"], f"{where}: bottom: rotation", BOTTOM_ROTATION)
    if b.get("offset") is not None:
        out["bottom_offset"] = choice(b["offset"], f"{where}: bottom: offset", BOTTOM_OFFSET)
    return out


def parse_rule(d, where: str, label: str, *, limits: bool, convention: bool, match: bool = False) -> Rule:
    """One entry. ``limits``: it may state tolerances (the intent only). ``convention``: it must say how it is known."""
    if not limits and isinstance(d, dict):
        for k in LIMIT_KEYS:
            if k in d:
                raise ProjectError(f"{where}: {k} is an acceptance limit and belongs to the requirement's author: state it in the intent "
                                   "(manufacturing.placement, its parts or groups), not in a convention file")
    d = keys(d, where, RULE_KEYS + (LIMIT_KEYS if limits else ()) + (("match",) if match else ()))
    r = Rule(label, source=text(d["source"], f"{where}: source") if d.get("source") is not None else "")
    if d.get("point") is not None:
        r.point = choice(d["point"], f"{where}: point", POINTS)
    if d.get("derive_from") is not None:
        r.derive = choice(d["derive_from"], f"{where}: derive_from", tuple(DERIVE))
    if d.get("offset") is not None:
        r.offset = lengths(d["offset"], f"{where}: offset", 2)
    if r.offset is not None and (r.derive is not None or r.point in ("anchor", "pad_centre")):
        raise ProjectError(f"{where}: an offset goes with point: body_centre, and excludes derive_from")
    if r.point is None and (r.offset is not None or r.derive):
        r.point = "body_centre"
    if d.get("rotation_offset") is not None:
        r.rotation_offset = angle(d["rotation_offset"], f"{where}: rotation_offset")
    if d.get("tolerance") is not None:
        r.tolerance = length(d["tolerance"], f"{where}: tolerance", minimum=0)
    if d.get("rotation_tolerance") is not None:
        r.rotation_tolerance = angle(d["rotation_tolerance"], f"{where}: rotation_tolerance", minimum=0)
    if all(x is None for x in (r.point, r.rotation_offset, r.tolerance, r.rotation_tolerance)):
        raise ProjectError(f"{where}: states nothing; give point, derive_from, offset or rotation_offset"
                           + (", tolerance or rotation_tolerance" if limits else ""))
    if d.get("status") is not None:
        r.status = choice(d["status"], f"{where}: status", STATUS)
    elif convention:
        raise ProjectError(f"{where}: missing 'status': say how this convention is known (documented, with a reference; derived; user)")
    if d.get("reference") is not None:
        r.reference = text(d["reference"], f"{where}: reference")
    if r.status == "documented" and not r.reference:
        raise ProjectError(f"{where}: status documented needs a reference: the document, its edition or address, and its date")
    if match:
        m = keys(d.get("match"), f"{where}: match", ("parts", "footprint"))
        r.parts, r.footprints = _globs(m.get("parts"), f"{where}: match: parts"), _globs(m.get("footprint"), f"{where}: match: footprint")
        if not (r.parts or r.footprints):
            raise ProjectError(f"{where}: needs match: {{parts: GLOB or [GLOB, ...], footprint: GLOB or [GLOB, ...]}} (references such as "
                               "J*, footprints as lib:name or name, such as Package_SO:SOIC-*)")
    return r


def _globs(v, where: str) -> tuple:
    return () if v is None else tuple(texts([v] if isinstance(v, str) else v, where))


def parse_groups(v, where: str, label: str, *, limits: bool, convention: bool) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or not v:
        raise ProjectError(f"{where}: expected a non-empty list of entries {{match: {{parts: ..., footprint: ...}}, ...}}, found {short_repr(v)}")
    return [parse_rule(x, f"{where} {i}", f"{label} {i}", limits=limits, convention=convention, match=True) for i, x in enumerate(v, 1)]


def parse_parts(v, where: str, label: str, *, limits: bool, convention: bool) -> dict:
    out = ref_map(v, where, lambda d, w: parse_rule(d, w, "", limits=limits, convention=convention))
    for ref, r in out.items():
        r.where = f"{label} {ref}"
    return out


# ---- the convention file

@dataclass
class Convention:
    path: str                      # relative to the project directory, as the evidence records it
    sha256: str
    name: str = ""
    source: str = ""
    frame: dict = field(default_factory=dict)
    default: Rule | None = None
    groups: list = field(default_factory=list)
    parts: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"the convention file {self.path}" + (f" ({self.name})" if self.name else "")

    def describe(self) -> dict:
        return {"path": self.path, "sha256": self.sha256, "name": self.name, "source": self.source}


def load_convention(project, rel, where: str, files: dict | None = None) -> Convention:
    """Read a convention file named in the intent: relative to the intent file and inside the project directory, like a model
    file. Its SHA-256 goes into ``files`` (path relative to the project directory) as soon as it is read, before it is parsed."""
    rel = text(rel, where)
    if os.path.isabs(rel) or "\\" in rel or "\0" in rel:
        raise ProjectError(f"{where}: {short_repr(rel)}: give the convention file relative to the intent file, with '/'")
    if project is None:
        raise ProjectError(f"{where}: a convention file is read relative to the intent file, and there is no project")
    root = os.path.realpath(project.root)
    path = os.path.realpath(project.resolve(rel))
    try:
        inside = os.path.commonpath([root, path]) == root
    except ValueError:
        inside = False
    if not inside:
        raise ProjectError(f"{where}: {rel} is outside the project directory; put the convention file (or a copy) inside it")
    if not os.path.exists(path):
        raise ProjectError(f"{where}: {rel}: no such file")
    if not os.path.isfile(path):
        raise ProjectError(f"{where}: {rel} is not a regular file")
    if os.path.getsize(path) > MAX_FILE:
        raise ProjectError(f"{where}: {rel} is larger than {MAX_FILE} bytes")
    data = read_input(path, ProjectError)
    key = os.path.relpath(path, root).replace(os.sep, "/")
    sha = hashlib.sha256(data).hexdigest()
    if files is not None:
        files[key] = sha
    w = f"convention file {key}"
    d = keys(load_yaml(path, "convention file", data), w, FILE_KEYS)
    if d.get("circuitique_convention") != "1":
        raise ProjectError(f"{w}: needs 'circuitique_convention: 1'")
    conv = Convention(key, sha)
    for k in ("name", "source"):
        if d.get(k) is not None:
            setattr(conv, k, text(d[k], f"{w}: {k}"))
    conv.frame = parse_frame(keys(d.get("frame"), f"{w}: frame", FRAME_KEYS), f"{w}: frame")
    if d.get("default") is not None:
        conv.default = parse_rule(d["default"], f"{w}: default", "convention default", limits=False, convention=True)
    conv.groups = parse_groups(d.get("groups"), f"{w}: groups", "convention groups", limits=False, convention=True)
    conv.parts = parse_parts(d.get("parts"), f"{w}: parts", "convention parts", limits=False, convention=True)
    if not (conv.frame or conv.default or conv.groups or conv.parts):
        raise ProjectError(f"{w}: states no convention (frame, default, groups or parts)")
    for r in (conv.default, *conv.groups, *conv.parts.values()):
        if r is not None and not r.source:
            r.source = conv.source
    return conv


# ---- resolution

@dataclass
class Resolved:
    """For one part: each field's value and the entry that states it; ``clashes`` lists fields that entries of one level state
    differently, as (field, [(value, entry), ...])."""

    values: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    clashes: list = field(default_factory=list)

    def status(self, *names) -> str:
        """The weakest status of the entries behind these fields; not established if one of them is not stated."""
        rules = [self.rules.get(n) for n in names]
        return "not established" if None in rules else min((r.status for r in rules), key=STRENGTH.get)


def _same(name: str, a, b) -> bool:
    return abs((a - b + 180) % 360 - 180) <= EPS if name == "rotation_offset" else a == b


def resolve(levels: list) -> Resolved:
    """``levels``: lists of the entries that cover the part, highest precedence first. A body centre's ``centre`` is looked up
    only for parts whose point is the body centre."""
    out = Resolved()
    for name in FIELDS:
        if name == "centre" and out.values.get("point") != "body_centre":
            continue
        for rules in levels:
            stating = [(r.get(name), r) for r in rules if r.get(name) is not None]
            if not stating:
                continue
            first = stating[0][0]
            if all(_same(name, v, first) for v, _ in stating):
                out.values[name], out.rules[name] = first, stating[0][1]
            else:
                out.clashes.append((name, stating))
            break
    return out


def show(name: str, v) -> str:
    """A field's value as it would be written."""
    if name == "centre":
        return f"offset [{v[1][0]:g}, {v[1][1]:g}]" if v[0] == "offset" else f"derive_from {v[1]}"
    if name in ("rotation_offset", "rotation_tolerance"):
        return f"{name} {v:g} deg"
    if name == "tolerance":
        return f"tolerance {v:g} mm"
    return f"{name} {v}"


__all__ = ["BOTTOM_OFFSET", "BOTTOM_ROTATION", "Convention", "DERIVE", "FRAME_NAMES", "POINTS", "Resolved", "Rule", "STATUS", "load_convention",
           "parse_frame", "parse_groups", "parse_origin", "parse_parts", "parse_rule", "resolve", "show"]
