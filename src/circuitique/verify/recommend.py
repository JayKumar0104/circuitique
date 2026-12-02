"""Recommendations: which independent fact or requirement would close a gap that a report shows, and how to test that it does.

``from_coverage``, ``from_mutation`` (structural ``mutate --json``), ``from_verification`` and ``from_configuration`` read a
report or the project and say, per gap, what is missing: the fact to establish and where it has to come from (the design
intent, a data sheet, the assembler), the kind of requirement that states it, a template whose every value is an
``<ENGINEER: ...>`` placeholder, and a targeted command that shows whether the new requirement notices the defect. ``merge``
groups recommendations that ask for the same thing and orders them. Pure functions over plain data and the loaded project
(of which they read the specification and the project file, and the netlist only for the stock symbol of a part, never a
value); deterministic; no network.

A recommendation never states a value, a rating, a threshold or a convention, never says that a scenario or a part does not
matter, and changes no verdict and no count: withheld, unsupported and missed stay what they are, and a defect that some check
detected is never a gap. Templates name references, pins and requirement ids, never a value read from the design.

Categories:

- ``missing_requirement``     nothing in the intent states the fact (no value in the specification, no rating requirement);
- ``requirement_scope``       a requirement exists, but what it states leaves the subject or the aspect out (a compare list, a
                              parts list, ignore_parts), or it never failed on a defect in its scope;
- ``unexplained_miss``        a requirement in scope that states the fact passed anyway;
- ``incomplete_model``        a simulated result withheld on a model fact that is not established;
- ``inadequate_scenario``     a scenario fact that is not established, or a stress the stated scenarios may not reach;
- ``artifact_currency``       a derived file that nothing shows to be current or consistent with its source;
- ``unsupported_capability``  no kind of requirement examines the defect.

Observed recommendations (``basis: observed``) rest on executed mutants or verification results, general ones on the project
file alone. Order: uncovered defects observed (most first), concern (independent intent, model applicability, scenario,
artifact consistency, configuration), the user's critical parts (``coverage: {critical: {REF: reason}}`` in the project
file), whether the engine that evaluates the requirement is available as far as the report says; ties by the recommendation's
key (category, kind, missing information, subjects). Before all of that: a recommendation whose evidence is only what the
author excluded on purpose (ignore_parts, ignore_pins, a compare list that leaves a column out) comes after every other one,
whatever its count (``priority.deliberate_exclusion``); it is listed so that the choice can be confirmed. Ids follow that
order.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex

from ..model import LoadError, decode_input, read_input

FORMAT = 1
CATEGORIES = ("missing_requirement", "requirement_scope", "unexplained_miss", "incomplete_model", "inadequate_scenario",
              "artifact_currency", "unsupported_capability")
CONCERNS = ("independent intent", "model applicability", "scenario", "artifact consistency", "configuration")
ORIGINS = ("coverage", "mutation", "verification", "configuration")
OBSERVED = ORIGINS[:3]
SELECT_KEYS = ("part", "pin", "net", "footprint", "pad", "artifact", "requirement", "scenario", "category", "operator")
SUBJECT_KEYS = ("part", "pin", "net", "footprint", "pad")
BROAD_CAP = 4           # targets per operator of a recommended selection that names no subject
VALUE_OPERATORS = ("value_x10", "value_div10", "value_plus20pct")
_ENGINE = (("structure.", "structural"), ("erc.", "kicad"), ("drc.", "kicad"), ("artifact.", "kicad"), ("sim.", "ngspice"),
           ("rating.", "ngspice"), ("mfg.", "manufacturing"), ("stat.", "statistics"), ("fault.", "statistics"))
_COLUMN_ENGINE = {"structural_netlist": "structural", "structural_board": "structural", "erc": "kicad", "drc": "kicad", "currency": "kicad",
                  "deck": "ngspice", "simulation": "ngspice", "ratings": "ngspice", "statistics": "statistics", "bom": "manufacturing",
                  "bom_intent": "manufacturing", "placement": "manufacturing", "mechanical": "manufacturing", "fabrication": "manufacturing"}
_ENGINE_VERIFICATION = {"structural": "structure", "kicad": "artifact", "ngspice": "simulation", "manufacturing": "manufacturing",
                        "statistics": "simulation"}
_ORIENT = "where each listed part goes on the board and which way its pin 1 points"
# what a requirement kind would state about a defect, by the artifact that is wrong and the aspect it changes:
# (kind, roles the project must name for it to apply, what it states)
_OPTIONS = {
    ("design", "position"): [("mfg.edge", ("board",), "which parts may reach past the board edge, and how far"),
                             ("mfg.orientation", ("board",), _ORIENT)],
    ("design", "geometry"): [("mfg.edge", ("board",), "which parts may reach past the board edge, and how far"),
                             ("drc.clean", ("board",), "that KiCad's design rules hold")],
    ("design", "orientation"): [("mfg.orientation", ("board",), _ORIENT)],
    ("design", "layout"): [("drc.connected", ("board",), "that every connection is routed"), ("drc.clean", ("board",), "that KiCad's design rules hold")],
    ("board", "connectivity"): [("structure.board", ("spec", "netlist", "board"), "that the board's pads carry the netlist's nets"),
                                ("drc.parity", ("board", "schematic"), "that the board matches the schematic")],
    ("board", "layout"): [("drc.connected", ("board",), "that every connection is routed"), ("drc.clean", ("board",), "that KiCad's design rules hold")],
    ("board", "position"): [("artifact.placement_current", ("placement|kicad_pos",), "that the placement file is an export of the current board"),
                            ("artifact.fabrication_current", ("gerbers",), "that the fabrication files are an export of the current board"),
                            ("mfg.orientation", ("board",), _ORIENT)],
    ("board", "orientation"): [("artifact.placement_current", ("placement|kicad_pos",), "that the placement file is an export of the current board"),
                               ("artifact.fabrication_current", ("gerbers",), "that the fabrication files are an export of the current board"),
                               ("mfg.orientation", ("board",), _ORIENT)],
    ("schematic", ""): [("artifact.netlist_current", ("schematic", "netlist"), "that the netlist is an export of the current schematic")],
    ("gerbers", ""): [("mfg.fab_files", ("gerbers",), "that the fabrication files are complete and agree with the board"),
                      ("artifact.fabrication_current", ("board", "gerbers"), "that the fabrication files are an export of the current board")],
}
_OPTIONS[("drill", "")] = _OPTIONS[("gerbers", "")]
_BOM_COLUMN = {"bom_value": "value", "bom_mpn": "mpn", "bom_footprint": "footprint", "bom_quantity": "quantity"}
_BOM_COMPARE = ("value", "footprint", "quantity", "mpn", "manufacturer")
_CURRENCY = {"netlist": ("schematic", ["artifact.netlist_current"]), "bom": ("schematic", ["artifact.bom_current", "mfg.bom_consistency"]),
             "placement": ("board", ["mfg.placement_position", "artifact.placement_current"]), "kicad_pos": ("board", ["artifact.placement_current"]),
             "gerbers": ("board", ["artifact.fabrication_current", "mfg.fab_files"]), "drill": ("board", ["artifact.fabrication_current", "mfg.fab_files"]),
             "ipc356": ("board", ["mfg.fab_files"])}
# what each currency or consistency requirement needs the project to name
_KIND_NEEDS = {"artifact.netlist_current": ("schematic", "netlist"), "artifact.bom_current": ("schematic", "bom"), "mfg.bom_consistency": ("netlist", "bom"),
               "artifact.placement_current": ("board",), "mfg.placement_position": ("board", "placement"), "artifact.fabrication_current": ("board",),
               "mfg.fab_files": ("board",)}
_RATING_DATA = re.compile(r"has no (?:\S+ )+field in the actual design|there is no component data for|names no source for its ratings|"
                          r"has no (?:voltage|power|current) rating|needs absolute_maximum and derating|has no (?:absolute_maximum|recommended)\b|"
                          r"is not a rating with the unit")
# KiCad's stock symbols of resistors, capacitors and inductors: what a part is where its reference does not say (RF1, CG1). The
# same list as the value operators use (mutators.PASSIVE_SYMBOLS), so a recommended selection makes the mutant it names.
PASSIVE_SYMBOLS = frozenset({"Device:R", "Device:R_Small", "Device:R_US", "Device:R_Small_US", "Device:C", "Device:C_Small", "Device:C_Polarized",
                             "Device:C_Polarized_Small", "Device:C_Polarized_US", "Device:C_Polarized_Small_US", "Device:CP", "Device:CP_Small",
                             "Device:L", "Device:L_Small"})
_PIN_LINE = re.compile(r"(?P<ref>[^\s.:]+)\.(?P<pin>[^\s:]+): (?P<old>\S+) -> ")
# operators whose subjects are the net of a label or power symbol (pin= would not select them), and one with no subject at all
_NET_OPERATORS = ("label_deleted", "label_renamed", "power_symbol_deleted", "copper_not_updated", "schematic_net_stale")
_NO_SUBJECT = ("wire_deleted",)


# ---- small helpers

def engine_of(kind: str | None) -> str | None:
    """The engine that evaluates a requirement kind."""
    return next((name for prefix, name in _ENGINE if kind and kind.startswith(prefix)), None)


def _verification(kind: str | None, where: str = "design") -> str:
    if kind:
        return ("structure" if kind.startswith("structure.") else "rating" if kind.startswith("rating.") else
                "simulation" if kind.startswith(("sim.", "stat.", "fault.")) else "manufacturing" if kind.startswith("mfg.") else "artifact")
    return "structure" if where == "design" else "manufacturing" if where in ("bom", "placement", "kicad_pos", "gerbers", "drill", "ipc356") else "artifact"


def _key(text: str) -> str:
    """A YAML key or item: plain where that is unambiguous, otherwise quoted."""
    plain = re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)?", text) and text.lower() not in (
        "y", "n", "yes", "no", "on", "off", "true", "false", "null")
    return text if plain else json.dumps(text)


def _ph(text: str) -> str:
    """A placeholder the engineer replaces; it is never a value."""
    return json.dumps(f"<ENGINEER: {text}>")


def _names(items, limit: int = 8) -> str:
    items = list(items)
    if not items:
        return "-"
    head = ", ".join(items[:limit])
    return head + (f" and {len(items) - limit} more" if len(items) > limit else "")


_NUMBER = re.compile(r"(?<![\w.:/-])[-+]?\d+(?:\.\d+)?(?![\w.])")


def _plain(text: str, limit: int = 240) -> str:
    """The words of a reason or a finding without the design's numbers: parenthesised details that hold a number are left out, and
    the text ends before the first number that is not part of a name (a coordinate, a value, a measurement)."""
    text = re.sub(r"\s*\([^()]*\d[^()]*\)", "", str(text or ""))
    m = _NUMBER.search(text)
    if m:
        text = text[:m.start()].rstrip(" ,;:=(") + " ..."
    return text[:limit]


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else many or word + 's'}"


def _expand(text: str) -> list:
    """References of an entry such as ``J1,J2`` or ``R1-R4`` (globs kept as they are)."""
    out = []
    for tok in re.split(r"[,;\s]+", re.sub(r"\s*-\s*", "-", str(text).strip())):
        m = re.fullmatch(r"([A-Za-z_]+)([0-9]+)-(?:\1)?([0-9]+)", tok)
        if m and 0 <= int(m.group(3)) - int(m.group(2)) <= 10000:
            out += [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif tok:
            out.append(tok)
    return out


def _covers(listed, ref: str) -> bool:
    """Whether a stated list of parts (references, ranges or globs; None: no restriction) includes ``ref``."""
    if listed is None:
        return True
    items = listed if isinstance(listed, (list, tuple)) else [listed]
    return any(tok == ref or fnmatch.fnmatchcase(ref, tok) for x in items for tok in _expand(x))


def _cmd(args) -> str:
    return " ".join(shlex.quote(str(a)) for a in args)


def _coverage_cmd(project_file: str, select: dict, engine: str | None = None, extra=()) -> str:
    """A targeted coverage command. A selection that names no subject (part, pin, net, footprint, pad) would make every target of
    the operators it keeps, so it is capped at ``BROAD_CAP`` targets per operator."""
    args = ["circuitique", "coverage", project_file]
    if engine:
        args += ["--engine", engine]
    named = False
    for key in SELECT_KEYS:
        vals = [v for v in select.get(key, []) if v and "," not in v]
        if vals:
            args += ["--select", f"{key}={','.join(sorted(set(vals)))}"]
            named = named or key in SUBJECT_KEYS
    if not named and "--max-per-operator" not in extra:
        args += ["--max-per-operator", str(BROAD_CAP)]
    return _cmd([*args, *extra])


def _union(group: list, key: str) -> list:
    return sorted({x for o in group for x in o.get(key, [])})


def _selection(group: list) -> dict:
    out: dict = {}
    for o in group:
        for k, vs in o.get("select", {}).items():
            out.setdefault(k, set()).update(vs)
    return {k: sorted(v) for k, v in out.items()}


def _info(group: list, key: str, default=None):
    return next((o["info"][key] for o in group if o["info"].get(key) is not None), default)


def _obs(cls: str, origin: str, evidence: dict, *, uncovered: bool = False, parts=(), pins=(), nets=(), artifacts=(), requirements=(),
         select=None, available=None, **info) -> dict:
    """One observed (or stated) gap. Plain JSON, so that recommendations can be merged again after a round trip."""
    return {"cls": cls, "origin": origin, "evidence": evidence, "uncovered": uncovered, "parts": sorted(set(parts)), "pins": sorted(set(pins)),
            "nets": sorted(set(nets)), "artifacts": sorted(set(artifacts)), "requirements": sorted(set(requirements)),
            "select": {k: sorted(set(v)) for k, v in (select or {}).items() if v}, "available": available, "info": info}


# ---- what the project states (read only; the design files are never read here)

class Intent:
    """The requirements, the specification and the critical parts of a project, read once. Everything is optional."""

    def __init__(self, project=None):
        self.project = project
        self.reqs = {r.id: r for r in project.intent.requirements} if project is not None else {}
        self.kinds = {r.kind for r in self.reqs.values()}
        self.arts = set(project.artifacts) if project is not None else set()
        self.file = os.path.basename(project.path) if project is not None and project.path else "project.yaml"
        self.spec = _load_spec(project)
        self.critical = critical_parts(project)
        self._symbols: dict | None = None

    def known(self) -> bool:
        return self.project is not None

    def passive(self, ref: str) -> bool:
        """Whether ``ref`` is a resistor, capacitor or inductor the value operators change: by its reference (R1, C2, L3), else by
        its stock symbol in the project's netlist. Only the symbol is read there, never a value."""
        if re.match(r"[RCL]\d", ref):
            return True
        if self._symbols is None:
            self._symbols = {}
            path = self.project.artifact("netlist") if self.project is not None else None
            if path and os.path.isfile(path):
                from ..netlist import load_netlist
                try:
                    self._symbols = {r: f"{p.lib}:{p.libpart}" for r, p in load_netlist(path).parts.items() if p.lib and p.libpart}
                except (LoadError, OSError, RecursionError, ValueError):
                    pass
        return self._symbols.get(ref) in PASSIVE_SYMBOLS

    def kind_of(self, rid: str) -> str | None:
        r = self.reqs.get(rid)
        return r.kind if r is not None else None

    def of_kind(self, *patterns) -> list:
        return [r for r in self.reqs.values() if any(r.kind == p or (p.endswith("*") and r.kind.startswith(p[:-1])) for p in patterns)]

    def part(self, ref: str, what: str | None = None) -> tuple:
        """What the specification says about a part: (state, glob). State: stated, unstated (named without ``what``), ignored
        (not named, matches ignore_parts), unnamed, unknown (no specification was read)."""
        if self.spec is None:
            return "unknown", None
        if ref in self.spec.parts:
            return ("stated" if what is None or self.spec.parts[ref].get(what) not in (None, "") else "unstated"), None
        g = next((g for g in self.spec.ignore_parts if fnmatch.fnmatchcase(ref, g)), None)
        return ("ignored", g) if g else ("unnamed", None)

    def pin(self, ref: str, pin: str) -> tuple:
        state, g = self.part(ref)
        if state != "stated":
            return state, g
        g = next((g for g in self.spec.ignore_pins if fnmatch.fnmatchcase(f"{ref}.{pin}", g)), None)
        return ("ignored_pin", g) if g else ("stated", None)

    def manufacturing_states(self, ref: str, field: str) -> bool:
        """Whether the intent's manufacturing.parts states ``field`` (value, footprint, populated, mpn) for ``ref``."""
        parts = ((self.project.intent.manufacturing or {}).get("parts") or {}) if self.project is not None else {}
        return isinstance(parts, dict) and any(isinstance(v, dict) and v.get(field) is not None and _covers(k, ref) for k, v in parts.items())


