"""The ``tolerances`` section of the intent file, applied to the parts the actual netlist puts into a scenario.

A distribution is a statement about purchased parts that no tool can check, so it must be written down with its source. If
the actual part carries a tolerance field that is wider than the stated tolerance, the statement does not describe the part
that is fitted, and nothing is computed from it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import math
import re

from ...model import LoadError
from ..project import ProjectError, need_keys, need_map, need_text
from ..quantity import QuantityError, parse
from ..spice.bindings import lookup, part_fields
from ..spice.deck import ZERO_OHM

DISTS = ("uniform", "normal", "truncated_normal")
GROUPS = "correlation"          # reserved key: a list of groups, not a reference
DEFAULT_FIELD = "Tolerance"


@dataclass
class Entry:
    key: str
    dist: str
    tolerance: float | None      # fraction; None: read from the field of the actual part
    field: str
    sigma_at_limit: float | None
    source: str


@dataclass
class Group:
    parts: list
    coefficient: float
    source: str


@dataclass
class Tolerances:
    entries: dict = field(default_factory=dict)
    groups: list = field(default_factory=list)


@dataclass
class Varied:
    ref: str
    nominal: float
    tolerance: float             # fraction of the nominal value
    entry: Entry

    @property
    def sigma(self) -> float:
        """Standard deviation of the relative deviation."""
        if self.entry.dist == "uniform":
            return self.tolerance / math.sqrt(3)
        k = self.entry.sigma_at_limit
        s = self.tolerance / k
        if self.entry.dist == "normal":
            return s
        inside = math.erf(k / math.sqrt(2))
        return s * math.sqrt(1 - 2 * k * math.exp(-k * k / 2) / math.sqrt(2 * math.pi) / inside)

    def record(self) -> dict:
        out = {"part": self.ref, "nominal": self.nominal, "dist": self.entry.dist, "tolerance": self.tolerance, "entry": self.entry.key,
               "from": "field of the actual part" if self.entry.tolerance is None else "intent file", "source": self.entry.source}
        if self.entry.sigma_at_limit:
            out["sigma_at_limit"] = self.entry.sigma_at_limit
        return out


@dataclass
class Resolved:
    varied: list = field(default_factory=list)
    groups: list = field(default_factory=list)          # Group, restricted to the varied parts
    held: list = field(default_factory=list)            # (ref, why)
    problems: list = field(default_factory=list)        # (text, the statement does not fit the actual part)
    notes: list = field(default_factory=list)


def fraction(v, where: str) -> float:
    """'1 %' -> 0.01. The percent sign is required, so that '1' cannot mean 100 %."""
    if not isinstance(v, str) or not v.rstrip().endswith("%"):
        raise ProjectError(f"{where}: expected a percentage, written like '1 %'")
    x = parse(v, where, "%") / 100
    if not 0 < x < 1:
        raise ProjectError(f"{where}: must be above 0 and below 100 %")
    return x


def parse_tolerances(section: dict) -> Tolerances:
    out = Tolerances()
    for key, raw in section.items():
        if key == GROUPS:
            continue
        w = f"tolerance {key}"
        if not isinstance(key, str) or not key.strip("*?[]"):
            raise ProjectError(f"{w}: expected a reference or a pattern that does not match everything")
        d = need_keys(need_map(raw, w), w, ("dist", "tolerance", "from", "field", "sigma_at_limit", "source"), ("dist", "source"))
        if d["dist"] not in DISTS:
            raise ProjectError(f"{w}: dist must be {', '.join(DISTS)}")
        if (d.get("tolerance") is None) == (d.get("from") is None):
            raise ProjectError(f"{w}: needs either tolerance, or 'from: field'")
        if d.get("from") is not None and d["from"] != "field":
            raise ProjectError(f"{w}: from must be field")
        sigma = None
        if d["dist"] == "uniform":
            if d.get("sigma_at_limit") is not None:
                raise ProjectError(f"{w}: sigma_at_limit does not go with a uniform distribution")
        else:
            if d.get("sigma_at_limit") is None:
                raise ProjectError(f"{w}: sigma_at_limit must say how many sigma the tolerance limit is")
            sigma = parse(d["sigma_at_limit"], f"{w}: sigma_at_limit")
            if not 0.5 <= sigma <= 10:
                raise ProjectError(f"{w}: sigma_at_limit must be from 0.5 to 10")
        out.entries[key] = Entry(key, d["dist"], fraction(d["tolerance"], f"{w}: tolerance") if d.get("tolerance") is not None else None,
                                 need_text(d["field"], f"{w}: field") if d.get("field") is not None else DEFAULT_FIELD, sigma,
                                 need_text(d["source"], f"{w}: source"))
    raw = section.get(GROUPS)
    if raw is not None and not isinstance(raw, list):
        raise ProjectError(f"tolerances: {GROUPS} must be a list of groups")
    seen: set = set()
    for i, g in enumerate(raw or []):
        w = f"tolerances: {GROUPS} group {i + 1}"
        g = need_keys(need_map(g, w), w, ("parts", "coefficient", "source"), ("parts", "coefficient", "source"))
        parts = text_list(g["parts"], f"{w}: parts")
        if len(parts) < 2 or any(c in p for p in parts for c in "*?["):
            raise ProjectError(f"{w}: parts must be two or more references")
        if seen & set(parts):
            raise ProjectError(f"{w}: {sorted(seen & set(parts))[0]} is in two groups")
        seen |= set(parts)
        c = parse(g["coefficient"], f"{w}: coefficient")
        if not -1 / (len(parts) - 1) < c < 1:
            raise ProjectError(f"{w}: coefficient must be above {-1 / (len(parts) - 1):g} and below 1")
        out.groups.append(Group(parts, c, need_text(g["source"], f"{w}: source")))
    return out


def text_list(v, where: str) -> list:
    if not isinstance(v, list) or not v or any(not isinstance(x, str) or not x for x in v) or len(set(v)) != len(v):
        raise ProjectError(f"{where}: expected a list of different names")
    return list(v)


def contradicts(part, e: Entry) -> str:
    """Why the fields of the actual part do not agree with a stated tolerance ('' if they do, or if there is none). A field
    that is present but cannot be read may say anything, so it counts as a disagreement."""
    for name, texts in sorted(part_fields(part).items()):
        if (name.strip().lower() != e.field.strip().lower() and not name.strip().lower().startswith("tol")) or texts <= {"", "~"}:
            continue
        got, why = field_tolerance(part, name)
        if got is None:
            return f"{part.ref} is stated to be within {e.tolerance * 100:g} %, but its {name} field cannot be compared with that: {why}"
        if got > e.tolerance * (1 + 1e-9):
            return f"{part.ref} is stated to be within {e.tolerance * 100:g} %, but the {name} field of the actual part says {got * 100:g} %"
    return ""


def field_tolerance(part, name: str):
    """(fraction or None, problem text) from the field of the actual part."""
    got = part_fields(part).get(name, set())
    if len(got) != 1:
        return None, f"{part.ref} has {'no' if not got else 'conflicting'} {name} field in the actual design"
    text = next(iter(got))
    try:
        return fraction(re.sub(r"\A(?:±|\+/-) ?", "", text), f"{part.ref}: field {name}"), ""
    except (QuantityError, ProjectError) as e:
        return None, str(e)


def variable_parts(deck, design) -> dict:
    """ref -> value of the R, C, L parts in the deck that are simulated by their value."""
    return {e.ref: e.value for e in deck.elements if e.letter in "RCL" and e.ref in deck.terminals and e.ref in design.parts}


def matches(ref: str, pattern: str) -> bool:
    return ref == pattern or (any(c in pattern for c in "*?[") and fnmatchcase(ref, pattern))


def resolve(deck, design, tol: Tolerances, keys=None, require=(), only=None) -> Resolved:
    """``keys``: use only these entries. ``require``: parts that must have a declared tolerance. ``only``: vary only these."""
    out = Resolved()
    entries = tol.entries if keys is None else {k: tol.entries[k] for k in keys}
    values = variable_parts(deck, design)
    zero = {e.ref for e in deck.elements if e.letter == "R" and e.ref in values and e.value <= ZERO_OHM}
    clash = {s.name for s in (*deck.scenario.sources, *deck.scenario.loads)} & set(values)
    for ref in sorted(clash):
        out.problems.append((f"{ref} is both a part and an external source or load of the scenario", False))
    for pattern in require:
        hits = [r for r in values if matches(r, pattern)]
        if not hits:
            out.problems.append((f"{pattern} must have a declared tolerance, but no resistor, capacitor or inductor of the simulated design matches it", False))
    for pattern in only or ():
        if not any(matches(r, pattern) for r in values):
            out.problems.append((f"{pattern} is to be varied, but no resistor, capacitor or inductor of the simulated design matches it", False))
    for ref in sorted(values):
        needed = any(matches(ref, p) for p in require)
        if only and not any(matches(ref, p) for p in only):
            if needed:
                out.problems.append((f"{ref} must be varied, but the requirement does not list it", False))
            out.held.append((ref, "not selected"))
            continue
        try:
            hit = lookup(entries, ref, "tolerance entry")
        except LoadError as e:
            out.problems.append((str(e), False))
            continue
        if hit is None:
            if needed or (only and any(matches(ref, p) for p in only)):
                out.problems.append((f"no tolerance is declared for {ref}, which the requirement says must have one", False))
            out.held.append((ref, "no tolerance declared"))
            continue
        e = hit[1]
        if ref in zero:
            out.held.append((ref, "0 ohm"))
            continue
        if e.tolerance is None:
            got, why = field_tolerance(design.parts[ref], e.field)
            if got is None:
                out.problems.append((f"the tolerance of {ref} is to be read from the design: {why}", True))
                continue
            out.varied.append(Varied(ref, values[ref], got, e))
            continue
        why = contradicts(design.parts[ref], e)
        if why:
            out.problems.append((why, True))
            continue
        out.varied.append(Varied(ref, values[ref], e.tolerance, e))
    for ref in sorted(set(deck.terminals) - set(values)):
        out.held.append((ref, "simulated by a model, whose parameters are not varied"))
    idle = [k for k in entries if not any(matches(ref, k) for ref in values)]
    if idle:
        out.notes.append(f"tolerance entries that match no resistor, capacitor or inductor simulated here: {', '.join(idle)}")
    have = {v.ref for v in out.varied}
    for g in tol.groups:
        inside = [p for p in g.parts if p in have]
        for p in g.parts:
            if p not in design.parts:
                out.problems.append((f"the correlation group {', '.join(g.parts)} names {p}, which is not a part of the actual design", False))
        if len(inside) > 1:
            out.groups.append(Group(inside, g.coefficient, g.source))
        if len(inside) < len(g.parts):
            out.notes.append(f"correlation group {', '.join(g.parts)}: {', '.join(p for p in g.parts if p not in have)} is not varied here")
    return out
