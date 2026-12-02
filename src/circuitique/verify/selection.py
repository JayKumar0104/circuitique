"""Which mutants a coverage campaign makes: one vocabulary for the command line, the project file and the interface.

A selector is ``KEY=VALUE[,VALUE...]``. The values of one selector are alternatives; several selectors must all hold. Values
are case-sensitive globs (``*``, ``?``, ``[...]``); a value equal to a name always matches it. The keys::

    operator     the operator's name                      category   its category (design, inconsistency, ...)
    part         a reference among the parts it changes   pin        REF.PIN among the pins it changes
    net          a net among the nets it changes; a root-sheet net ``/X`` may be written ``X``
    footprint    the footprint (``lib:name``, or ``name``) of a part it changes
    pad          REF.PAD among the board pads it changes   artifact   the artifact that is wrong (design, bom, board, ...)
    requirement  the requirement an intent mutant changes  scenario   the scenario an intent mutant changes

What a mutant changes (its subjects) is stated by its operator before anything is made, as far as the unmutated files tell;
where an operator cannot tell, that key never selects its mutants (``wire_deleted`` names no pin and no net). After the
witness, a selected mutant must show a selected subject in what was confirmed, or it is invalid. Each value must name
something the project has, so a typing error stops the campaign before anything runs. A named target of the project file
is a selection too; several targets are alternatives, and ``--select`` conditions apply to each of them.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import fnmatch
import hashlib
import json
import re

from ..model import LoadError

KEYS = ("operator", "category", "part", "pin", "net", "footprint", "pad", "artifact", "requirement", "scenario")
SUBJECTS = {"part": "parts", "pin": "pins", "net": "nets", "pad": "pads"}      # key -> entry of a mutant's subjects
CONFIRMED = ("part", "pin", "net", "footprint", "pad")      # keys checked again against what the witness confirmed
ENABLING = ("part", "pin", "net")       # with one of these, the operators made only for a selection are made too
ARTIFACTS = ("design", "schematic", "netlist", "board", "bom", "placement", "kicad_pos", "gerbers", "drill", "ipc356", "intent", "spec",
             "evidence", "tool")
_GLOB = re.compile(r"[*?\[]")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}\Z")


class SelectionError(LoadError):
    """A selector that is malformed or ambiguous, or that names nothing the project has. Nothing has run."""


@dataclass(frozen=True)
class Condition:
    """One selector: the mutant has one of ``values`` under ``key``."""

    key: str
    values: tuple

    @property
    def text(self) -> str:
        return f"{self.key}={','.join(self.values)}"


@dataclass(frozen=True)
class Target:
    """A named selection of the project file."""

    name: str
    conditions: tuple
    engines: tuple = ()
    text: str = ""


def condition(key, values, where: str = "") -> Condition:
    """A checked condition; ``where`` starts every message."""
    if key not in KEYS:
        raise SelectionError(f"{where}unknown key {key!r} (known: {', '.join(KEYS)})")
    out: list = []
    for v in values:
        if not isinstance(v, str):
            raise SelectionError(f"{where}{key}: {v!r} is not text")
        v = v.strip()
        if not v:
            raise SelectionError(f"{where}{key}= has an empty value")
        if key in ("pin", "pad") and "." not in v and not _GLOB.search(v):
            raise SelectionError(f"{where}a {key} is written REF.{'PIN' if key == 'pin' else 'PAD'}, for example R1.2 (not {v!r})")
        if v not in out:
            out.append(v)
    if not out:
        raise SelectionError(f"{where}{key}= names no value")
    return Condition(key, tuple(out))


def parse(text) -> Condition:
    """``KEY=VALUE[,VALUE...]`` as typed on the command line."""
    if not isinstance(text, str) or "=" not in text:
        raise SelectionError(f"selector {text!r}: expected KEY=VALUE[,VALUE...] with KEY one of {', '.join(KEYS)}")
    key, _, rest = text.partition("=")
    return condition(key.strip(), rest.split(","), f"selector {text!r}: ")


def is_glob(value: str) -> bool:
    return bool(_GLOB.search(value))


def hit(key: str, value: str, name: str) -> bool:
    """Whether ``value`` (a glob) matches ``name`` under ``key``."""
    if name == value or fnmatch.fnmatchcase(name, value):
        return True
    if key == "net":       # a net of the root sheet, written without its "/"
        return not value.startswith("/") and name.startswith("/") and (name[1:] == value or fnmatch.fnmatchcase(name[1:], value))
    if key == "footprint" and ":" not in value and ":" in name:
        short = name.partition(":")[2]
        return short == value or fnmatch.fnmatchcase(short, value)
    return False


def names_of(key: str, m, footprints=None, seen: dict | None = None) -> tuple:
    """What a mutant has under ``key``: its operator, category, artifact, requirement and scenario, or its subjects (``seen``
    replaces them with what was confirmed). ``footprints(ref)`` gives the footprints of a part."""
    if key == "operator":
        return (m.operator,)
    if key == "category":
        return (m.category,)
    if key == "artifact":
        return (m.where,)
    if key in ("requirement", "scenario"):
        v = getattr(m, key, None)
        return (v,) if v else ()
    subjects = seen if seen is not None else (getattr(m, "subjects", None) or {})
    if key == "footprint":
        return tuple(f for p in subjects.get("parts", ()) for f in (footprints(p) if footprints else ()))
    return tuple(subjects.get(SUBJECTS[key], ()))


def holds(c: Condition, m, footprints=None, seen: dict | None = None) -> bool:
    return any(hit(c.key, v, n) for n in names_of(c.key, m, footprints, seen) for v in c.values)


@dataclass(frozen=True)
class Selection:
    """``clauses``: a mutant is selected when it meets every condition of one clause (a clause per named target, each with the
    ``--select`` conditions; one clause of those alone without a target). No clause: every mutant, as without a selection.
    ``engines``: the engines that are run (none named: all)."""

    clauses: tuple
    selectors: tuple = ()
    named: tuple = ()
    engines: tuple = ()

    @property
    def selects(self) -> bool:
        return bool(self.clauses)

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps([[c.text for c in k] for k in self.clauses]).encode()).hexdigest()[:16]

    def text(self) -> str:
        """The clauses, as one line."""
        return " or ".join("(" + " and ".join(c.text for c in k) + ")" if len(self.clauses) > 1 and len(k) > 1 else
                           " and ".join(c.text for c in k) for k in self.clauses)

    def excludes(self, name: str, category: str, targeted: bool = False) -> str:
        """Why no mutant of an operator can be selected, from its name and category alone; "" if one can. ``targeted``: an
        operator that is made only for a selection."""
        why = ""
        for k in self.clauses:
            wrong = [c for c in k if c.key in ("operator", "category") and not any(hit(c.key, v, name if c.key == "operator" else category) for v in c.values)]
            if not wrong and targeted and not self.enables(k, name):
                wrong = [None]
            if not wrong:
                return ""
            why = why or (f"not selected by {wrong[0].text}" if wrong[0] is not None else
                          f"made only when it is named (operator={name}) or a part, pin or net is selected")
        return why

    @staticmethod
    def enables(clause, name: str) -> bool:
        """Whether a clause makes an operator that is made only for a selection: it names it, or selects a part, pin or net."""
        return any(c.key in ENABLING for c in clause) or any(c.key == "operator" and any(hit("operator", v, name) for v in c.values) for c in clause)

    def matches(self, m, footprints=None, targeted: bool = False) -> tuple:
        """Indices of the clauses that a mutant meets, by what it states before it is made."""
        return tuple(i for i, k in enumerate(self.clauses) if all(holds(c, m, footprints) for c in k) and (not targeted or self.enables(k, m.operator)))

    def confirms(self, m, clauses, seen: dict, footprints=None) -> bool:
        """Whether what the witness confirmed (``seen``: parts, pins, nets, pads) meets the subject conditions of one of the
        clauses the mutant was selected by. A clause without such a condition holds by the witness alone."""
        return any(all(holds(c, m, footprints, seen) for c in self.clauses[i] if c.key in CONFIRMED) for i in clauses)

    def validate(self, known: dict) -> None:
        """Every value must match something the project has (``known``: key -> names), and a net written without its "/"
        must not stand for two nets. Raises SelectionError naming every problem."""
        problems, done = [], set()
        for c in (c for k in self.clauses for c in k):
            for v in c.values:
                if (c.key, v) in done:
                    continue
                done.add((c.key, v))
                names = known.get(c.key) or ()
                got = sorted({n for n in names if hit(c.key, v, n)})
                if not got:
                    near = [] if is_glob(v) else difflib.get_close_matches(v, sorted(names), 3, 0.6)
                    problems.append(f"{c.key}={v} matches nothing in this project" + (f" (did you mean {', '.join(near)}?)" if near else ""))
                elif c.key == "net" and not is_glob(v) and len(got) > 1:
                    problems.append(f"net={v} is ambiguous: it stands for {', '.join(got)}; write the full name")
        if problems:
            raise SelectionError("; ".join(problems))

    def check_engines(self, known) -> None:
        bad = [e for e in self.engines if e not in known]
        if bad:
            raise SelectionError(f"no such engine: {', '.join(bad)} (known: {', '.join(known)})")

    def describe(self) -> dict:
        """Plain data for the report."""
        return {"selectors": [c.text for c in self.selectors], "clauses": [[c.text for c in k] for k in self.clauses],
                "named": [{"name": t.name, "select": {c.key: list(c.values) for c in t.conditions}, "engines": list(t.engines), "text": t.text}
                          for t in self.named], "engines": list(self.engines) or None}


def build(select=(), targets=(), engines=(), defined: dict | None = None) -> Selection | None:
    """The selection of a campaign: ``select`` selector texts, ``targets`` names of the project file's targets (``defined``:
    name -> Target), ``engines`` engine names. Without any of them: None (an untargeted campaign). Engines named by
    ``engines`` are run; otherwise those the targets name, if every target names some; otherwise all."""
    conds = tuple(parse(s) for s in select or ())
    named: list = []
    for name in targets or ():
        t = (defined or {}).get(name)
        if t is None:
            have = sorted(defined or {})
            raise SelectionError(f"target {name!r} is not defined in the project file's coverage section"
                                 + (f" (defined: {', '.join(have)})" if have else " (it defines no target)"))
        if t not in named:
            named.append(t)
    for e in engines or ():
        if not isinstance(e, str) or not _NAME.match(e):
            raise SelectionError(f"engine {e!r}: expected an engine name")
    clauses = tuple((*t.conditions, *conds) for t in named) if named else ((conds,) if conds else ())
    eng = tuple(dict.fromkeys(engines or ()))
    if not eng and named and all(t.engines for t in named):
        eng = tuple(dict.fromkeys(e for t in named for e in t.engines))
    if not clauses and not eng:
        return None
    return Selection(clauses, conds, tuple(named), eng)