def _load_spec(project):
    path = project.artifact("spec") if project is not None else None
    if not path or not os.path.isfile(path):
        return None
    from ..spec import load_spec
    try:
        return load_spec(path)
    except (LoadError, OSError, RecursionError, ValueError):
        return None


def critical_parts(project) -> dict:
    """REF -> reason from the project file's optional ``coverage: {critical: {REF: reason}}`` section; {} when there is none.
    Read from the loaded project where it has the section, else from the project file as written. Keys may be lists or ranges
    (``J1,J2``, ``R1-R4``) or globs."""
    if project is None:
        return {}
    cov = getattr(project, "coverage", None)
    crit = cov.get("critical") if isinstance(cov, dict) else getattr(cov, "critical", None)
    if crit is None and getattr(project, "path", None) and os.path.isfile(project.path):
        from .project import load_yaml
        try:
            raw = load_yaml(project.path, "project")
        except (LoadError, OSError, RecursionError, ValueError):
            raw = None
        sec = raw.get("coverage") if isinstance(raw, dict) else None
        crit = sec.get("critical") if isinstance(sec, dict) else None
    if not isinstance(crit, dict):
        return {}
    return {str(k): "" if v is None else str(v) for k, v in crit.items()}


def _critical_of(parts, critical: dict) -> list:
    return [{"part": p, "reason": next(v for k, v in critical.items() if _covers(k, p))} for p in parts if any(_covers(k, p) for k in critical)]


# ---- coverage reports

def _available(statuses: dict, engine: str | None):
    s = statuses.get(engine)
    return True if s == "completed" else False if s == "unavailable" else None


def _pins_of(m: dict) -> list:
    subj = m.get("subjects") or {}
    if subj.get("pins"):
        return [str(p) for p in subj["pins"]]
    return sorted({f"{x.group('ref')}.{x.group('pin')}" for line in m.get("observed") or () for x in [_PIN_LINE.match(str(line))] if x})


def from_coverage(rep: dict, project=None) -> list:
    """Recommendations from a coverage report: one per group of defects that no check detected (``analysis.residual``), per
    requirement that never failed on a defect in its scope (not for a targeted campaign, whose few mutants say nothing about the
    others), and per rating requirement that could not be evaluated for want of rating data. Defects detected by some check,
    inside or outside its declared scope, are no gap. ``project`` (optional) lets the explanation use what the intent states;
    without it a recommendation says what could not be checked."""
    _need(rep, "coverage")
    return _finish(_coverage_obs(rep, Intent(project)), critical_parts(project))


class _Cov:
    """What a coverage report says beside its mutants, and what the project states."""

    def __init__(self, rep: dict, it: Intent):
        base = rep.get("baseline") or {}
        self.it = it
        self.stated = set(base.get("stated") or {}) | it.kinds
        self.statuses = {e.get("engine"): e.get("status") for e in base.get("engines") or []}
        self.titles = {c["key"]: c.get("title", c["key"]) for c in rep.get("columns") or []}
        self.not_passing = [x for x in base.get("not_passing") or [] if isinstance(x, dict)]

    def available(self, engine: str | None):
        return _available(self.statuses, engine)

    def silent(self, *prefixes) -> list:
        """Requirements of these kinds that do not pass on the unmutated project, so could notice nothing."""
        return [x["id"] for x in self.not_passing if x.get("kind", "").startswith(prefixes)]


def _coverage_obs(rep: dict, it: Intent) -> list:
    cx = _Cov(rep, it)
    muts = {m["id"]: m for m in rep.get("mutants") or []}
    out = []
    for r in (rep.get("analysis") or {}).get("residual") or []:
        m = muts.get(r["id"])
        if m is None or r.get("kind") == "error":       # an execution failure is no finding about the requirements
            continue
        out += _explain(m, r, cx)
    for x in [] if targeted(rep) else (rep.get("analysis") or {}).get("requirements") or []:     # targeted: no word on the rest
        if x.get("baseline") == "pass" and not x.get("failed_on") and x.get("in_scope_mutants_of_its_check"):
            col = x.get("check", "")
            out.append(_obs("never_failed", "coverage", {"requirement": x["id"], "outcome": "never failed", "checks": [col],
                                                           "in_scope_mutants": x["in_scope_mutants_of_its_check"]},
                            requirements=[x["id"]], available=cx.available(_COLUMN_ENGINE.get(col)), kind=it.kind_of(x["id"]),
                            title=cx.titles.get(col, col), engine=_COLUMN_ENGINE.get(col), project_file=it.file))
    for x in cx.not_passing:
        if x.get("kind", "").startswith("rating.") and _RATING_DATA.search(x.get("reason", "")):
            out.append(_rating_data_obs("coverage", x["id"], x["kind"], x.get("verdict", ""), x.get("reason", ""), it, cx.available("ngspice")))
    return out


def _explain(m: dict, r: dict, cx: _Cov) -> list:
    """Why nothing noticed one defect, from what the project states; the most specific explanation that holds."""
    it, stated = cx.it, cx.stated
    where, op = m.get("where", "design"), m.get("operator", "")
    aspects = [a for a in m.get("aspects") or [] if a != "freshness"] or list(m.get("aspects") or [])
    aspect = "layout" if where == "design" and "layout" in aspects else aspects[0] if aspects else ""
    subj = m.get("subjects") or {}
    parts = [str(p) for p in subj.get("parts") or m.get("parts") or []]
    cells = m.get("cells") or {}
    missed = sorted(c for c, x in cells.items() if x.get("outcome") in ("missed", "withheld", "noted"))
    reqs = sorted({q for c in missed for q in cells[c].get("requirements") or []})
    ev = {"mutant": m["id"], "operator": op, "outcome": r.get("kind", "missed"), "checks": missed, "requirements": reqs}
    kw = {"evidence": ev, "uncovered": True, "nets": [str(n) for n in subj.get("nets") or []], "project_file": it.file}

    def unexplained(why: str, subject=None, pins=()) -> list:
        subject = parts if subject is None else subject
        col = missed[0] if missed else ""
        kinds = sorted({it.kind_of(q) for q in reqs if it.kind_of(q)})
        return [_obs("unexplained", "coverage", requirements=reqs, parts=subject, pins=pins, select=_mutant_select(m, subject, pins),
                     available=cx.available(_COLUMN_ENGINE.get(col)), titles=[cx.titles.get(c, c) for c in missed], kinds=kinds,
                     category=m.get("category"), where=where, reason=why, **kw)]

    if where == "design" and aspect in ("value", "footprint"):
        out = []
        for p in parts:
            state, glob = it.part(p, aspect)
            if state == "ignored":
                out.append(_obs("excluded", "coverage", parts=[p], select={"part": [p], "operator": [op]}, rule="ignore_parts", glob=glob,
                                available=cx.available("structural"), **kw))
            elif state == "stated" and "structural_netlist" in missed:
                out += unexplained(f"the specification states the {aspect} of {p} (as it is now: if that was added after this campaign, run the "
                                   "targeted test)", [p])
            elif state == "stated" and "structure.netlist" in stated:
                out.append(_obs("requirement", "coverage", parts=[p], requirements=reqs, select={"part": [p], "operator": [op]},
                                available=cx.available("structural"), kind="structure.netlist", category="requirement_scope",
                                states="what the specification states", defect_class=m.get("defect_class", ""), silent=cx.silent("structure.netlist"), **kw))
            else:
                out.append(_obs("statement", "coverage", parts=[p], requirements=reqs, select={"part": [p], "operator": [op]},
                                available=cx.available("structural"), what=aspect, spec=state, no_requirement="structure.netlist" not in stated, **kw))
        return out
    if where == "design" and aspect == "connectivity":
        pins = _pins_of(m)
        states = {p: it.pin(*p.split(".", 1)) for p in pins}
        if pins and all(s == "stated" for s, _ in states.values()) and "structure.netlist" in stated:
            return unexplained("the specification states the net of every pin this change moved", parts, pins)
        ignored = {p: g for p, (s, g) in states.items() if s in ("ignored", "ignored_pin")}
        if ignored and len(ignored) == len(states):
            rule = "ignore_pins" if any(s == "ignored_pin" for s, _ in states.values()) else "ignore_parts"
            return [_obs("excluded", "coverage", parts=parts, pins=pins, select=_mutant_select(m, parts, pins), rule=rule,
                         glob=sorted(g for g in ignored.values() if g)[0] if any(ignored.values()) else None, available=cx.available("structural"), **kw)]
        open_pins = [p for p, (s, _) in states.items() if s != "stated"] or pins
        return [_obs("connection", "coverage", parts=parts, pins=open_pins, requirements=reqs, select=_mutant_select(m, parts, pins),
                     available=cx.available("structural"), supply=op == "power_symbol_deleted",
                     unnamed=sorted({p.split(".")[0] for p, (s, _) in states.items() if s == "unnamed"}),
                     spec="unknown" if it.spec is None else "partly", no_requirement="structure.netlist" not in stated, **kw)]
    if where == "design" and aspect == "population":
        covered = [p for p in parts if it.manufacturing_states(p, "populated")]
        if covered and "mfg.bom_intent" in stated and "bom_intent" in missed:
            return unexplained("the intent states whether these parts are fitted, and mfg.bom_intent compares it", covered)
        return [_obs("population", "coverage", parts=parts, requirements=reqs, select={"part": parts, "operator": [op]},
                     available=cx.available("manufacturing"), has_bom=("bom" in it.arts) if it.known() else None,
                     no_requirement="mfg.bom_intent" not in stated, **kw)]
    if where == "design" and aspect == "rating":
        out = []
        for p in parts:
            own = [q.id for q in it.of_kind("rating.*") if q.params.get("part") == p]
            if own and "ratings" in missed:
                out.append(_obs("rating_scenario", "coverage", parts=[p], requirements=own, select={"part": [p], "operator": [op]},
                                available=cx.available("ngspice"), quantity="voltage", **kw))
            else:
                out.append(_obs("rating_requirement", "coverage", parts=[p], requirements=own, select={"part": [p], "operator": [op]},
                                available=cx.available("ngspice"), quantity="voltage", known=it.known(), silent=[q for q in own if q in cx.silent("rating.")],
                                **kw))
        return out
    if where == "bom":
        return _bom_obs(m, op, parts, missed, reqs, cx, unexplained, kw)
    if where == "placement":
        return _placement_obs(op, parts, missed, reqs, cx, kw)
    options = _OPTIONS.get((where, aspect)) or _OPTIONS.get((where, "")) or []
    usable = [o for o in options if not it.known() or all(any(x in it.arts for x in role.split("|")) for role in o[1])]
    new = [o for o in usable if o[0] not in stated]
    sel = _mutant_select(m, parts, _pins_of(m))
    arts = [where] if where != "design" else []
    if new:
        kind, _roles, states = new[0]
        cat = "artifact_currency" if kind.startswith("artifact.") else "missing_requirement"
        return [_obs("requirement", "coverage", parts=parts, requirements=reqs, select=sel, available=cx.available(engine_of(kind)), kind=kind,
                     states=states, category=cat, artifacts=arts, defect_class=m.get("defect_class", ""), defect=m.get("category"), **kw)]
    if missed:
        return unexplained("the requirements in scope declare that they examine this and read the changed file")
    if options:
        kind = options[0][0]
        return [_obs("requirement", "coverage", parts=parts, requirements=reqs, select=sel, available=cx.available(engine_of(kind)), kind=kind,
                     states=options[0][2], category="requirement_scope", artifacts=arts, defect_class=m.get("defect_class", ""),
                     silent=[q.id for q in it.reqs.values() if q.kind == kind and q.id in {x["id"] for x in cx.not_passing}], **kw)]
    return [_obs("unsupported", "coverage", parts=parts, requirements=reqs, defect_class=m.get("defect_class", ""), where=where, artifacts=arts, **kw)]


