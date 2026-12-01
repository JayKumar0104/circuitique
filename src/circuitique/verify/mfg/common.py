"""What every manufacturing check shares: collecting results, strict reading of intent values, parts of the design."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from ...model import LoadError, decode_input, short_repr
from ...reader import one
from ...sexp import ParseError, find, parse, uq
from ..model import Finding, Measurement, RequirementResult, Status, Validity, Verdict
from ..project import ProjectError, need_map
from ..quantity import parse as parse_quantity

ENGINE = "manufacturing"
EPS = 1e-6            # mm or degrees: numerical noise allowed on every comparison
_PLAIN_MM = re.compile(r"[-+]?[0-9.]+(?:[eE][-+]?[0-9]+)? ?(?:mm)?\Z")
_PLAIN_DEG = re.compile(r"[-+]?[0-9.]+(?:[eE][-+]?[0-9]+)? ?(?:deg)?\Z")
_RANGE = re.compile(r"([A-Za-z_]+)([1-9][0-9]{0,4})\s*[-–]\s*([A-Za-z_]+)([1-9][0-9]{0,4})\Z")
MAX_RANGE = 1000


class Unreadable(LoadError):
    """A manufacturing file that cannot be read as what it should be: damaged, incomplete, or ambiguous."""


class Incomplete(Unreadable):
    """The file is truncated, empty, or lacks something without which it does not mean anything."""


class Unsupported(Unreadable):
    """The file may be fine, but it uses something this reader does not interpret."""


@dataclass
class Check:
    """The evaluation of one requirement: what differed, what could not be decided, and what was compared."""

    kind: str
    findings: list = field(default_factory=list)
    caveats: list = field(default_factory=list)
    measurements: list = field(default_factory=list)
    limits: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    compared: int = 0
    needs: list = field(default_factory=list)         # information or files that are missing
    undecided: list = field(default_factory=list)
    fails: list = field(default_factory=list)
    status: Status = Status.COMPLETED
    config: dict = field(default_factory=dict)        # conventions used, part of the evidence identity

    def fail(self, kind: str, message: str, *items) -> None:
        self._add(self.fails, kind, message, items, "error")

    def unsure(self, kind: str, message: str, *items) -> None:
        """Looked at, not decided: the result cannot be a pass."""
        self._add(self.undecided, kind, message, items, "warning")

    def need(self, message: str, *items) -> None:
        """Cannot be evaluated without this information."""
        self._add(self.needs, f"{self.kind}.information_missing", message, items, "warning")

    def info(self, kind: str, message: str, *items) -> None:
        self.findings.append(Finding(ENGINE, kind, message, [str(i) for i in items], "info"))

    def _add(self, to: list, kind, message, items, severity) -> None:
        f = Finding(ENGINE, kind, message, [str(i) for i in items], severity)
        to.append(f)
        self.findings.append(f)

    def caveat(self, text: str) -> None:
        if text not in self.caveats:
            self.caveats.append(text)

    def measure(self, name: str, value, unit: str = "", detail: str = "") -> None:
        self.measurements.append(Measurement(name, value, unit, None, detail))

    def result(self, rid: str, unit: str = "item") -> RequirementResult:
        """Any difference fails. Without one, missing information, undecided items or nothing to compare prevent a pass."""
        self.scope["compared"] = self.compared
        n = len(self.fails)
        verdict, validity, status = Verdict.PASS, Validity.VALID, self.status
        if n:
            verdict = Verdict.FAIL
            reason = f"{n} difference(s); first: {self.fails[0].message}"
            open_ = len(self.needs) + len(self.undecided)
            if open_:
                self.caveat(f"{open_} further point(s) could not be evaluated; first: {(self.needs + self.undecided)[0].message}")
            status = Status.COMPLETED
        elif self.needs:
            verdict, validity = Verdict.NOT_VERIFIED, Validity.NONE
            reason = self.needs[0].message + (f" (and {len(self.needs) - 1} more)" if len(self.needs) > 1 else "")
        elif self.undecided:
            verdict, validity = Verdict.INDETERMINATE, Validity.INCOMPLETE
            reason = self.undecided[0].message + (f" (and {len(self.undecided) - 1} more)" if len(self.undecided) > 1 else "")
        elif not self.compared:
            verdict, validity = Verdict.NOT_VERIFIED, Validity.NONE
            reason = "nothing was compared"
        else:
            reason = f"{self.compared} {unit}(s) compared, no differences"
        return RequirementResult(rid, verdict, reason, ENGINE, validity, status, self.measurements, self.limits, self.scope,
                                 self.caveats)


# ---- intent values

def keys(v, where: str, allowed, required=()) -> dict:
    d = need_map(v, where)
    for k in d:
        if k not in allowed:
            raise ProjectError(f"{where}: unknown key {short_repr(k)} (allowed: {', '.join(sorted(allowed))})")
    for k in required:
        if d.get(k) in (None, "", [], {}):
            raise ProjectError(f"{where}: missing {k!r}")
    return d


def text(v, where: str) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ProjectError(f"{where}: expected text, found {short_repr(v)}")
    return v


def choice(v, where: str, allowed) -> str:
    if v not in allowed:
        raise ProjectError(f"{where}: {short_repr(v)} is not one of {', '.join(allowed)}")
    return v


def flag(v, where: str) -> bool:
    if not isinstance(v, bool):
        raise ProjectError(f"{where}: expected true or false, found {short_repr(v)}")
    return v


def length(v, where: str, *, minimum: float | None = None) -> float:
    """A length in mm. An SI prefix ('5m') is refused: it could be read as a factor of 1000."""
    if isinstance(v, str) and not _PLAIN_MM.match(v):
        raise ProjectError(f"{where}: {short_repr(v)} is not a length in mm")
    out = parse_quantity(v, where, "mm")
    if minimum is not None and out < minimum:
        raise ProjectError(f"{where}: {short_repr(v)} is less than {minimum:g}")
    return out


def angle(v, where: str, *, minimum: float | None = None) -> float:
    if isinstance(v, str) and not _PLAIN_DEG.match(v):
        raise ProjectError(f"{where}: {short_repr(v)} is not an angle in degrees")
    out = parse_quantity(v, where, "deg")
    if minimum is not None and out < minimum:
        raise ProjectError(f"{where}: {short_repr(v)} is less than {minimum:g}")
    return out


def lengths(v, where: str, n: int) -> tuple:
    if not isinstance(v, list) or len(v) != n:
        raise ProjectError(f"{where}: expected a list of {n} lengths, found {short_repr(v)}")
    return tuple(length(x, f"{where}[{i}]") for i, x in enumerate(v))


def texts(v, where: str, allowed=None) -> list:
    if not isinstance(v, list) or not v:
        raise ProjectError(f"{where}: expected a non-empty list, found {short_repr(v)}")
    out = []
    for x in v:
        t = text(x, where)
        if allowed is not None and t not in allowed:
            raise ProjectError(f"{where}: {short_repr(t)} is not one of {', '.join(allowed)}")
        if t in out:
            raise ProjectError(f"{where}: {short_repr(t)} is listed twice")
        out.append(t)
    return out


def ref_list(cell: str, known=frozenset()) -> list:
    """References of a cell such as ``C1,C2`` or ``R1-R4``. A token that is a known reference is taken as it is."""
    joined = re.sub(r"\s*([-–])\s*", r"\1", cell.strip())
    out: list = []
    for tok in (t for t in re.split(r"[,;\s]+", joined) if t):
        m = None if tok in known else _RANGE.match(tok)
        if m and m.group(1) == m.group(3):
            a, b = int(m.group(2)), int(m.group(4))
            if not a < b <= a + MAX_RANGE:
                raise Unreadable(f"the reference range {tok!r} does not run upwards, or is too long")
            out += [f"{m.group(1)}{i}" for i in range(a, b + 1)]
        elif m:
            raise Unreadable(f"the reference range {tok!r} joins different prefixes")
        else:
            out.append(tok)
    return out


def ref_map(v, where: str, build) -> dict:
    """A mapping whose keys are references or lists of them (``R1,R2`` / ``R1-R3``); every reference once."""
    out: dict = {}
    for k, val in need_map(v, where).items():
        try:
            refs = ref_list(text(k, where))
        except Unreadable as e:
            raise ProjectError(f"{where}: {e}") from e
        for ref in refs:
            if ref in out:
                raise ProjectError(f"{where}: {ref} is stated twice")
            out[ref] = build(val, f"{where}: {ref}")
    return out


# ---- parts of the actual netlist

@dataclass
class NetPart:
    ref: str
    value: str
    footprint: str
    fields: dict
    dnp: bool = False
    not_in_bom: bool = False
    not_in_pos: bool = False
    variants: bool = False


_FLAGS = {"dnp": "dnp", "exclude_from_bom": "not_in_bom", "exclude_from_pos_files": "not_in_pos"}


def netlist_parts(data: bytes, path: str) -> dict:
    """ref -> NetPart. KiCad writes DNP and the exclusions as properties with no value, which ``Design`` does not keep."""
    try:
        root = parse(decode_input(data, path, "netlist"))
    except ParseError as e:
        raise LoadError(f"netlist {path}: {e}") from e
    comps = one(root, "components", "netlist", required=True)
    out: dict = {}
    for comp in find(comps, "comp"):
        ref = uq(one(comp, "ref", "component", required=True)[1])

        def get(name, comp=comp, ref=ref):
            n = one(comp, name, f"component {ref}")
            return uq(n[1]) if n is not None and len(n) == 2 else ""

        fields, flags = {}, {}
        sec = one(comp, "fields", f"component {ref}")
        for f in find(sec, "field") if sec is not None else ():
            fields[uq(one(f, "name", f"component {ref}", required=True)[1])] = uq(f[2]) if len(f) == 3 else ""
        for p in find(comp, "property"):
            name = uq(one(p, "name", f"component {ref}", required=True)[1])
            val = one(p, "value", f"component {ref}")
            val = uq(val[1]) if val is not None and len(val) == 2 else ""
            if name in _FLAGS:
                if val or name in fields:
                    raise Unsupported(f"component {ref}: a property {name!r} carries the text {val!r}; KiCad writes this property "
                                      "without one, so it is not clear whether the part is marked")
                flags[_FLAGS[name]] = True
        if ref in out:
            raise LoadError(f"duplicate reference {ref} in netlist")
        out[ref] = NetPart(ref, get("value"), get("footprint"), fields, variants=bool(find(comp, "variants")), **flags)
    return out