def _mutant_select(m: dict, parts, pins) -> dict:
    """The selectors that pick this mutant again: its subjects as the operator states them (a label's net, not the pins it moved)."""
    op, subj = m.get("operator", ""), m.get("subjects") or {}
    sel = {"operator": [op]}
    if m.get("where") not in (None, "design"):
        sel["artifact"] = [m["where"]]
    if subj:
        key = next((k for k in ("pins", "nets", "parts") if subj.get(k)), None)
        if key and len(subj[key]) <= 8:
            sel[key[:-1]] = [str(x) for x in subj[key]]
        return sel
    if op in _NO_SUBJECT:
        return sel
    if op in _NET_OPERATORS:
        nets = sorted({x.group("old") for line in m.get("observed") or () for x in [_PIN_LINE.match(str(line))] if x})
        if nets and len(nets) <= 8:
            sel["net"] = nets
        return sel
    if pins and len(pins) <= 8:
        sel["pin"] = list(pins)
    elif parts and len(parts) <= 8:
        sel["part"] = list(parts)
    return sel


def _expand_list(v) -> list:
    return [str(x) for x in (v if isinstance(v, list) else [v])]


def _bom_obs(m, op, parts, missed, reqs, cx: _Cov, unexplained, kw) -> list:
    it, column = cx.it, _BOM_COLUMN.get(op)      # no column: a row or the fitted mark, which every BOM consistency requirement compares
    sel = {"artifact": ["bom"], "operator": [op], "part": parts if len(parts) <= 8 else []}
    if "bom" in missed:
        cons = [q for q in it.of_kind("mfg.bom_consistency") if q.id in reqs]
        leaving = [q for q in cons if column and q.params.get("compare") is not None and column not in _expand_list(q.params["compare"])]
        if leaving:
            return [_obs("bom_compare", "coverage", parts=parts, requirements=[q.id for q in leaving], artifacts=["bom"], select=sel,
                         available=cx.available("manufacturing"), column=column, compare={q.id: _expand_list(q.params["compare"]) for q in leaving}, **kw)]
        if column and not it.known():
            return [_obs("bom_compare", "coverage", parts=parts, requirements=reqs, artifacts=["bom"], select=sel,
                         available=cx.available("manufacturing"), column=column, compare=None, **kw)]
        return unexplained(f"the BOM consistency requirement in scope compares {'the ' + column + ' column' if column else 'rows and the fitted mark'}")
    if "bom_intent" in missed and column in ("value", "footprint", "mpn") and any(it.manufacturing_states(p, column) for p in parts):
        return unexplained(f"the intent states the {column} of these parts for the BOM")
    kind = next((k for k in ("mfg.bom_consistency", "artifact.bom_current") if k not in cx.stated and (
        not it.known() or ("schematic" if k == "artifact.bom_current" else "netlist") in it.arts)), None)
    if kind is None:
        return unexplained("BOM consistency and currency requirements are stated", parts)
    return [_obs("currency", "coverage", parts=parts, requirements=reqs, artifacts=["bom"], select=sel, available=cx.available(engine_of(kind)),
                 role="bom", source="schematic", kind=kind, **kw)]


def _placement_obs(op, parts, missed, reqs, cx: _Cov, kw) -> list:
    it = cx.it
    sel = {"artifact": ["placement"], "operator": [op], "part": parts if len(parts) <= 8 else []}
    pos = it.of_kind("mfg.placement_position")
    if "placement" in missed:
        why = {}
        for p in parts[:8]:
            excluding = [q.id for q in pos if not _covers(q.params.get("parts"), p)]
            why[p] = (f"{', '.join(excluding)} compares only the parts it names" if pos and len(excluding) == len(pos) else
                      "the convention stated for it makes this row agree, or the requirement leaves it out" if pos else
                      "the placement requirement in scope passed (the project was not given, so why was not checked)")
        return [_obs("placement", "coverage", parts=parts, requirements=reqs, artifacts=["placement"], select=sel,
                     available=cx.available("manufacturing"), unchecked=False, reasons=why, operator=op, **kw)]
    return [_obs("placement", "coverage", parts=parts, requirements=reqs, artifacts=["placement"], select=sel,
                 available=cx.available("manufacturing"), unchecked=True, not_passing=cx.silent("mfg.placement"), operator=op, **kw)]


def _rating_data_obs(origin: str, rid: str, kind: str, verdict: str, reason: str, it: Intent, available) -> dict:
    q = it.reqs.get(rid)
    part = q.params.get("part") if q is not None else None
    if part is None:
        hit = re.match(r"(?:component )?(?P<ref>[^\s:]+)(?::| has| names)", reason) or re.search(r"component data for (?P<ref>\S+)", reason)
        part = hit.group("ref") if hit else None
    field = "field" in reason
    return _obs("rating_data", origin, {"requirement": rid, "verdict": verdict, "reason": reason[:200]}, parts=[part] if part else [],
                requirements=[rid], available=available, quantity=kind.split(".", 1)[1], kind=kind, field=field, project_file=it.file)


# ---- structural mutation reports

_EXCLUSIONS = (
    ("statement", re.compile(r"\b(?P<what>value|footprint) of (?P<ref>[^\s:]+): the specification does not state a (?P=what) for (?P=ref)\b")),
    ("ignore_parts", re.compile(r"\b(?:value|footprint) of (?P<ref>[^\s:]+): (?P=ref) is not named by the specification(?: and matches ignore_parts "
                                r"(?P<glob>'[^']*'|\"[^\"]*\"))?")),
    ("ignore_parts", re.compile(r"\b(?:removed|added) part (?P<ref>[^\s:]+): (?P=ref) is not named by the specification(?: and matches ignore_parts "
                                r"(?P<glob>'[^']*'|\"[^\"]*\"))?")),
    ("ignore_parts", re.compile(r"\bremoved footprint (?P<ref>[^\s:]+): (?P=ref) is not named by the specification(?: and matches ignore_parts "
                                r"(?P<glob>'[^']*'|\"[^\"]*\"))?")),
    ("ignore_pins", re.compile(r"\bnet of (?P<ref>[^\s.:]+)\.(?P<pin>[^\s:]+) changed: (?:(?P=ref) is not named by the specification(?: and matches "
                               r"ignore_parts (?P<glob>'[^']*'|\"[^\"]*\"))?|(?P=ref)\.(?P=pin) matches ignore_pins (?P<pglob>'[^']*'|\"[^\"]*\"))")),
    ("ignore_pins", re.compile(r"\b(?P<ref>[^\s.:;]+)\.(?P<pin>[^\s:;]+) is (?:newly connected to|disconnected from) ")),
    ("net_names", re.compile(r"\bnet of (?P<ref>[^\s.:]+)\.(?P<pin>[^\s:]+) renamed \(")),
    ("board_only", re.compile(r"\bremoved footprint (?P<ref>[^\s:]+): a board-only footprint")),
    ("board_pad", re.compile(r"\bboard pad (?P<ref>[^\s.:]+)\.(?P<pin>[^\s:]+) changed: ")),
)


def from_mutation(rep: dict, project=None) -> list:
    """Recommendations from a structural ``mutate --json`` report: mutants classified ignored because the specification does not
    state what they change (a value, a footprint), or because ignore_parts / ignore_pins / net names leave it out of the
    comparison, and genuine mutants the checks did not detect. Equivalent and invalid mutants say nothing about the
    specification and give none. The targeted test is the same mutate command again."""
    _need(rep, "mutation")
    return _finish(_mutation_obs(rep), critical_parts(project))


def mutate_command(rep: dict) -> str | None:
    """The command that made a structural mutation report, from its identity: run again, it gives the same mutants."""
    files = {f.get("role"): f.get("path") for f in (rep.get("identity") or {}).get("files") or [] if isinstance(f, dict)}
    if not files.get("spec") or not files.get("netlist"):
        return None
    args = ["circuitique", "mutate", files["spec"], files["netlist"], *(["--pcb", files["board"]] if files.get("board") else [])]
    if (rep.get("options") or {}).get("compare_net_names"):
        args.append("--compare-net-names")
    return _cmd([*args, "--seed", rep.get("seed", 0), "--max-per-operator", rep.get("cap_per_operator", 60)])


def _mutation_obs(rep: dict) -> list:
    if rep.get("baseline") != "PASS":
        return []
    cmd = mutate_command(rep)
    out = []
    for m in rep.get("mutants") or []:
        cls, reason = m.get("classification"), m.get("reason") or ""
        ev = {"mutant": m.get("id"), "operator": m.get("operator"), "outcome": "ignored" if cls == "ignored" else "undetected", "checks": ["structural"]}
        if cls == "ignored":
            found = []
            for rule, rx in _EXCLUSIONS:
                for x in rx.finditer(reason):
                    d = x.groupdict()
                    ref, pin = d.get("ref"), d.get("pin")
                    if any(f[2] == ref and f[3] == pin for f in found):
                        continue
                    glob = (d.get("glob") or d.get("pglob") or "").strip("'\"") or None
                    found.append((rule, d.get("what"), ref, pin, glob))
            for rule, what, ref, pin, glob in found:
                e = {**ev, "reason": _exclusion_text(rule, what, ref, pin, glob)}
                pins = [f"{ref}.{pin}"] if pin else []
                if rule == "statement":
                    out.append(_obs("statement", "mutation", e, uncovered=True, parts=[ref], available=True, what=what, spec="unstated", mutate_cmd=cmd))
                else:
                    out.append(_obs("excluded", "mutation", e, uncovered=True, parts=[ref], pins=pins, available=True, rule=rule, glob=glob, mutate_cmd=cmd))
            if not found:
                out.append(_obs("excluded", "mutation", {**ev, "reason": "it changes nothing that an enabled check reads"}, uncovered=True,
                                available=True, rule="other", glob=None, mutate_cmd=cmd))
        elif cls == "genuine" and not m.get("detected"):
            parts, pins = _mutate_subjects(m.get("description") or "")
            out.append(_obs("undetected", "mutation", ev, uncovered=True, parts=parts, pins=pins, available=True, mutate_cmd=cmd))
    return out


_MUTATE_SUBJECT = re.compile(r"^(?:change (?:value|footprint) of (?P<part>[^\s:]+):|remove part (?P<part2>\S+)$|add extra part (?P<part3>\S+) between|"
                             r"remove footprint (?P<part4>\S+) from the board|(?:swap pins|move pin|open pin|board pads?|remove board pad) "
                             r"(?P<pin>[^\s.:]+\.[^\s:]+)(?:.*? and (?P<pin2>[^\s.:]+\.[^\s:]+))?)")


def _mutate_subjects(description: str) -> tuple:
    """(parts, pins) a structural mutant names in its description; its values are never taken."""
    m = _MUTATE_SUBJECT.match(description)
    if m is None:
        return [], []
    d = m.groupdict()
    pins = [x for x in (d["pin"], d["pin2"]) if x]
    parts = [x for x in (d["part"], d["part2"], d["part3"], d["part4"]) if x] or sorted({p.split(".")[0] for p in pins})
    return parts, pins


def _exclusion_text(rule, what, ref, pin, glob) -> str:
    g = f" (matches {glob})" if glob else ""
    return {"statement": f"the specification states no {what} for {ref}", "ignore_parts": f"{ref} is not named by the specification{g}",
            "ignore_pins": f"{ref}.{pin} is not compared{g}", "net_names": f"only the name of the net of {ref}.{pin} changed; names are not compared",
            "board_only": f"{ref} is a board-only footprint", "board_pad": f"board pad {ref}.{pin} is not compared"}[rule]


# ---- verification reports

def from_verification(rep: dict, project=None) -> list:
    """Recommendations from a verify report: each model or scenario fact a simulated result is withheld on (the result's
    ``evaluation``), rating data a rating requirement could not be evaluated without, information a manufacturing check said it
    needs, exported files nothing showed to be current, a board nothing showed to implement the simulated netlist, and
    structural findings no requirement asks about. Passes and failures give none: a failure is a finding about the design."""
    _need(rep, "verification")
    return _finish(_verification_obs(rep, Intent(project)), critical_parts(project))


def _pin_parts(params: dict) -> list:
    """The parts a requirement names: ``part``, and the parts of the pins it probes (``through`` may name a source instead)."""
    out = [params["part"]] if isinstance(params.get("part"), str) else []
    for k in ("at", "ref", "through"):
        v = params.get(k)
        if isinstance(v, str) and "." in v:
            out.append(v.split(".", 1)[0])
    return out


def _verification_obs(rep: dict, it: Intent) -> list:
    statuses = {e.get("engine"): e.get("status") for e in rep.get("engines") or []}
    out = []
    reqs = rep.get("requirements") or []
    for r in reqs:
        if r.get("verdict") not in ("not_verified", "indeterminate") or r.get("status") in ("unavailable", "not_run", "cancelled", "timeout"):
            continue
        ev = r.get("evaluation") or {}
        gaps = [(layer, g) for layer in ("model", "scenario") for g in (ev.get(layer) or {}).get("missing") or []]
        parts = _pin_parts(r.get("params") or {})
        for layer, g in gaps:
            out.append(_obs("model_gap" if layer == "model" else "scenario_gap", "verification",
                            {"requirement": r["id"], "verdict": r["verdict"], "layer": layer, "fact": g.get("fact", "")},
                            parts=parts, requirements=[r["id"]], available=_available(statuses, r.get("engine")), kind=r.get("kind"),
                            fact=g.get("fact", ""), how=g.get("how", ""), withholds=g.get("withholds", ""), project_file=it.file,
                            scenario=r.get("scenario")))
        if not gaps and r.get("kind", "").startswith("rating.") and _RATING_DATA.search(r.get("reason") or ""):
            out.append(_rating_data_obs("verification", r["id"], r["kind"], r["verdict"], r.get("reason") or "", it, _available(statuses, "ngspice")))
    open_kinds = {r["kind"] for r in reqs if r.get("verdict") in ("not_verified", "indeterminate")}
    for f in rep.get("findings") or []:
        kind = f.get("kind", "")
        if kind.endswith(".information_missing") and kind[:-len(".information_missing")] in open_kinds:
            req_kind = kind[:-len(".information_missing")]
            items = [str(i) for i in f.get("items") or []]
            text = f.get("message", "")
            for i in items:
                text = re.sub(rf"^{re.escape(i)}(?: \([^)]*\))?:?\s*", "", text)
            out.append(_obs("information_missing", "verification", {"finding": kind, "items": items},
                            parts=items, requirements=[r["id"] for r in reqs if r["kind"] == req_kind and r.get("verdict") != "pass"],
                            available=_available(statuses, engine_of(req_kind)), kind=req_kind, hint=_plain(text), project_file=it.file))
    stated_kinds = {r["kind"] for r in reqs}
    for f in rep.get("findings") or []:
        if f.get("engine") == "structural" and f.get("severity") == "error":
            need = "structure.board" if f.get("kind", "").startswith(("pad_", "board_")) else "structure.netlist"
            if need not in stated_kinds:
                out.append(_obs("requirement", "verification", {"finding": f.get("kind"), "items": [str(i) for i in f.get("items") or []]},
                                available=_available(statuses, "structural"), kind=need, category="missing_requirement",
                                states="the comparison the structural engine makes anyway, which found differences no requirement asks about",
                                project_file=it.file, defect_class="structural finding without a requirement"))
    for w in rep.get("lineage_warnings") or []:
        out += _lineage_obs(w, "verification", it, reqs, statuses)
    return out


# the requirement kinds the runner accepts as showing that a derived file is current (runner.CURRENCY and runner.SETTLES)
_ESTABLISHES = {"netlist": ("artifact.netlist_current",), "bom": ("artifact.bom_current", "mfg.bom_consistency"),
                "placement": ("artifact.placement_current", "mfg.placement_position"), "kicad_pos": ("artifact.placement_current",),
                "gerbers": ("artifact.fabrication_current",), "drill": ("artifact.fabrication_current",), "ipc356": ("artifact.fabrication_current",)}
_IDLE = ("unavailable", "not_run", "cancelled", "timeout")


def _establishing(results: list, role: str) -> list:
    """The requirement results of a verify report whose kind would show that the ``role`` file is current."""
    return [r for r in results if r.get("kind") in _ESTABLISHES.get(role, ()) and not (
        r.get("kind") == "artifact.placement_current" and (r.get("params") or {}).get("role", "placement") != role)]


def _stated_obs(w: str, origin: str, it: Intent, statuses: dict, found: list, what: str, artifacts: list) -> list:
    """Requirements that would establish ``what`` exist, so none is to be added. One that did not run says nothing here (the notes
    give the execution status), one that failed is a finding about the design; one that ran and did not pass, or passed while
    comparing only part of the file, is named with its reason."""
    out = []
    for r in found:
        verdict, params = r.get("verdict"), r.get("params") or {}
        if r.get("status") in _IDLE or verdict in ("fail", "not_applicable"):
            continue
        if verdict == "pass":
            limited = sorted({"parts", "compare"} & set(params))
            if not limited:
                continue
            reason = f"it passes, but compares only what its {' and '.join(limited)} name, so it does not show the whole file is current"
        else:
            reason = _plain(r.get("reason") or "")
        out.append(_obs("stated", origin, {"requirement": r["id"], "verdict": verdict, "warning": w[:200]}, requirements=[r["id"]],
                        artifacts=artifacts, available=_available(statuses, engine_of(r.get("kind"))), kind=r.get("kind"), rid=r["id"],
                        verdict=verdict, reason=reason, establishes=what, project_file=it.file))
    return out


def _lineage_obs(w: str, origin: str, it: Intent, results: list, statuses: dict) -> list:
    stated_kinds = {r.get("kind") for r in results}
    m = re.match(r"nothing established that the (\w+) file was exported from the current (\w+)", w)
    if m:
        role, source = m.groups()
        found = _establishing(results, role)
        if found:
            return _stated_obs(w, origin, it, statuses, found, f"the {role} file is made from the current {source}", [role])
        options = [k for k in _CURRENCY.get(role, (source, []))[1] if not it.known() or all(x in it.arts for x in _KIND_NEEDS.get(k, ()))]
        kind = next((k for k in options if k not in stated_kinds), None)
        if kind is None:
            return []
        return [_obs("currency", origin, {"warning": w}, artifacts=[role], available=_available(statuses, engine_of(kind)), role=role,
                     source=source, kind=kind, project_file=it.file)]
    m = re.match(r"the project names no (\w+), so the (\w+) file was taken as it is", w)
    if m:
        source, role = m.groups()
        return [_obs("source_missing", origin, {"warning": w}, artifacts=[role, source], role=role, source=source)]
    if w.startswith("nothing established that the board's copper implements the simulated netlist"):
        found = [r for r in results if r.get("kind") in ("drc.connected", "drc.parity", "structure.board")]
        out = _stated_obs(w, origin, it, statuses, found, "the board's copper implements the simulated netlist", ["board"])
        missing = _board_kinds_missing(stated_kinds)
        if missing:
            out.append(_obs("board_unestablished", origin, {"warning": w[:200]}, artifacts=["board"], available=_available(statuses, "kicad"),
                            missing=missing, project_file=it.file))
        return out
    return []


def _board_kinds_missing(kinds: set) -> list:
    out = [k for k in ("drc.connected", "drc.clean") if k not in kinds]
    if not {"drc.parity", "structure.board"} & kinds:
        out.append("drc.parity")
    return out


# ---- the project file alone

def from_configuration(project) -> list:
    """General recommendations from the project file, not observed on any mutant: derived files nothing would show to be
    current, a board nothing would show to implement the simulated netlist, a specification without a structure.netlist
    requirement, parts the specification names without a value or a footprint, critical parts it does not name."""
    if project is None:
        return []
    return _finish(_configuration_obs(Intent(project)), critical_parts(project))


def _configuration_obs(it: Intent, noticed=frozenset()) -> list:
    """``noticed``: (part, aspect) whose change a check of a campaign detected; no statement is asked for those."""
    out = []
    kinds = it.kinds
    for role, (source, options) in _CURRENCY.items():
        if role not in it.arts or _established(it, role):
            continue
        usable = [k for k in options if all(r in it.arts for r in _KIND_NEEDS.get(k, ()))]
        if not usable:
            out.append(_obs("source_missing", "configuration", {"artifact": role}, artifacts=[role, source], role=role, source=source))
            continue
        kind = next((k for k in usable if k not in kinds), usable[0])
        out.append(_obs("currency", "configuration", {"artifact": role}, artifacts=[role], role=role, source=source, kind=kind, project_file=it.file))
    if "board" in it.arts and it.of_kind("sim.*", "rating.*", "stat.*", "fault.*"):
        missing = _board_kinds_missing(kinds)
        if missing:
            out.append(_obs("board_unestablished", "configuration", {"artifact": "board"}, artifacts=["board"], missing=missing, project_file=it.file))
    if "spec" in it.arts and "structure.netlist" not in kinds:
        out.append(_obs("requirement", "configuration", {"artifact": "spec"}, artifacts=["spec"], kind="structure.netlist", category="missing_requirement",
                        states="that the netlist has the parts, values, footprints and connections the specification states", project_file=it.file,
                        defect_class="specification without a requirement"))
    if it.spec is not None:
        cmd = _project_mutate(it)
        for what in ("value", "footprint"):
            for ref in sorted(it.spec.parts):
                if it.spec.parts[ref].get(what) in (None, "") and (ref, what) not in noticed:
                    out.append(_obs("statement", "configuration", {"statement": f"the specification states no {what} for {ref}"}, parts=[ref],
                                    what=what, spec="unstated", mutate_cmd=cmd, no_requirement="structure.netlist" not in kinds,
                                    project_file=it.file, rlc=what == "value" and it.passive(ref)))
        for ref in sorted(it.critical):
            if not any(ch in ref for ch in "*?[,") and ref not in it.spec.parts:
                out.append(_obs("part_unstated", "configuration", {"statement": f"the specification does not name {ref}"}, parts=[ref]))
    return out


def _established(it: Intent, role: str) -> bool:
    for q in it.reqs.values():
        p = q.params
        if role == "netlist" and q.kind == "artifact.netlist_current":
            return True
        if role == "bom" and (q.kind == "artifact.bom_current" or q.kind == "mfg.bom_consistency" and not {"parts", "compare"} & set(p)):
            return True
        if role in ("placement", "kicad_pos") and q.kind == "artifact.placement_current" and p.get("role", "placement") == role:
            return True
        if role == "placement" and q.kind == "mfg.placement_position" and "parts" not in p:
            return True
        if role in ("gerbers", "drill") and q.kind in ("artifact.fabrication_current", "mfg.fab_files"):
            return True
        if role == "ipc356" and q.kind == "mfg.fab_files" and "ipc356" in _expand_list(p.get("checks") or []):
            return True
    return False


def _project_mutate(it: Intent) -> str | None:
    p = it.project
    if p is None or "spec" not in p.artifacts or "netlist" not in p.artifacts:
        return None
    rel = lambda role: os.path.relpath(p.artifacts[role], p.root)  # noqa: E731
    return _cmd(["circuitique", "mutate", rel("spec"), rel("netlist"), *(["--pcb", rel("board")] if "board" in p.artifacts else [])])


# ---- building, grouping and ordering

def _b_statement(g: list) -> dict:
    what = _info(g, "what", "value")
    parts = _union(g, "parts")
    lines = ["# spec.yaml: add to the entry of each part; the specification is written from the design intent, not from the design", "parts:"]
    for p in parts:
        lib = " (library:name)" if what == "footprint" else ""
        lines += [f"  {_key(p)}:", f"    {what}: " + _ph(f"intended {what} of {p}{lib}, from the design intent")]
    if any(o["info"].get("no_requirement") for o in g):
        lines += ["# requirements file", "requirements:", f"  - id: {_ph('id')}", "    kind: structure.netlist",
                  "    text: " + _ph("what the specification states, and its source")]
    cov = [o for o in g if o["origin"] == "coverage"]
    mut = [o for o in g if o["origin"] == "mutation"]
    gap = []
    if cov:
        cp = _union(cov, "parts")
        gap.append(f"{_plural(len(cov), 'executed change')} of the {what} of {_names(cp)} {'was' if len(cov) == 1 else 'were'} noticed by no check")
    if mut:
        gap.append(f"{_plural(len(mut), 'mutant')} changing the {what} of {_names(_union(mut, 'parts'))} {'was' if len(mut) == 1 else 'were'} "
                   f"ignored: the specification states no {what} for {'it' if len(_union(mut, 'parts')) == 1 else 'them'}")
    rest = [p for p in parts if p not in _union(cov + mut, "parts")]
    if rest:
        gap.append(f"the specification {'also ' if gap else ''}states no {what} for {_names(rest)}, so a change of it is not compared")
    unknown = any(o["info"].get("spec") == "unknown" for o in g)
    why = (f"structure.netlist compares the {what} of a part only where the specification states one"
           + (" (the project was not given, so whether it states one here was not checked)" if unknown else "")
           + f". Write the {what} from the design intent (notes, calculations, the reference design), not from the schematic: "
           f"a {what} copied from the design agrees with it by construction.")
    if what == "value":
        why += " A value that is not a plain quantity (one with a tolerance written into it, for example) is compared as exact text."
    return {"category": "missing_requirement", "kind": "structure.netlist", "verification": "structure", "concern": "independent intent",
            "missing": f"the intended {what} of each listed part, from the design intent", "gap": "; ".join(gap), "template": "\n".join(lines),
            "test": _test(g, {"part": parts, "operator": list(VALUE_OPERATORS) if what == "value" else ["footprint_changed"]}), "why": why}


def _test(g: list, fallback: dict | None = None, engine: str | None = None) -> str | None:
    """Coverage with the selectors of the observed mutants; the mutate command for a structural mutation report; for a general
    recommendation the coverage selection only where an operator can make such a mutant, else the structural mutate command."""
    if any(o["origin"] == "coverage" for o in g):
        return _coverage_cmd(_info(g, "project_file", "project.yaml"), _selection([o for o in g if o["origin"] == "coverage"]), engine)
    cmd = _info(g, "mutate_cmd")
    if any(o["origin"] == "mutation" for o in g) and cmd:
        return f"{cmd} --json after.json"
    if fallback and fallback.get("operator") == list(VALUE_OPERATORS) and g and all(o["info"].get("rlc") for o in g):
        return _coverage_cmd(_info(g, "project_file", "project.yaml"), fallback, engine)
    return f"{cmd} --json after.json" if cmd else None


def _b_connection(g: list) -> dict:
    pins, parts = _union(g, "pins"), _union(g, "parts")
    unnamed = sorted({p for o in g for p in o["info"].get("unnamed") or []})
    lines = ["# spec.yaml: put each pin on the net the design intent gives it (the other pins of that net too)"]
    if unnamed:
        lines += ["parts:"] + [f"  {_key(p)}: {{}}" for p in unnamed]
    lines.append("nets:")
    for p in pins or parts:
        item = _key(p) if p in pins else _ph(f"the pins of {p}")
        lines.append(f"  {_ph(f'net of {p}, from the design intent')}: [{item}, {_ph('the other pins of that net')}]")
    if any(o["info"].get("no_requirement") for o in g):
        lines += ["# requirements file", "requirements:", f"  - id: {_ph('id')}", "    kind: structure.netlist"]
    supply = any(o["info"].get("supply") for o in g)
    n = len(g)
    return {"category": "missing_requirement", "kind": "structure.netlist", "verification": "structure", "concern": "independent intent",
            "missing": "the net each listed pin belongs to, from the design intent",
            "gap": f"{_plural(n, 'executed change')} of {'a supply connection' if supply else 'connections'} of {_names(pins or parts)} "
                   f"{'was' if n == 1 else 'were'} noticed by no check",
            "template": "\n".join(lines), "test": _test(g),
            "why": "structure.netlist compares the connections of the pins the specification covers; these are not covered"
                   + (" (supply pins are part of the circuit and are stated like any other)" if supply else "")
                   + ". State them from the design intent; connections copied from the netlist agree with it by construction."}


def _b_population(g: list) -> dict:
    parts = _union(g, "parts")
    lines = ["# requirements file", "manufacturing:", "  parts:"]
    for p in parts:
        lines += [f"    {_key(p)}:", f"      populated: {_ph(f'true or false for {p}, from the design intent')}",
                  f"      source: {_ph('where the design intent says so')}"]
    if any(o["info"].get("no_requirement") for o in g):
        lines += ["requirements:", f"  - id: {_ph('id')}", "    kind: mfg.bom_intent"]
    if any(o["info"].get("has_bom") is False for o in g):
        lines += ["# project file: mfg.bom_intent reads the BOM", "artifacts:", f"  bom: {_ph('the BOM file')}"]
    return {"category": "missing_requirement", "kind": "mfg.bom_intent", "verification": "manufacturing", "concern": "independent intent",
            "missing": "whether each listed part is fitted, from the design intent",
            "gap": f"{_plural(len(g), 'executed change')} of whether {_names(parts)} {'is' if len(parts) == 1 else 'are'} fitted "
                   f"{'was' if len(g) == 1 else 'were'} noticed by no check",
            "template": "\n".join(lines), "test": _test(g),
            "why": "No requirement states whether these parts are fitted, and no stated requirement failed when they were marked not fitted."}


def _rating_template(parts: list, quantity: str, with_requirement: bool) -> str:
    lines = ["# requirements file: the rating comes from the data sheet of the part that will be fitted", "components:"]
    for p in parts:
        lines += [f"  {_key(p)}:", f"    expect_value: {_ph(f'the part the data applies to, as the design intent names {p}')}",
                  f"    source: {_ph('data sheet, edition and table')}", f"    {quantity}:",
                  f"      absolute_maximum: {_ph(f'rated {quantity} from the data sheet')}", f"      derating: {_ph('the derating rule of the design intent')}"]
    if with_requirement:
        lines.append("requirements:")
        for p in parts:
            lines += [f"  - id: {_ph('id')}", f"    kind: rating.{quantity}", f"    part: {_key(p)}",
                      f"    scenario: {_ph(f'the scenario of the worst-case {quantity} of {p}')}", "    basis: derated"]
    return "\n".join(lines)


def _b_rating_requirement(g: list) -> dict:
    parts, q = _union(g, "parts"), _info(g, "quantity", "voltage")
    unknown = any(not o["info"].get("known") for o in g)
    silent = sorted({x for o in g for x in o["info"].get("silent") or []})
    if silent:
        return {"category": "requirement_scope", "kind": f"rating.{q}", "verification": "rating", "concern": "independent intent",
                "missing": "what the rating requirements of the listed parts need to pass on the unmutated project",
                "gap": f"{_plural(len(g), 'executed change')} lowering the {q} rating of {_names(parts)} met {_names(silent)}, which "
                       f"{'does' if len(silent) == 1 else 'do'} not pass on the unmutated project",
                "template": None, "test": _verify_test(g, "ngspice"),
                "why": "A requirement that does not pass before anything is changed can notice nothing; `circuitique recommend` on the verify report "
                       "names what it lacks."}
    return {"category": "missing_requirement", "kind": f"rating.{q}", "verification": "rating", "concern": "independent intent",
            "missing": f"a {q} rating requirement for each listed part: the rating from its data sheet, the worst-case operating condition from "
                       "the design intent",
            "gap": f"{_plural(len(g), 'executed change')} lowering the {q} rating of {_names(parts)} {'was' if len(g) == 1 else 'were'} noticed by no check",
            "template": _rating_template(parts, q, True), "test": _test(g),
            "why": "No requirement compares a stress with the rating of these parts" + (
                " (the project was not given; if one exists, its scenarios may not reach the stress at which the lowered rating matters)"
                if unknown else "") + ". Ratings are the data sheet's, never estimated."}


def _b_rating_data(g: list) -> dict:
    parts, q = _union(g, "parts"), _info(g, "quantity", "voltage")
    field = any(o["info"].get("field") for o in g)
    tmpl = _rating_template(parts, q, False)
    if field:
        tmpl = (f"# either: a {q.capitalize()} field on the part in the schematic, written from the data sheet of the part that will be fitted;\n"
                f"# or (then the requirement states basis: instead of rating_from: field):\n" + tmpl)
    return {"category": "missing_requirement", "kind": _info(g, "kind", f"rating.{q}"), "verification": "rating", "concern": "independent intent",
            "missing": f"the rated {q} of each listed part, from its data sheet",
            "gap": f"{_names(_union(g, 'requirements'))} could not be evaluated: there is no {q} rating to compare with for {_names(parts)}",
            "template": tmpl, "test": _verify_test(g, "ngspice"),
            "why": "A rating requirement compares the simulated stress with data the design or the intent supplies; without it the requirement "
                   "is not verified. Take the rating from the data sheet of the part that will be fitted; never estimate it."}


def _verify_test(g: list, engine: str | None) -> str:
    return _cmd(["circuitique", "verify", _info(g, "project_file", "project.yaml"), *(["--engine", engine] if engine else [])])


def _b_rating_scenario(g: list) -> dict:
    parts, q = _union(g, "parts"), _info(g, "quantity", "voltage")
    reqs = _union(g, "requirements")
    lines = ["# requirements file: a scenario at the operating condition of the worst-case stress, from the design intent", "scenarios:"]
    for p in parts:
        lines += [f"  {_key('worst_' + p) if re.fullmatch(r'[A-Za-z0-9_]+', p) else _ph('scenario name')}:",
                  f"    ground: {_ph('the ground pin, as in the other scenarios')}",
                  f"    sources: {_ph(f'the sources at the condition of the largest {q} on {p}, from the design intent')}",
                  f"    analysis: {_ph('op, or tran where the stress peaks in time')}"]
    lines.append("# then give the rating requirement that scenario (or add one that names it)")
    return {"category": "inadequate_scenario", "kind": f"rating.{q}", "verification": "rating", "concern": "scenario",
            "missing": "the operating condition of each listed part's worst-case stress, from the design intent",
            "gap": f"with the {q} rating of {_names(parts)} lowered, {_names(reqs)} still passed",
            "template": "\n".join(lines), "test": _test(g),
            "why": "Either the stated scenarios do not reach the stress at which the lowered rating matters, or the lowered rating is still "
                   "adequate there; which of the two holds is for the design intent to say, not for this tool."}


def _b_bom_compare(g: list) -> dict:
    column = _info(g, "column", "value")
    compare = {}
    for o in g:
        compare.update(o["info"].get("compare") or {})
    lines = ["# requirements file: compare the column as well, if the BOM must agree with the design in it", "requirements:"]
    for rid, cols in sorted(compare.items()):
        lines += [f"  - id: {_key(rid)}", "    kind: mfg.bom_consistency",
                  f"    compare: [{', '.join(dict.fromkeys([*cols, column]))}]"]
    if not compare:
        lines += [f"  - id: {_ph('the BOM consistency requirement')}", "    kind: mfg.bom_consistency",
                  f"    compare: [{', '.join(x for x in _BOM_COMPARE)}]   # or leave compare out: then every column is compared"]
    reqs = sorted(compare) or _union(g, "requirements")
    chosen = (f"The compare list of {_names(sorted(compare))} leaves the {column} column out on purpose; it is listed so that the choice can be "
              "confirmed. ") if compare else ""
    return {"category": "requirement_scope", "kind": "mfg.bom_consistency", "verification": "manufacturing", "concern": "artifact consistency",
            "deliberate": bool(compare),
            "missing": f"whether the BOM's {column} column must agree with the design",
            "gap": f"{_plural(len(g), 'change')} of the {column} column of the BOM ({_names(_union(g, 'parts'))}) passed "
                   f"{_names(reqs)}" + (", whose compare list leaves that column out" if compare else
                                        "; whether its compare list leaves the column out was not checked (the project was not given)"),
            "template": "\n".join(lines), "test": _test(g),
            "why": chosen + "A BOM column that is not compared can say anything; artifact.bom_current would also notice any hand edit of an "
                   "exported BOM."}


def _b_placement(g: list) -> dict:
    parts = _union(g, "parts")
    unchecked = all(o["info"].get("unchecked") for o in g)
    silent = sorted({x for o in g for x in o["info"].get("not_passing") or []})
    many = len(parts) > 8
    lines = ["# requirements file: the convention is the assembler's; state where it comes from", "manufacturing:", "  placement:"]
    if unchecked and not silent:
        lines += [f"    origin: {_ph('the origin of the file')}", f"    y_axis: {_ph('up or down')}", f"    units: {_ph('mm or inch')}",
                  f"    rotation: {_ph('ccw or cw')}", f"    point: {_ph('anchor, body_centre or pad_centre')}", f"    tolerance: {_ph('position tolerance')}"]
    lines.append("    parts:")
    for p in ([_ph("each part concerned")] if many else [_key(p) for p in parts]):
        lines += [f"      {p}:", f"        point: {_ph('anchor, body_centre or pad_centre, as the assembler requires')}",
                  f"        rotation_offset: {_ph('the assembler zero rotation for this footprint')}",
                  f"        status: {_ph('documented, derived or user')}", f"        source: {_ph('the assembler document, edition and date')}"]
    if not silent:
        lines += ["requirements:", f"  - id: {_ph('id') if unchecked else _ph('the placement requirement')}", "    kind: mfg.placement_position"]
        if not unchecked and not many:
            lines.append(f"    parts: [{', '.join(_key(p) for p in parts)}, {_ph('the other parts it compares')}]   # or no parts: every row")
    reasons = {}
    for o in g:
        reasons.update(o["info"].get("reasons") or {})
    ops = ", ".join(sorted({o["info"].get("operator") for o in g if o["info"].get("operator")}))
    n = len(g)
    if silent:
        cat, missing = "requirement_scope", ("what the stated placement requirement needs to pass on the unmutated project, and the assembler's "
                                             "convention for each listed part")
        gap = f"{_plural(n, 'placement file defect')} ({ops}) on {_names(parts)} met no placement requirement that passes"
    elif unchecked:
        cat, missing = "missing_requirement", "the assembler's convention for the placement file and a requirement that compares its rows with the board"
        gap = f"{_plural(n, 'placement file defect')} ({ops}) on {_names(parts)} met no placement requirement"
    else:
        cat, missing = "requirement_scope", ("the assembler's convention for each listed part (reference point, zero rotation) and a placement "
                                             "requirement that compares its row")
        gap = f"{_plural(n, 'placement file defect')} ({ops}) on {_names(parts)} passed the placement requirement in scope"
    why = ("; ".join(f"{p}: {reasons[p]}" for p in sorted(reasons)[:6]) + ". ") if reasons else ""
    if silent:
        why += f"{_names(silent)} {'does' if len(silent) == 1 else 'do'} not pass on the unmutated project, so could notice nothing; resolve that first. "
    why += "Rows of a placement file are right or wrong only under a convention (reference point, zero rotation); it is the assembler's, never guessed."
    return {"category": cat, "kind": "mfg.placement_position", "verification": "manufacturing", "concern": "artifact consistency",
            "missing": missing, "gap": gap, "template": "\n".join(lines), "test": _test(g), "why": why}


def _requirement_template(kind: str, parts: list) -> str:
    lines = ["# requirements file", "requirements:", f"  - id: {_ph('id')}", f"    kind: {kind}"]
    if kind in ("mfg.edge", "mfg.orientation") and parts:
        lines.append(f"    parts: [{', '.join(_key(p) for p in parts)}]")
    lines += [f"    text: {_ph('what the design intent requires')}", f"    source: {_ph('where the design intent says so')}"]
    if kind == "mfg.orientation":
        lines += ["# and in manufacturing.orientation, for each part: where it goes and which way pin 1 points"]
    if kind == "mfg.edge":
        lines += ["# and in manufacturing.bodies, for parts meant to reach past the edge: how far (max_overhang)"]
    return "\n".join(lines)


def _b_requirement(g: list) -> dict:
    kind, parts, states = _info(g, "kind"), _union(g, "parts"), _info(g, "states", "")
    cat = _info(g, "category", "missing_requirement")
    classes = ", ".join(sorted({o["info"].get("defect_class") for o in g if o["info"].get("defect_class")}))
    observed = [o for o in g if o["origin"] in OBSERVED]
    concern = ("artifact consistency" if cat == "artifact_currency" or kind.startswith(("drc.", "artifact.")) or
               any(o["info"].get("defect") == "inconsistency" for o in g) else "independent intent")
    test = _test(g) if any(o["origin"] == "coverage" for o in g) else _verify_test(g, engine_of(kind))
    if cat == "requirement_scope":
        silent = sorted({x for o in g for x in o["info"].get("silent") or []})
        return {"category": cat, "kind": kind, "verification": _verification(kind), "concern": concern,
                "missing": f"why the stated {kind} requirements do not examine these defects",
                "gap": f"{_plural(len(observed), 'defect')} ({classes}) met no requirement in scope, although {kind} is stated",
                "template": None, "test": test,
                "why": (f"{_names(silent)} {'does' if len(silent) == 1 else 'do'} not pass on the unmutated project, so could notice nothing; resolve "
                        "that first." if silent else f"The stated {kind} requirements do not read what these defects change; see what they compare.")}
    gap = (f"{_plural(len(observed), 'defect')} ({classes}){' of ' + _names(parts) if parts else ''} met no {kind} requirement" if observed
           else f"no {kind} requirement states {states}")
    return {"category": cat, "kind": kind, "verification": _verification(kind), "concern": concern, "missing": f"a {kind} requirement: {states}",
            "gap": gap, "template": _requirement_template(kind, parts), "test": test,
            "why": f"{kind} would state {states}; state it from the design intent, not from the design files."}


def _b_currency(g: list) -> dict:
    role, source, kind = _info(g, "role"), _info(g, "source"), _info(g, "kind")
    lines = ["# requirements file", "requirements:", f"  - id: {_ph('id')}", f"    kind: {kind}"]
    if kind == "artifact.placement_current":
        lines += [f"    role: {role}", f"    placement_options: [{_ph('the export options that made the file')}]"]
    elif kind.startswith("artifact."):
        lines.append(f"    # state the export options that made the file ({'gerber_options, drill_options' if 'fabrication' in kind else 'as for kicad-cli'})")
    elif kind == "mfg.placement_position":
        lines.append("    # and the assembler's convention in manufacturing.placement")
    lines.append(f"    text: {_ph(f'the {role} file is made from the current {source}')}")
    observed = [o for o in g if o["origin"] in OBSERVED]
    muts = [o for o in observed if o["evidence"].get("mutant")]
    gap = (f"{_plural(len(muts), 'inconsistency')} of the {role} file with the design met no requirement" if muts else
           f"nothing establishes that the {role} file was made from the current {source}")
    return {"category": "artifact_currency", "kind": kind, "verification": _verification(kind), "concern": "artifact consistency",
            "missing": f"evidence that the {role} file is made from the current {source}", "gap": gap, "template": "\n".join(lines),
            "test": _test(g) if muts else _coverage_cmd(_info(g, "project_file", "project.yaml"), {"artifact": [role], "category": ["inconsistency"]}),
            "why": f"Passes that rest on the {role} file describe the {source} only if the file is current; without such a requirement a stale or "
                   "edited file is not noticed and the run stays incomplete."}


def _b_stated(g: list) -> dict:
    rid, kind, verdict = _info(g, "rid"), _info(g, "kind"), _info(g, "verdict", "")
    reason, what = _info(g, "reason", ""), _info(g, "establishes", "")
    passes = verdict == "pass"
    return {"category": "artifact_currency", "kind": kind, "verification": _verification(kind), "concern": "artifact consistency",
            "missing": f"what {rid} needs to {'cover the whole file' if passes else 'pass'} on this project",
            "gap": f"{rid} ({kind}) {'passes' if passes else 'is ' + verdict.replace('_', ' ')}" + (f": {reason}" if reason else "")
                   + f"; so nothing shows that {what}",
            "template": None, "test": _verify_test(g, engine_of(kind)),
            "why": f"{rid} is the requirement that would show it, so no new one is needed; its reason in the report names what it lacks."}


def _b_source_missing(g: list) -> dict:
    role, source = _info(g, "role"), _info(g, "source")
    return {"category": "artifact_currency", "kind": None, "verification": "artifact", "concern": "artifact consistency",
            "missing": f"the {source} the {role} file was made from", "gap": f"the project names a {role} file but not the {source} it comes from",
            "template": "\n".join(["# project file", "artifacts:", f"  {source}: {_ph(f'the {source} the {role} file was made from')}"]),
            "test": None, "why": f"Without its source the {role} file is taken as it is: nothing can show that it describes the current design."}


def _b_board(g: list) -> dict:
    missing = list(dict.fromkeys(k for o in g for k in o["info"].get("missing") or []))
    lines = ["# requirements file", "requirements:"]
    for k in missing:
        lines += [f"  - id: {_ph('id')}", f"    kind: {k}"]
    return {"category": "missing_requirement", "kind": missing[0] if missing else "drc.connected", "verification": "artifact",
            "concern": "artifact consistency",
            "missing": "evidence that the board's copper implements the simulated netlist",
            "gap": "simulated results are about the netlist: nothing shows that the board implements it",
            "template": "\n".join(lines), "test": _verify_test(g, None),
            "why": "drc.connected, drc.clean and drc.parity (or structure.board) together show that the copper is the circuit that was simulated."}


def _b_gap(g: list) -> dict:
    layer = "model" if g[0]["cls"] == "model_gap" else "scenario"
    fact, how = _info(g, "fact", ""), _info(g, "how", "")
    reqs = _union(g, "requirements")
    return {"category": "incomplete_model" if layer == "model" else "inadequate_scenario", "kind": _info(g, "kind"), "verification": "simulation",
            "concern": "model applicability" if layer == "model" else "scenario",
            "missing": fact + (f"; to establish it: {how}" if how else ""),
            "gap": f"{_names(reqs)} {'is' if len(reqs) == 1 else 'are'} not decided: {fact}", "template": None, "test": _verify_test(g, "ngspice"),
            "why": f"The numbers are kept as simulation output; a verdict needs this {layer} fact established from the design and the bindings "
                   f"(it withholds {_info(g, 'withholds', 'a pass')})."}


def _b_information(g: list) -> dict:
    kind, parts = _info(g, "kind"), _union(g, "parts")
    hints = sorted({o["info"].get("hint") for o in g if o["info"].get("hint")})
    template = None
    if any("zero rotation" in h for h in hints):
        template = "\n".join(["# requirements file: the assembler's convention, with its source", "manufacturing:", "  placement:", "    parts:"] + [
            line for p in parts for line in (f"      {_key(p)}:", f"        rotation_offset: {_ph('the assembler zero rotation for this footprint')}",
                                             f"        status: {_ph('documented, derived or user')}", f"        source: {_ph('the assembler document')}")])
    return {"category": "missing_requirement", "kind": kind, "verification": _verification(kind),
            "concern": "artifact consistency" if kind.startswith("mfg.placement") else "independent intent",
            "missing": f"the information {kind} says it needs for each listed part",
            "gap": f"{_names(_union(g, 'requirements'))} could not be evaluated for {_names(parts)}"
                   + (": " + "; ".join(hints[:2]) + (f" (and {len(hints) - 2} more)" if len(hints) > 2 else "") if hints else ""),
            "template": template, "test": _verify_test(g, "manufacturing"),
            "why": "The check names what it needs; it is the assembler's or the design intent's to say. Its findings in the report give it per part."}


def _b_unexplained(g: list) -> dict:
    titles = sorted({t for o in g for t in o["info"].get("titles") or []})
    reasons = sorted({o["info"].get("reason") for o in g if o["info"].get("reason")})
    muts = [o["evidence"].get("mutant") for o in g]
    concern = "artifact consistency" if any(o["info"].get("category") == "inconsistency" for o in g) else "independent intent"
    kinds = sorted({k for o in g for k in o["info"].get("kinds") or []})
    return {"category": "unexplained_miss", "kind": None, "verification": _verification(kinds[0] if kinds else None, _info(g, "where", "design")),
            "concern": concern, "missing": f"why {', '.join(titles) or 'the checks in scope'} did not notice these changes although they are in scope",
            "gap": f"{_plural(len(g), 'defect')} in scope of {', '.join(titles) or 'a check'} passed: {_names(muts, 4)}", "template": None,
            "test": _test(g),
            "why": ("; ".join(reasons) + ". " if reasons else "") + "Nothing the project states explains the miss: look at the mutant and at what the "
                   "requirements in scope compare. If one of them should have failed, the check is at fault."}


def _b_unsupported(g: list) -> dict:
    classes = sorted({o["info"].get("defect_class") for o in g if o["info"].get("defect_class")})
    where = _info(g, "where", "design")
    return {"category": "unsupported_capability", "kind": None, "verification": _verification(None, where), "concern": "configuration",
            "missing": f"a way to examine {', '.join(classes) or 'this defect'} (a review, or a tool outside this project)",
            "gap": f"no kind of requirement examines {', '.join(classes) or 'these defects'} ({_plural(len(g), 'defect')} unnoticed)",
            "template": None, "test": None, "why": "Circuitique states no requirement kind for this aspect of this artifact."}


def _b_never(g: list) -> dict:
    reqs = _union(g, "requirements")
    title, engine = _info(g, "title", "its check"), _info(g, "engine")
    n = max(o["evidence"].get("in_scope_mutants", 0) for o in g)
    kind = _info(g, "kind")
    return {"category": "requirement_scope", "kind": kind, "verification": _verification(kind) if kind else _ENGINE_VERIFICATION.get(engine, "artifact"),
            "concern": "independent intent",
            "missing": f"which defect each listed requirement of {title} is meant to notice, and a change of the design that makes it fail",
            "gap": f"{_names(reqs)} never failed on an executed mutant (up to {n} in scope of {title})",
            "template": None, "test": _coverage_cmd(_info(g, "project_file", "project.yaml"), {"category": ["design"]}, engine),
            "why": "It passes on the unmutated project and on every defect tried: it may be vacuous, or the defects tried do not reach what it "
                   "examines. Nothing is known about defects that were not tried."}


_EXCLUDED = {
    "ignore_parts": ("whether the parts that ignore_parts excludes are meant to be outside the comparison", "structure.netlist"),
    "ignore_pins": ("whether the pins that ignore_pins or ignore_parts exclude are meant to be outside the comparison", "structure.netlist"),
    "net_names": ("whether the net names are part of the design intent", "structure.netlist"),
    "board_only": ("whether board-only footprints (holes, fiducials) are meant to be outside the board comparison", "structure.board"),
    "board_pad": ("whether the excluded board pads are meant to be outside the comparison", "structure.board"),
    "other": ("whether what these mutants change is meant to be outside the comparison", "structure.netlist"),
}


def _b_excluded(g: list) -> dict:
    rule = _info(g, "rule", "other")
    missing, kind = _EXCLUDED[rule]
    parts, pins = _union(g, "parts"), _union(g, "pins")
    globs = sorted({o["info"].get("glob") for o in g if o["info"].get("glob")})
    if rule == "net_names":
        lines = ["# spec.yaml: only if the net names are part of the design intent", "options:", "  compare_net_names: true"]
    elif rule in ("ignore_parts", "board_only"):
        lines = ["# spec.yaml: a part named under parts is compared even where ignore_parts matches it", "parts:"] + [
            line for p in parts for line in (f"  {_key(p)}:", f"    footprint: {_ph(f'intended footprint of {p}, from the design intent')}")]
    else:
        lines = ["# spec.yaml: remove the pins from ignore_pins (or name their part) and state their nets from the design intent", "nets:"] + [
            f"  {_ph(f'net of {p}, from the design intent')}: [{_key(p)}, {_ph('the other pins of that net')}]" for p in pins]
    # an exclusion the specification states (a glob of ignore_parts; ignore_pins, the only way pins leave the comparison) is a choice
    deliberate = rule == "ignore_pins" or rule == "ignore_parts" and all(o["info"].get("glob") for o in g)
    why = ("The exclusion was deliberate (" + (f"ignore_parts {', '.join(globs)}" if rule == "ignore_parts" else "ignore_pins or ignore_parts")
           + " in the specification) and is listed so it can be confirmed: keep it if it is meant, and the listed changes stay unexamined."
           if deliberate else "The exclusion is the specification's own statement; keep it if it is meant, and the listed changes stay unexamined.")
    return {"category": "requirement_scope", "kind": kind, "verification": "structure", "concern": "independent intent", "missing": missing,
            "deliberate": deliberate,
            "gap": f"{_plural(len(g), 'mutant')} of {_names(pins or parts)} could not be noticed: "
                   + ({"ignore_parts": f"excluded by ignore_parts {', '.join(globs)}" if globs else "not named by the specification",
                       "ignore_pins": f"excluded from the comparison{' by ' + ', '.join(globs) if globs else ''}",
                       "net_names": "only net names changed, and names are not compared", "board_only": "board-only footprints are not compared",
                       "board_pad": "the board pads are not compared", "other": "nothing an enabled check reads changed"}[rule]),
            "template": "\n".join(lines), "test": _test(g), "why": why}


def _b_undetected(g: list) -> dict:
    muts = [o["evidence"].get("mutant") for o in g]
    return {"category": "unexplained_miss", "kind": "structure.netlist", "verification": "structure", "concern": "independent intent",
            "missing": "why the comparison read what these mutants changed and reported nothing",
            "gap": f"{_plural(len(g), 'genuine mutant')} not detected: {_names(muts, 4)}", "template": None, "test": _test(g),
            "why": "The checks read what changed but reported nothing; compare the specification's statement with the change (a footprint stated "
                   "without its library, for example, does not see a change of the library)."}


def _b_part_unstated(g: list) -> dict:
    parts = _union(g, "parts")
    lines = ["# spec.yaml: the part, and its pins in nets, from the design intent", "parts:"] + [
        line for p in parts for line in (f"  {_key(p)}:", f"    value: {_ph(f'intended value of {p}, from the design intent')}",
                                         f"    footprint: {_ph(f'intended footprint of {p}, from the design intent')}")]
    return {"category": "missing_requirement", "kind": "structure.netlist", "verification": "structure", "concern": "configuration",
            "missing": "the listed critical parts in the specification: their connections, value and footprint, from the design intent",
            "gap": f"the specification does not name {_names(parts)}, which the project marks critical", "template": "\n".join(lines), "test": None,
            "why": "A part the specification does not name is compared only as present or absent, if at all."}


_BUILDERS = {"stated": _b_stated, "statement": _b_statement, "connection": _b_connection, "population": _b_population, "rating_requirement": _b_rating_requirement,
             "rating_data": _b_rating_data, "rating_scenario": _b_rating_scenario, "bom_compare": _b_bom_compare, "placement": _b_placement,
             "requirement": _b_requirement, "currency": _b_currency, "source_missing": _b_source_missing, "board_unestablished": _b_board,
             "model_gap": _b_gap, "scenario_gap": _b_gap, "information_missing": _b_information, "unexplained": _b_unexplained,
             "unsupported": _b_unsupported, "never_failed": _b_never, "excluded": _b_excluded, "undetected": _b_undetected,
             "part_unstated": _b_part_unstated}


def _group_key(o: dict) -> tuple:
    """Observations that ask for the same thing: the same category, kind and missing information (decided per observation)."""
    b = _BUILDERS[o["cls"]]([o])
    return (b["category"], b["kind"] or "", b["missing"], o["cls"])


def _build(group: list, critical: dict) -> dict:
    b = _BUILDERS[group[0]["cls"]](group)
    origins = sorted({o["origin"] for o in group}, key=ORIGINS.index)
    evidence, seen = [], set()
    for o in group:
        k = json.dumps(o["evidence"], sort_keys=True)
        if k not in seen:
            seen.add(k)
            evidence.append(o["evidence"])
    uncovered = {o["evidence"].get("mutant") for o in group if o["uncovered"] and o["evidence"].get("mutant")}
    affects = {k: _union(group, k) for k in ("parts", "pins", "nets", "artifacts", "requirements")}
    avail = [o["available"] for o in group]
    engine_ok = True if True in avail else False if False in avail else None
    key = json.dumps([b["category"], b["kind"] or "", b["missing"], affects["parts"], affects["pins"], affects["requirements"], affects["artifacts"]])
    observed = bool(set(origins) & set(OBSERVED))
    concern = b["concern"] if observed else "configuration"      # general recommendations rank after every observed one
    return {"id": "", "origin": origins[0], "origins": origins, "basis": "observed" if observed else "general",
            "category": b["category"], "gap": b["gap"], "evidence": evidence, "affects": affects, "verification": b["verification"],
            "missing_information": b["missing"], "requirement_kind": b["kind"], "template": b["template"], "targeted_test": b["test"],
            "why": b["why"], "addresses": len(evidence),
            "priority": {"rank": 0, "uncovered_defects": len(uncovered), "concern": concern, "critical": _critical_of(affects["parts"], critical),
                         "engine_available": engine_ok, "deliberate_exclusion": bool(b.get("deliberate"))},
            "_obs": group, "_key": key}


def _order(recs: list) -> list:
    """Deliberate exclusions after everything else; then most uncovered defects first, concern, critical parts, engine available;
    ties by key. Ranks and ids follow."""
    def key(r):
        p = r["priority"]
        return (1 if p.get("deliberate_exclusion") else 0, -p["uncovered_defects"],
                CONCERNS.index(p["concern"]) if p["concern"] in CONCERNS else len(CONCERNS), 0 if p["critical"] else 1,
                {True: 0, False: 2}.get(p["engine_available"], 1),
                r.get("_key") or json.dumps([r["category"], r["requirement_kind"] or "", r["missing_information"]]))
    recs = sorted(recs, key=key)
    for i, r in enumerate(recs, 1):
        r["id"], r["priority"]["rank"] = f"R{i}", i
    return recs


def _finish(obs: list, critical: dict) -> list:
    """Group, build and order. Observed and general observations are never grouped together; a general statement about a part an
    observed one of the same kind already names is that gap, and the observed one is its evidence."""
    keyed = [(_group_key(o), o) for o in sorted(obs, key=lambda o: json.dumps(o, sort_keys=True))]     # whatever the report's order
    seen: dict = {}
    for k, o in keyed:
        if o["origin"] in OBSERVED:
            seen.setdefault(k, set()).update(o["parts"])
    groups: dict = {}
    for k, o in keyed:
        if o["origin"] == "configuration" and o["parts"] and set(o["parts"]) <= seen.get(k, set()):
            continue
        groups.setdefault((k, o["origin"] in OBSERVED), []).append(o)
    return _order([_build(g, critical) for g in groups.values()])


def merge(*lists, project=None, critical: dict | None = None) -> list:
    """One ordered list from the recommendations of several sources. Those that ask for the same thing (same category, kind and
    missing information) become one, listing every gap they address; ``addresses`` counts them. Recommendations that carry their
    observations are rebuilt from them; others (read back from JSON) are joined as they are. The output has no private keys."""
    critical = critical_parts(project) if critical is None else critical
    obs, opaque = [], []
    for recs in lists:
        for r in recs or []:
            (obs.extend(r["_obs"]) if r.get("_obs") else opaque.append(r))
    out = _finish(obs, critical) if obs else []
    joined: dict = {}
    for r in opaque:
        k = (r.get("category"), r.get("requirement_kind") or "", r.get("missing_information"), r.get("basis"))
        if k not in joined:
            joined[k] = json.loads(json.dumps({x: v for x, v in r.items() if not x.startswith("_")}))
            continue
        j = joined[k]
        j["evidence"] += [e for e in r.get("evidence") or [] if e not in j["evidence"]]
        for a, vs in (r.get("affects") or {}).items():
            j["affects"][a] = sorted(set(j["affects"].get(a, [])) | set(vs))
        j["origins"] = sorted(set(j.get("origins", [])) | set(r.get("origins", [])), key=ORIGINS.index)
        j["addresses"] = len(j["evidence"])
    for j in joined.values():
        j["priority"]["critical"] = _critical_of(j["affects"].get("parts", []), critical)
    out = _order([*out, *joined.values()])
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in out]


# ---- one entry point

def report_kind(rep) -> str:
    """coverage | mutation | verification, from the report itself; LoadError for anything else."""
    if not isinstance(rep, dict):
        raise LoadError("not a Circuitique report: expected a JSON object")
    if rep.get("kind") == "coverage" and "mutants" in rep and "analysis" in rep:
        return "coverage"
    if rep.get("command") == "mutate" and "mutants" in rep:
        return "mutation"
    if rep.get("tool") == "circuitique" and "requirements" in rep and "engines" in rep:
        return "verification"
    if rep.get("kind") == "recommendations":
        raise LoadError("this is already a recommendation report; give the coverage, verify or mutate report it was made from")
    raise LoadError("not a coverage, verify or mutate report of Circuitique")


def _need(rep, kind: str) -> None:
    got = report_kind(rep)
    if got != kind:
        raise LoadError(f"expected a {kind} report, got a {got} report")


def recommend(rep: dict, project=None) -> dict:
    """Recommendations for any report, plus the general ones of the project when it is given. Plain data."""
    kind = report_kind(rep)
    it = Intent(project)
    obs = {"coverage": lambda: _coverage_obs(rep, it), "mutation": lambda: _mutation_obs(rep),
           "verification": lambda: _verification_obs(rep, it)}[kind]()
    if project is not None:
        obs += _configuration_obs(it, _noticed(rep) if kind == "coverage" else frozenset())
    recs = _finish(obs, it.critical)
    name = rep.get("project") if kind == "coverage" else (rep.get("project") or {}).get("name") if kind == "verification" else None
    return {"format": FORMAT, "tool": "circuitique", "kind": "recommendations",
            "source": {"report": kind, "project": name or (project.name if project is not None else None),
                       "project_given": project is not None},
            "recommendations": [{k: v for k, v in r.items() if not k.startswith("_")} for r in recs], "notes": notes(rep, project)}


def targeted(rep: dict) -> bool:
    """Whether a coverage report is about selected mutants only: its selection has selectors or named targets. A selection of
    engines alone (``--engine``) makes every mutant of an untargeted campaign, so that report is not targeted."""
    sel = rep.get("selection") if isinstance(rep, dict) else None
    return isinstance(sel, dict) and bool(sel.get("selectors") or sel.get("clauses") or sel.get("named"))


def attach(rep: dict, project=None) -> dict:
    """``rep`` with ``recommendations`` and ``recommendation_notes`` (see ``recommend``) added. Advice only: a report digest does not
    cover them, and a failure here leaves the report as it is, with the reason as a note."""
    try:
        res = recommend(rep, project)
        rep["recommendations"], rep["recommendation_notes"] = res["recommendations"], res["notes"]
    except Exception as e:      # advice must never cost the run it is about
        rep["recommendations"], rep["recommendation_notes"] = [], [f"no recommendation could be made: {type(e).__name__}: {e}"]
    return rep


def _noticed(rep: dict) -> set:
    """(part, aspect) of every executed mutant that some check detected, inside or outside its declared scope."""
    return {(p, a) for m in rep.get("mutants") or [] if m.get("state") == "executed" and any(
        c.get("outcome") in ("detected", "detected_outside") for c in (m.get("cells") or {}).values()) for p in m.get("parts") or []
        for a in m.get("aspects") or []}


def notes(rep: dict, project=None) -> list:
    """What the reader should know about the report beside the recommendations: what limits them."""
    kind, out = report_kind(rep), []
    named = rep.get("project") if kind == "coverage" else (rep.get("project") or {}).get("name") if kind == "verification" else None
    if project is not None and named and named != project.name:
        out.append(f"the report is about project {named!r}, the project file given names {project.name!r}: explanations may not apply")
    if project is None and kind != "mutation":
        out.append("the project was not given (--project): explanations that need what the intent states were not checked, and no general "
                   "recommendation was made")
    if kind == "coverage":
        a = rep.get("analysis") or {}
        sel = rep.get("selection") or {}
        if targeted(rep):
            out.append(f"a targeted campaign ({' '.join(sel.get('selectors') or []) or 'named targets'}): it is evidence about its "
                       f"{_plural(len(rep.get('mutants') or []), 'mutant')} only, so no requirement is said to have never failed")
        elif sel.get("engines"):
            out.append(f"only {', '.join(sel['engines'])} {'was' if len(sel['engines']) == 1 else 'were'} run: what the checks of the other engines "
                       "would have noticed is not known")
        if rep.get("cancelled"):
            out.append("the campaign was cancelled: only the executed mutants are evidence")
        if rep.get("originals_unchanged") is False:
            out.append("files of the project changed while the campaign ran: the report may not describe the current files")
        errors = [r["id"] for r in a.get("residual") or [] if r.get("kind") == "error"]
        if errors:
            out.append(f"{_plural(len(errors), 'mutant')} ended in an error ({_names(errors, 4)}); they are no evidence either way: run them again")
        bad = [x for x in (rep.get("baseline") or {}).get("not_passing") or []
               if not (x.get("kind", "").startswith("rating.") and _RATING_DATA.search(x.get("reason", "")))]
        if bad:
            out.append(f"{_plural(len(bad), 'requirement')} {'does' if len(bad) == 1 else 'do'} not pass on the unmutated project "
                       f"({_names([x['id'] for x in bad], 6)}): what only {'it' if len(bad) == 1 else 'they'} could notice is listed as noticed by "
                       "nothing; `circuitique recommend` on the verify report names the missing facts")
        idle = [x["id"] for x in a.get("requirements") or []
                if x.get("baseline") == "pass" and not x.get("failed_on") and not x.get("in_scope_mutants_of_its_check")]
        if idle:
            out.append(f"{_names(idle, 6)}: no executed mutant was in scope of {'its' if len(idle) == 1 else 'their'} check, so the campaign says "
                       "nothing about them")
        untested = (a.get("parts") or {}).get("untested") or []
        if untested:
            out.append(f"{_plural(len(untested), 'part')} {'has' if len(untested) == 1 else 'have'} facts no executed mutant changed "
                       f"({_names([u['part'] for u in untested], 6)}): a targeted campaign (--select part=...) tries them")
    elif kind == "mutation":
        if rep.get("baseline") != "PASS":
            out.append("the unmodified design does not pass the checks, so no mutant was run: fix that first")
        s = rep.get("summary") or {}
        if s.get("invalid"):
            out.append(f"{_plural(len(s['invalid']), 'invalid mutant')} {'was' if len(s['invalid']) == 1 else 'were'} left out; they say nothing")
    else:
        idle = [r["id"] for r in rep.get("requirements") or [] if r.get("verdict") in ("not_verified", "indeterminate")
                and r.get("status") in ("unavailable", "not_run", "cancelled", "timeout")]
        if idle:
            one = len(idle) == 1
            out.append(f"{_plural(len(idle), 'requirement')} {'was' if one else 'were'} not evaluated because {'its' if one else 'their'} "
                       f"engine did not run ({_names(idle, 6)}): that is an execution status, not a gap in the requirements")
        failed = [r["id"] for r in rep.get("requirements") or [] if r.get("verdict") == "fail"]
        if failed:
            out.append(f"{_plural(len(failed), 'requirement')} {'fails' if len(failed) == 1 else 'fail'} ({_names(failed, 6)}): "
                       "a failure is a finding about the design, not a gap, and gets no recommendation")
        for role in rep.get("missing_artifacts") or []:
            out.append(f"the {role} file named by the project does not exist")
    return out


# ---- text and command line

_CAT = {c: c.replace("_", " ") for c in CATEGORIES}


def render_text(res: dict, *, limit: int = 30) -> str:
    """Short text: observed recommendations first, general ones apart, each with its gap, the fact to establish, its evidence,
    the template and the targeted test."""
    src = res.get("source") or {}
    recs = res.get("recommendations") or []
    obs = [r for r in recs if r.get("basis") == "observed"]
    gen = [r for r in recs if r.get("basis") != "observed"]
    what = {"coverage": "coverage", "mutation": "mutate", "verification": "verify"}.get(src.get("report"), "?")
    out = [f"Circuitique recommendations" + (f": {src['project']}" if src.get("project") else "") + f" (from a {what} report)",
           "  Each names a fact to establish from the design intent, a data sheet or the assembler. None states a value or changes a verdict.", ""]

    def show(r) -> list:
        p = r["priority"]
        tail = [f"{p['uncovered_defects']} unnoticed defect(s)"] if p["uncovered_defects"] else []
        tail.append(f"addresses {r['addresses']}")
        if p["critical"]:
            tail.append("critical: " + ", ".join(c["part"] + (f" ({c['reason']})" if c["reason"] else "") for c in p["critical"]))
        if p["engine_available"] is False:
            tail.append("the engine is not available here")
        if p.get("deliberate_exclusion"):
            tail.append("deliberate exclusion, listed to be confirmed")
        lines = [f"  {r['id']:<4}{_CAT.get(r['category'], r['category'])}" + (f", {r['requirement_kind']}" if r["requirement_kind"] else "")
                 + f" [{'; '.join(tail)}]", f"      gap: {r['gap']}", f"      establish: {r['missing_information']}"]
        ev = [_evidence_text(e) for e in r["evidence"]]
        lines.append(f"      evidence: {'; '.join(ev[:4])}" + (f"; and {len(ev) - 4} more" if len(ev) > 4 else ""))
        if r["why"]:
            lines.append(f"      why: {r['why']}")
        if r["template"]:
            lines += ["      template:"] + [f"        {x}" for x in r["template"].splitlines()]
        if r["targeted_test"]:
            lines.append(f"      test: {r['targeted_test']}")
        return lines

    out.append(f"  Observed (from executed mutants and verification results): {len(obs)}")
    for r in obs[:limit]:
        out += show(r)
    if len(obs) > limit:
        out.append(f"  ... {len(obs) - limit} more in the JSON output")
    if gen:
        out += ["", f"  General (from the project file alone, not observed on a mutant): {len(gen)}"]
        for r in gen[:limit]:
            out += show(r)
        if len(gen) > limit:
            out.append(f"  ... {len(gen) - limit} more in the JSON output")
    if res.get("notes"):
        out += ["", "  Notes:"] + [f"    - {n}" for n in res["notes"]]
    out += ["", "  A recommendation is advice about what to state next; whether a new requirement notices the defect is shown only by running its test."]
    return "\n".join(out)


def _evidence_text(e: dict) -> str:
    if e.get("mutant"):
        checks = ", ".join(e.get("checks") or [])
        return f"{e['mutant']} {e.get('outcome', '')}" + (f" ({checks})" if checks and e.get("outcome") != "ignored" else "") + (
            f": {e['reason']}" if e.get("reason") else "")
    if e.get("requirement"):
        return f"{e['requirement']} {e.get('verdict') or e.get('outcome', '')}".strip()
    if e.get("finding"):
        return f"finding {e['finding']}" + (f" ({', '.join(e.get('items') or [])})" if e.get("items") else "")
    return e.get("warning") or e.get("statement") or (f"the {e['artifact']} file" if e.get("artifact") else json.dumps(e))


def targeted_run(cmd) -> dict | None:
    """The selection a targeted coverage command states, as {"select": ["KEY=V,V", ...], "engines": [...]} and, where the command
    states one, "cap" (targets per operator), for an interface that starts it; None for any other command and for a coverage
    command without a selector (which would be a whole campaign)."""
    try:
        args = shlex.split(cmd) if isinstance(cmd, str) else []
    except ValueError:
        return None
    if args[:2] != ["circuitique", "coverage"]:
        return None
    out: dict = {"select": [], "engines": []}
    it = iter(args[3:])
    for a in it:
        key = {"--select": "select", "--engine": "engines", "--max-per-operator": "cap"}.get(a)
        if key is None:
            return None
        v = next(it, None)
        if v is None:
            return None
        if key == "cap":
            if not v.isdecimal() or "cap" in out:
                return None
            out["cap"] = int(v)
        else:
            out[key].append(v)
    return out if out["select"] else None


def brief(recs: list, notes=(), *, limit: int = 3, source: str = "") -> list:
    """A few lines for a report's text: how many recommendations there are, observed ones before general ones, the first ``limit``
    with their targeted test. ``source``: how to see them all."""
    recs = recs or []
    obs = [r for r in recs if r.get("basis") == "observed"]
    gen = [r for r in recs if r.get("basis") != "observed"]
    if not recs:
        return [f"  Recommendations: none{'; ' + notes[0] if notes else ''}"]
    out = [f"  Recommendations: {len(obs)} observed (from what was run), {len(gen)} general (from the project file alone)"
           + (f"; {source}" if source else "")]
    for r in [*obs, *gen][:limit]:
        out.append(f"    {r['id']} ({r.get('basis')}) {_CAT.get(r['category'], r['category'])}: {r['gap']}")
        out.append(f"      establish: {r['missing_information']}")
        if r.get("targeted_test"):
            out.append(f"      test: {r['targeted_test']}")
    if len(recs) > limit:
        out.append(f"    ... {len(recs) - limit} more")
    return out


def load_any(path: str) -> dict:
    """A report as written by Circuitique. A verify report must still match its digest."""
    try:
        rep = json.loads(decode_input(read_input(path), path, "report"))
    except ValueError as e:
        raise LoadError(f"report {path}: invalid JSON: {e}") from e
    if report_kind(rep) == "verification":
        from .cli import load_report
        rep = load_report(path)
    return rep


def _writable(path: str, inputs: list) -> None:
    from ..cli import _refuse_output_over_input
    from .cli import previous_output
    _refuse_output_over_input([path], [p for p in inputs if p and os.path.exists(p)])
    if os.path.islink(path) or (os.path.isfile(path) and os.stat(path).st_nlink != 1):
        raise LoadError(f"refusing to write through {path}: it is a link")
    if os.path.exists(path) and not previous_output(path):
        try:
            mine = json.loads(read_input(path)).get("kind") == "recommendations"
        except (ValueError, AttributeError, LoadError):
            mine = False
        if not mine:
            raise LoadError(f"refusing to overwrite {path}: it exists and is not a report written by Circuitique")


def cmd_recommend(args) -> int:
    from ..cli import _write_line
    from ..report import write_json
    from .project import load_project
    project = load_project(args.project) if args.project else None
    rep = load_any(args.report)
    if args.json:
        _writable(args.json, [args.report, *([project.path, project.intent_path, *project.artifacts.values()] if project else [])])
    res = recommend(rep, project)
    _write_line(render_text(res))
    if args.json:
        write_json(args.json, res)
    return 0


def add_recommend_command(sub) -> None:
    r = sub.add_parser("recommend", help="say which independent fact or requirement would close the gaps a coverage, verify or mutate report shows",
                       epilog="Exit code: 0 the report was read (with or without recommendations); 2 it could not be read. Nothing is run and no "
                              "verdict changes.")
    r.add_argument("report", help="a coverage, verify or mutate JSON report")
    r.add_argument("--project", metavar="PROJECT", help="the project file: explanations use what the intent states, and general recommendations are added")
    r.add_argument("--json", metavar="OUT", help="write the recommendations as JSON to OUT")
    r.set_defaults(func=cmd_recommend)
