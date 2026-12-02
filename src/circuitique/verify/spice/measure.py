"""Measurements on accepted simulation results, and the verdict rule.

A measurement is taken from the fine and from the coarse run, which differ in step, tolerances, gmin and chgtol. Four times
their difference (or the numerical floor, or what interpolation between points adds) is the numerical uncertainty: an
estimate from two runs, not a bound. A requirement whose limit lies within it is INDETERMINATE.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import bisect
import cmath
import math

from ...model import LoadError, short_repr
from ..model import Measurement, Requirement, Verdict
from ..project import ProjectError, need_keys, need_map, need_text
from ..quantity import QuantityError, parse, show
from . import contract
from .bindings import EXPECT, identity_problems, lookup, parse_expect, part_fields
from .deck import HIGH_OHM, AnchorError, Deck, held_weakly
from .rawfile import Plot
from .scenario import MAX_POINTS, anchor, parse_scenario, positive
from .simulate import Sim

REL_FLOOR = 1e-6
ABS_FLOOR = {"V": 1e-6, "A": 1e-11, "W": 1e-9, "dB": 1e-5, "V/V": 1e-8, "Hz": 0.0, "s": 0.0, "%": 1e-4}
SAFETY = 4.0              # |limit - value| must exceed SAFETY * |fine - coarse|
MAX_PHASE_STEP = math.radians(45)
REFINE = (4, 16)          # an AC sweep too coarse for the response is run again with these multiples of its points per decade, in turn
MAX_PPD = 2000            # points per decade that a scenario may have
BEYOND, BATTERY = 3.0, 50.0      # a node at rest above 3 times the sum of all sources plus 50 V (a battery inside a model) is implausible
MIN_REFERENCE = -60.0     # dB relative to the source: a weaker response at the reference frequency is not a pass band
FLAT = 0.5                # dB by which the response may vary over the octave at the reference frequency
NEAR_END = 0.02           # overshoot: the signal must end this close to 'final', as a fraction of the step
REVERSE_MAX = 0.5         # V, for polarised capacitors
OUTSIDE = 0.3             # V by which an output of a model may lie outside its supply
NOTHING_DB = -180.0       # relative to the source: below it nothing arrives
NOTHING = 1e-9            # of the limit: a smaller current of a source is no current
PLATEAU = 0.25            # over the last tenth of the window a signal with 'final: end' may move by this fraction of the band
ANALYSES = {
    "sim.voltage": ("op",), "sim.current": ("op",), "sim.power": ("op",), "sim.ac_gain": ("ac",), "sim.ac_cutoff": ("ac",),
    "sim.tran_value": ("tran",), "sim.tran_bounds": ("tran",), "sim.settling_time": ("tran",), "sim.overshoot": ("tran",),
    "sim.dc_sweep_bounds": ("dc",), "rating.voltage": ("op", "tran", "dc"), "rating.power": ("op", "tran", "dc"),
    "rating.current": ("op", "tran", "dc"),
}
RATING_UNIT = {"rating.voltage": "V", "rating.power": "W", "rating.current": "A"}
RATING_KEY = {"rating.voltage": "voltage", "rating.power": "power", "rating.current": "current"}
BASES = ("absolute_maximum", "recommended", "derated")
KINDS = (*ANALYSES, "sim.deck_matches_kicad")
_KEYS = {   # kind -> (allowed, required)
    "sim.voltage": (("at", "ref", "min", "max"), ("at",)),
    "sim.current": (("through", "pin", "sign", "min", "max"), ("through",)),
    "sim.power": (("part", "min", "max"), ("part",)),
    "sim.ac_gain": (("at", "ref", "input", "frequency", "unit", "min", "max"), ("at", "input", "frequency", "unit")),
    "sim.ac_cutoff": (("at", "ref", "reference_frequency", "drop", "direction", "min_reference", "min", "max"), ("at", "reference_frequency", "direction")),
    "sim.tran_value": (("at", "ref", "time", "min", "max"), ("at", "time")),
    "sim.tran_bounds": (("at", "ref", "from", "to", "min", "max"), ("at", "from", "to")),
    "sim.settling_time": (("at", "ref", "after", "until", "final", "band", "max"), ("at", "after", "until", "final", "band", "max")),
    "sim.overshoot": (("at", "ref", "after", "until", "initial", "final", "max"), ("at", "after", "initial", "final", "max")),
    "sim.dc_sweep_bounds": (("at", "ref", "from", "to", "min", "max"), ("at",)),
    "rating.voltage": (("part", "pins", "basis", "rating_from", "field", "factor", "derating", "reverse_max", "from", "to"), ("part",)),
    "rating.power": (("part", "basis", "rating_from", "field", "factor", "derating", "from", "to"), ("part",)),
    "rating.current": (("part", "pin", "basis", "rating_from", "field", "factor", "derating", "from", "to"), ("part",)),
    "sim.deck_matches_kicad": ((), ()),
}
# 'tolerances: nominal': the requirement is about the netlist's values; the stated tolerances are left to a stat requirement, or to nothing
_KEYS.update({k: ((*a, "tolerances"), r) for k, (a, r) in _KEYS.items() if k != "sim.deck_matches_kicad"})


class Unmeasurable(LoadError):
    """The quantity cannot be obtained from this design or result; ``verdict`` says what that means."""

    def __init__(self, text: str, verdict: Verdict = Verdict.INDETERMINATE):
        super().__init__(text)
        self.verdict = verdict


class TooCoarse(Unmeasurable):
    """The sweep is too coarse for the response: between two of its points the phase steps by more than MAX_PHASE_STEP. The only
    reason for which a measurement is taken again on a finer sweep (``finer_sweeps``)."""


def finer_sweeps(a) -> list:
    """Points per decade with which an AC sweep too coarse for the response is run again, in turn: REFINE times its own, within what a
    scenario may state (MAX_PPD, and scenario.MAX_POINTS over the sweep, of which the finer run has twice as many)."""
    if a.type != "ac":
        return []
    cap = min(MAX_PPD, int(MAX_POINTS / (2 * math.log10(a.p["stop"] / a.p["start"]))))
    return sorted({n for n in (min(a.p["ppd"] * k, cap) for k in REFINE) if n > a.p["ppd"]})


@dataclass
class Measured:
    """``low`` and ``high`` are equal for a single value. ``decided`` carries a verdict that follows without a number."""

    low: float
    high: float
    unit: str
    detail: str = ""
    floor: float = 0.0
    decided: Verdict | None = None
    marks: list = field(default_factory=list)     # plot annotations


# ---- parameters

def unit_of(req: Requirement) -> str:
    k = req.kind
    if k == "sim.ac_gain":
        return req.params["unit"]
    return RATING_UNIT.get(k) or {"sim.current": "A", "sim.power": "W", "sim.ac_cutoff": "Hz", "sim.settling_time": "s",
                                  "sim.overshoot": "%"}.get(k, "V")


def limits(req: Requirement) -> tuple:
    """(min or None, max or None) as numbers."""
    u = unit_of(req)
    w = f"requirement {req.id}"
    out = tuple(None if req.params.get(k) is None else parse(req.params[k], f"{w}: {k}", u) for k in ("min", "max"))
    return out


def validate(req: Requirement, scenarios: dict) -> list:
    """Problems of one requirement's parameters, as text. ``scenarios``: name -> Scenario."""
    try:
        _validate(req, scenarios)
    except LoadError as e:
        return [str(e)]
    return []


def _validate(req: Requirement, scenarios: dict) -> None:
    w, p, k = f"requirement {req.id}", req.params, req.kind
    allowed, required = _KEYS[k]
    need_keys(p, w, allowed, required)
    blank = next((x for x, v in p.items() if v is None), None)
    if blank is not None:
        raise ProjectError(f"{w}: {blank} is blank; remove it if it is not meant")
    if "tolerances" in p and str(p["tolerances"]).strip().lower() != "nominal":
        raise ProjectError(f"{w}: tolerances takes only 'nominal' (the requirement is about the netlist's values), not {p['tolerances']!r}")
    if k == "sim.deck_matches_kicad":
        if req.scenario is not None:
            raise ProjectError(f"{w}: {k} takes no scenario")
        return
    if req.scenario is None:
        raise ProjectError(f"{w}: {k} needs a scenario")
    if req.scenario not in scenarios:
        raise ProjectError(f"{w}: scenario {req.scenario} could not be read")
    sc = scenarios[req.scenario]
    a = sc.analysis
    if a.type not in ANALYSES[k]:
        raise ProjectError(f"{w}: {k} needs a scenario with analysis {' or '.join(ANALYSES[k])}, {req.scenario} is {a.type}")
    for key in ("at", "ref"):
        if p.get(key) is not None:
            anchor(p[key], f"{w}: {key}")
    if "at" in p and p["at"] == (p.get("ref") or sc.ground):
        raise ProjectError(f"{w}: at and ref are the same anchor")
    for key in ("through", "part", "pin", "field"):
        if p.get(key) is not None:
            need_text(p[key], f"{w}: {key}")
    if k == "sim.ac_gain":
        if p["unit"] not in ("dB", "V/V"):
            raise ProjectError(f"{w}: unit must be dB or V/V")
        s = sc.source(p["input"]) if isinstance(p["input"], str) else None
        if s is None or not s.ac or s.kind != "V":
            raise ProjectError(f"{w}: input must be the scenario's voltage source with an ac value")
        _inside(positive(p["frequency"], f"{w}: frequency", "Hz"), a, f"{w}: frequency")
    if k == "sim.ac_cutoff":
        _inside(positive(p["reference_frequency"], f"{w}: reference_frequency", "Hz"), a, f"{w}: reference_frequency")
        if p["direction"] not in ("low_pass", "high_pass"):
            raise ProjectError(f"{w}: direction must be low_pass or high_pass")
        if p.get("drop") is not None:
            positive(p["drop"], f"{w}: drop", "dB")
        if p.get("min_reference") is not None and not -200 <= parse(p["min_reference"], f"{w}: min_reference", "dB") <= 200:
            raise ProjectError(f"{w}: min_reference is a level from -200 to 200 dB")
    if k == "sim.tran_value":
        _span(parse(p["time"], f"{w}: time", "s"), None, a, f"{w}: time")
    if k in ("sim.tran_bounds", "sim.dc_sweep_bounds") or k in RATING_UNIT:
        lo, hi = p.get("from"), p.get("to")
        if a.type == "op" and (lo is not None or hi is not None):
            raise ProjectError(f"{w}: from / to make no sense for an operating point")
        if a.type != "op":
            u = "s" if a.type == "tran" else {"V": "V", "I": "A"}[sc.source(a.p["source"]).kind]
            x0 = parse(lo, f"{w}: from", u) if lo is not None else _begin(k, a)
            x1 = parse(hi, f"{w}: to", u) if hi is not None else a.p["stop"]
            _span(x0, x1, a, f"{w}: from / to", min(_begin(k, a), a.p["start"]))
    if k in ("sim.settling_time", "sim.overshoot"):
        t0 = parse(p["after"], f"{w}: after", "s")
        t1 = parse(p["until"], f"{w}: until", "s") if p.get("until") is not None else a.p["stop"]
        _span(t0, t1, a, f"{w}: after / until")
        if k == "sim.settling_time":
            if p["final"] != "end":
                parse(p["final"], f"{w}: final", "V")
            _band(p["band"], f"{w}: band")
            positive(p["max"], f"{w}: max", "s")
        else:
            if parse(p["initial"], f"{w}: initial", "V") == parse(p["final"], f"{w}: final", "V"):
                raise ProjectError(f"{w}: initial and final are equal")
            if not (isinstance(p["max"], str) and p["max"].rstrip().endswith("%")) and not isinstance(p["max"], (int, float)):
                raise ProjectError(f"{w}: max is a percentage, written like '5 %'")
            parse(p["max"], f"{w}: max", "%")
    if k in RATING_UNIT:
        _validate_rating(req, w)
        return
    if k == "sim.current" and sc.source(p["through"]) is not None:
        if sc.source(p["through"]).kind != "V" or p.get("pin") is not None:
            raise ProjectError(f"{w}: through must be a voltage source (without pin) or a part")
    if k == "sim.current" and p.get("sign") not in (None, "signed", "magnitude"):
        raise ProjectError(f"{w}: sign must be signed or magnitude")
    if k == "sim.current" and p.get("sign") == "magnitude" and p.get("pin") is not None:
        raise ProjectError(f"{w}: with a pin the current into it is signed; leave the pin out for its magnitude")
    lo, hi = limits(req)
    if k == "sim.current" and not _signed(p) and ((hi is not None and hi < 0) or (lo is not None and lo <= 0 and hi is None)):
        raise ProjectError(f"{w}: the magnitude of a current is never negative; name a pin, or for a source 'sign: signed', to judge its direction")
    if lo is None and hi is None:
        raise ProjectError(f"{w}: needs min or max")
    if lo is not None and hi is not None and lo > hi:
        raise ProjectError(f"{w}: min is above max")
    if k in ("sim.ac_cutoff",) and any(x is not None and x <= 0 for x in (lo, hi)):
        raise ProjectError(f"{w}: limits must be positive frequencies")
    if k == "sim.ac_gain" and p["unit"] == "V/V" and any(x is not None and x < 0 for x in (lo, hi)):
        raise ProjectError(f"{w}: a gain magnitude is not negative")


def _signed(p: dict) -> bool:
    return p.get("pin") is not None or p.get("sign") == "signed"


def _validate_rating(req: Requirement, w: str) -> None:
    p = req.params
    if p.get("reverse_max") is not None:
        positive(p["reverse_max"], f"{w}: reverse_max", "V", zero=True)
    pins = p.get("pins")
    if pins is not None and (not isinstance(pins, list) or len(pins) != 2 or pins[0] == pins[1] or not all(isinstance(x, str) and x for x in pins)):
        raise ProjectError(f"{w}: pins must be two different pin numbers")
    if p.get("rating_from") is not None:
        if p["rating_from"] != "field":
            raise ProjectError(f"{w}: rating_from must be field")
        if p.get("basis") is not None:
            raise ProjectError(f"{w}: basis does not go with rating_from")
        if (p.get("factor") is None) == (p.get("derating") is None):
            raise ProjectError(f"{w}: rating_from needs exactly one of factor and derating")
        _rating_scale(p, w)
    else:
        if p.get("basis") not in BASES:
            raise ProjectError(f"{w}: basis must be {', '.join(BASES)}")
        for key in ("field", "factor", "derating"):
            if p.get(key) is not None:
                raise ProjectError(f"{w}: {key} only goes with rating_from: field")


def _rating_scale(p: dict, w: str) -> float:
    """The fraction of the rating that may be used."""
    if p.get("factor") is not None:
        f = parse(p["factor"], f"{w}: factor")
        if not 1 <= f <= 1000 or (isinstance(p["factor"], str) and p["factor"].rstrip().endswith("%")):
            raise ProjectError(f"{w}: factor must be a number from 1 to 1000")
        return 1 / f
    return percent(p["derating"], f"{w}: derating")


def percent(v, w: str) -> float:
    if not isinstance(v, str) or not v.rstrip().endswith("%"):
        raise ProjectError(f"{w}: expected a percentage, written like '80 %'")
    x = parse(v, w, "%")
    if not 0 < x <= 100:
        raise ProjectError(f"{w}: must be above 0 and at most 100 %")
    return x / 100


def _band(v, w: str) -> tuple:
    """('%', fraction) or ('V', volts)."""
    if isinstance(v, str) and v.rstrip().endswith("%"):
        x = parse(v, w, "%")
        if not 0 < x < 50:
            raise ProjectError(f"{w}: must be above 0 and below 50 %")
        return "%", x / 100
    return "V", positive(v, w, "V")


def _inside(f, a, w):
    if not a.p["start"] <= f <= a.p["stop"]:
        raise ProjectError(f"{w}: outside the sweep")


def _begin(kind: str, a) -> float:
    """Where a window begins if the requirement does not say: a rating covers a transient from time 0, whatever its 'start' is."""
    return 0.0 if kind in RATING_UNIT and a.type == "tran" else a.p["start"]


def _span(x0, x1, a, w, first=None):
    if not (a.p["start"] if first is None else first) <= x0 <= a.p["stop"] or (x1 is not None and not x0 < x1 <= a.p["stop"]):
        raise ProjectError(f"{w}: must lie inside the simulated span, in order")


def read_scenarios(intent) -> tuple:
    """(name -> Scenario, problems)."""
    out, bad = {}, []
    for n, raw in intent.scenarios.items():
        try:
            out[n] = parse_scenario(n, raw)
        except LoadError as e:
            bad.append(str(e))
    return out, bad


# ---- connectivity that decides a requirement before anything is simulated

def _ref(req: Requirement, deck: Deck) -> str:
    return req.params.get("ref") or deck.scenario.ground


def precheck(req: Requirement, deck: Deck):
    """(Verdict, reason) when the actual connectivity alone answers the requirement, otherwise None."""
    p = req.params
    if "at" in p:
        try:
            a, b = deck.node(p["at"]), deck.node(_ref(req, deck))
        except AnchorError as e:
            return Verdict.NOT_VERIFIED, str(e)
        if a == b:
            return _zero(req, f"{p['at']} and {_ref(req, deck)} are the same net ({deck.labels.get(a, a)}) in the actual design")
        for anc, n in ((p["at"], a), (_ref(req, deck), b)):
            if not deck.used(n):
                return Verdict.INDETERMINATE, f"nothing in the simulated circuit is connected to {anc}"
            if n != "0" and not deck.blocked and not any(n in e.nodes for e in deck.elements if not e.external):
                return Verdict.INDETERMINATE, f"no simulated part of the design is connected to {anc}; the scenario itself sets this value"
        if deck.blocked:
            return None
        if a in _held_together(deck, b):
            return Verdict.INDETERMINATE, f"a source of the scenario holds {p['at']} against {_ref(req, deck)}; the scenario itself sets this value"
        if not any(_driven(deck, n) for n in (a, b) if n != "0"):
            if deck.scenario.initial or any(e.external and e.letter == "I" for e in deck.elements if e.ref not in deck.sources):
                return Verdict.INDETERMINATE, f"no source reaches {p['at']} through the design; a load or an initial condition of the scenario sets this value"
            return _zero(req, f"no source reaches {p['at']} through the design")
    ref = p.get("part") or (p.get("through") if deck.scenario.source(p.get("through") or "") is None else None)
    if req.kind == "sim.current" and ref is None and any(r == p["through"] for r, _ in deck.raw):
        return Verdict.NOT_VERIFIED, f"{p['through']} is both a source and a part of the design"
    if ref is not None:
        if ref in deck.dnp:
            return Verdict.NOT_VERIFIED, f"{ref} is marked do-not-populate in the actual design"
        if ref not in deck.parts and not any(r == ref for r, _ in deck.unbound):
            return Verdict.NOT_VERIFIED, f"{ref} is not a part of the simulated design"
        if ref in deck.parts and not (req.kind == "rating.voltage" and p.get("pins")):
            t = deck.terminals.get(ref)
            if not t:
                return Verdict.NOT_VERIFIED, f"{ref} has no simulated terminals (open or shorted in the model bindings)"
            if len(t) != 2 and not p.get("pin") and req.kind in ("sim.current", "rating.current", "rating.voltage"):
                need = "pins" if req.kind == "rating.voltage" else "pin"
                return Verdict.NOT_VERIFIED, f"{ref} has {len(t)} terminals; the requirement must name {need}"
            if p.get("pin") and p["pin"] not in t:
                return Verdict.NOT_VERIFIED, f"{ref} has no simulated pin {p['pin']}"
        bad = _trivial(req, deck, ref)
        if bad:
            lo = None if req.kind in RATING_UNIT else limits(req)[0]
            if "same net" in bad and lo is not None and lo > 0 and req.kind in ("sim.current", "sim.power"):
                return Verdict.FAIL, f"{bad}, so the value is exactly 0, below the minimum"
            return Verdict.INDETERMINATE, f"{bad}, so the limit would be met only trivially"
    return None


def _zero(req: Requirement, where: str) -> tuple:
    """The verdict on a signal that is 0 because of the connectivity: a failure if 0 is outside the limits, never a pass."""
    if req.kind in ("sim.settling_time", "sim.overshoot", "sim.ac_cutoff"):
        return Verdict.INDETERMINATE, f"{where}, so there is no signal to measure"
    lo, hi = limits(req)
    if req.kind == "sim.ac_gain" and req.params["unit"] == "dB":
        return (Verdict.FAIL, f"{where}, so the gain is zero, below the minimum {req.params['min']}") if lo is not None else \
            (Verdict.INDETERMINATE, f"{where}, so the limit is met only trivially")
    if (lo is not None and lo > 0) or (hi is not None and hi < 0):
        return Verdict.FAIL, f"{where}, so the value is exactly 0, outside the limits"
    return Verdict.INDETERMINATE, f"{where}, so the limits are met only trivially"


def _trivial(req: Requirement, deck: Deck, ref: str) -> str:
    """Why the stress on a part is zero by connectivity alone: shorted by the design, or with a pin on no net."""
    t = req.params.get("pins") or deck.terminals.get(ref) or []
    watch = [req.params["pin"]] if req.params.get("pin") else t if len(t) == 2 else []
    for pin in watch:
        if (ref, pin) not in deck.raw or deck.raw[(ref, pin)] in deck.isolated:
            return f"{ref}.{pin} is not connected to anything in the actual design"
    if len(t) == 2 and deck.pins.get((ref, t[0])) == deck.pins.get((ref, t[1])) and deck.pins.get((ref, t[0])) is not None:
        return f"both pins of {ref} are on the same net ({deck.labels.get(deck.pins[(ref, t[0])], '?')}) in the actual design"
    nodes = [deck.pins[(ref, x)] for x in watch if (ref, x) in deck.pins] + ([deck.pins[(ref, x)] for x in t if (ref, x) in deck.pins] if len(t) == 2 else [])
    for n in nodes:
        if n != "0" and not any(n in e.nodes for e in deck.elements if not _own(deck, e, ref)):
            return f"{ref} is connected to net {deck.labels.get(n, n)}, and nothing else in the simulated circuit is"
    if req.kind == "sim.current":
        for n in nodes:
            rest = [e for e in deck.elements if n in e.nodes and not _own(deck, e, ref)]
            if n != "0" and rest and all(e.external and e.letter == "I" for e in rest):
                return f"the current of {ref} is that of {rest[0].ref}, which the scenario states"
    if nodes and not any(_driven(deck, n, ref) for n in nodes if n != "0"):
        return f"nothing that could drive {ref} is connected to it through the design"
    return ""


def _own(deck: Deck, e, ref: str) -> bool:
    """Whether a deck element belongs to the part (its element or an ammeter at one of its pins)."""
    return not e.external and (e.ref == ref or any(a is e for (r, _), a in deck.ammeters.items() if r == ref))


def _held_together(deck: Deck, node: str) -> set:
    """The nodes whose voltage against ``node`` the scenario's voltage sources state directly."""
    out, todo = {node}, [node]
    while todo:
        n = todo.pop()
        for e in deck.elements:
            if e.external and e.letter == "V" and n in e.nodes:
                new = set(e.nodes) - out
                out |= new
                todo += new
    return out


def _driven(deck: Deck, node: str, skip: str | None = None) -> bool:
    """Whether a source of the scenario, or a model, reaches the node through the design without passing through ground. At an
    operating point capacitors do not count. ``skip``: a part that does not count as a path."""
    dc = deck.scenario.analysis.type in ("op", "dc")
    out, todo = {node}, [node]
    while todo:
        n = todo.pop()
        for e in deck.elements:
            if n not in e.nodes or (skip is not None and _own(deck, e, skip) and e.letter != "V"):
                continue
            if e.external:
                if e.ref in deck.sources and e is deck.sources[e.ref]:
                    return True
                continue
            if e.letter == "X":
                return True
            if e.letter != "C" or not dc:
                new = set(e.nodes) - out - {"0"}
                out |= new
                todo += new
    return False


# ---- signals

def _volts(plot: Plot, node: str):
    if node == "0":
        n = len(next(iter(plot.data.values())))
        return [0.0] * n
    return plot.data[f"v({node})"]


def signal(req: Requirement, deck: Deck, plot: Plot) -> list:
    a, b = _volts(plot, deck.node(req.params["at"])), _volts(plot, deck.node(_ref(req, deck)))
    return [x - y for x, y in zip(a, b)]


def _amps(plot: Plot, e) -> list:
    return plot.data[f"i({e.name})"]


def _part_current(deck: Deck, plot: Plot, ref: str, pin: str | None) -> list:
    pin = pin or min(deck.terminals[ref])
    e = deck.ammeters.get((ref, pin))
    if e is None:
        raise Unmeasurable(f"the current of {ref}.{pin} was not recorded", Verdict.NOT_VERIFIED)
    return _amps(plot, e)


def _part_power(deck: Deck, plot: Plot, ref: str) -> list:
    total = None
    for pin in deck.terminals[ref]:
        v, i = _volts(plot, deck.pins[(ref, pin)]), _part_current(deck, plot, ref, pin)
        here = [x * y for x, y in zip(v, i)]
        total = here if total is None else [a + b for a, b in zip(total, here)]
    return total


def stress(req: Requirement, deck: Deck, plot: Plot) -> list:
    p = req.params
    if req.kind == "rating.voltage":
        pins = p.get("pins") or deck.terminals[p["part"]]
        nodes = []
        for pin in pins:
            if (p["part"], pin) not in deck.pins:
                raise Unmeasurable(f"{p['part']} has no pin {pin} on any net", Verdict.NOT_VERIFIED)
            n = deck.pins[(p["part"], pin)]
            if not deck.used(n):
                raise Unmeasurable(f"nothing in the simulated circuit is connected to {p['part']}.{pin}")
            nodes.append(n)
        return [a - b for a, b in zip(_volts(plot, nodes[0]), _volts(plot, nodes[1]))]
    if req.kind in ("rating.current", "sim.current"):
        return _part_current(deck, plot, p.get("part") or p["through"], p.get("pin"))
    return _part_power(deck, plot, p["part"])


def _lerp(x, xs, ys):
    """Linear interpolation; x must be inside xs (validated), the ends are forgiven a rounding error."""
    if x <= xs[0]:
        if xs[0] - x > 1e-6 * max(abs(xs[0]), abs(xs[-1])):
            raise Unmeasurable(f"the result starts at {xs[0]:g}, after {x:g}")
        return ys[0]
    if x >= xs[-1]:
        if x - xs[-1] > 1e-6 * max(abs(xs[0]), abs(xs[-1])):
            raise Unmeasurable(f"the result ends at {xs[-1]:g}, before {x:g}")
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if xs[mid] <= x else (lo, mid)
    return ys[lo] + (ys[hi] - ys[lo]) * (x - xs[lo]) / (xs[hi] - xs[lo])


def _window(xs, ys, x0, x1):
    return ([x0] + [x for x in xs if x0 < x < x1] + [x1],
            [_lerp(x0, xs, ys)] + [y for x, y in zip(xs, ys) if x0 < x < x1] + [_lerp(x1, xs, ys)])


def _db(z) -> float:
    return 20 * math.log10(max(abs(z), 1e-20))


def measure(req: Requirement, sim: Sim, plot: Plot | None = None) -> Measured:
    """Measure one requirement on an accepted simulation (the fine run, unless another plot of it is given). Pure.
    Raises ``Unmeasurable`` when the result does not contain the quantity."""
    deck, plot = sim.deck, plot or sim.plot
    p, k, u = req.params, req.kind, unit_of(req)
    a = deck.scenario.analysis
    w = f"requirement {req.id}"
    if k in RATING_UNIT:
        y = stress(req, deck, plot)
        if a.type != "op":
            xs, y = _window(plot.scale, y, *_range(p, a, w, deck, _begin(k, a)))
        top = max(abs(v) for v in y)
        back = _reverse(req, deck, y)
        if back is not None:
            return back
        bend = SAFETY * _bend(xs, [abs(v) for v in y], max) if a.type == "tran" else 0.0
        return Measured(top, top, u, "largest magnitude" + ("" if a.type == "op" else f" over {len(y)} points"), bend)
    if k == "sim.voltage":
        v = signal(req, deck, plot)[0]
        return Measured(v, v, u, f"{deck.labels.get(deck.node(p['at']), p['at'])} against {deck.labels.get(deck.node(_ref(req, deck)), 'ground')}")
    if k == "sim.current":
        src = deck.sources.get(p["through"])
        v = -_amps(plot, src)[0] if src else _part_current(deck, plot, p["through"], p.get("pin"))[0]
        what = "delivered by the source" if src else f"into {p['through']}.{p.get('pin') or min(deck.terminals[p['through']])}"
        if not _signed(p):
            return Measured(abs(v), abs(v), u, f"magnitude; {what}: {show(v, 'A')}")
        return Measured(v, v, u, what)
    if k == "sim.power":
        v = _part_power(deck, plot, p["part"])[0]
        return Measured(v, v, u, "power taken in by the part")
    y = signal(req, deck, plot)
    if k == "sim.ac_gain":
        s = deck.scenario.source(p["input"])
        f = parse(p["frequency"], w, "Hz")
        spot = sim.spots.get(f)
        if spot is None:
            raise Unmeasurable(f"the response at {show(f, 'Hz')} was not simulated", Verdict.NOT_VERIFIED)
        db = _db(signal(req, deck, spot[0 if plot is sim.coarse else 1])[0] / s.ac)      # no interpolation: a resonance may lie between points
        v = db if p["unit"] == "dB" else 10 ** (db / 20)
        return Measured(v, v, u, f"at {show(f, 'Hz')}", marks=[{"type": "level", "x": f, "y": _db(1) + db + _db(s.ac)}])
    if k == "sim.ac_cutoff":
        return _cutoff(req, plot, y, deck.scenario.ac_source().ac)
    if k == "sim.tran_value":
        t = parse(p["time"], w, "s")
        v = _lerp(t, plot.scale, y)
        return Measured(v, v, u, f"at {show(t, 's')}", SAFETY * _local_error(req, sim, t), marks=[{"type": "time", "x": t}])
    if k in ("sim.tran_bounds", "sim.dc_sweep_bounds"):
        x0, x1 = _range(p, a, w, deck)
        xs, ys = _window(plot.scale, y, x0, x1)
        bend = max(_bend(xs, ys, min), _bend(xs, ys, max)) if a.type == "tran" else 0.0
        return Measured(min(ys), max(ys), u, f"over {show(x0)} to {show(x1)}", SAFETY * bend, marks=[{"type": "band", "x0": x0, "x1": x1}])
    if k == "sim.settling_time":
        return _settling(req, plot, y, a, sim)
    return _overshoot(req, plot, y, a)


def _local_error(req: Requirement, sim: Sim, t: float) -> float:
    """Numerical error of a transient near ``t``: the largest difference of the two runs within two steps on either side (at
    ``t`` alone they can agree by chance), or what a curve through three points would add to a straight line between two."""
    xs, ys = sim.plot.scale, signal(req, sim.deck, sim.plot)
    cs, cy = sim.coarse.scale, signal(req, sim.deck, sim.coarse)
    h = 2 * sim.deck.scenario.analysis.p["step"]
    i0, i1 = bisect.bisect_left(xs, t - h), bisect.bisect_right(xs, t + h)
    diff = max([abs(_lerp(t, xs, ys) - _lerp(t, cs, cy))] + [abs(ys[i] - _lerp(xs[i], cs, cy)) for i in range(i0, i1) if cs[0] <= xs[i] <= cs[-1]])
    i = min(max(bisect.bisect_left(xs, t), 1), len(xs) - 1)
    bends = [abs((t - xs[i - 1]) * (t - xs[i]) * _second(xs, ys, j)) for j in (i - 1, i) if 1 <= j <= len(xs) - 2]
    return max([diff, *bends])


def _second(xs, ys, j) -> float:
    """Second divided difference around point ``j``."""
    a, b, c = xs[j - 1:j + 2]
    return ((ys[j + 1] - ys[j]) / (c - b) - (ys[j] - ys[j - 1]) / (b - a)) / (c - a)


def _bend(xs, ys, pick) -> float:
    """How far the true extremum can lie beyond the largest or smallest sample, from a parabola through it and its neighbours."""
    i = pick(range(len(ys)), key=ys.__getitem__)
    if not 1 <= i <= len(xs) - 2 or not xs[i - 1] < xs[i] < xs[i + 1]:
        return 0.0
    q = _second(xs, ys, i)
    slope = (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1]) + q * (xs[i] - xs[i - 1])
    return min(abs(slope * slope / (4 * q)), abs(ys[i] - ys[i - 1]), abs(ys[i + 1] - ys[i])) if q else 0.0


def _reverse(req: Requirement, deck: Deck, y) -> Measured | None:
    """The verdict on the reverse voltage of a polarised capacitor (pin 1 positive, as in KiCad's symbols), if it decides."""
    p = req.params
    if req.kind != "rating.voltage" or (p["part"] not in deck.polarised and p["part"] not in deck.unknown_polarity and p.get("reverse_max") is None):
        return None
    pins = [str(x) for x in p.get("pins") or deck.terminals[p["part"]]]
    if sorted(pins) != ["1", "2"]:
        raise Unmeasurable(f"the reverse voltage of {p['part']} is judged between pins 1 and 2, not {' and '.join(pins)}")
    limit = parse(p["reverse_max"], f"requirement {req.id}: reverse_max", "V") if p.get("reverse_max") is not None else REVERSE_MAX
    back = max(-v for v in y) if pins == ["1", "2"] else max(y)
    if abs(back - limit) <= 1e-3 * max(1e-3, limit):
        raise Unmeasurable(f"the reverse voltage of {p['part']} is {show(back, 'V')}, too close to the {show(limit, 'V')} allowed to decide")
    if back < limit:
        return None
    if p["part"] in deck.unknown_polarity and p.get("reverse_max") is None:
        raise Unmeasurable(f"{p['part']} has {show(back, 'V')} with pin 2 above pin 1, and its symbol does not say whether it is polarised; state reverse_max")
    return Measured(back, back, "V", f"{p['part']} has {show(back, 'V')} in reverse (pin 2 above pin 1), at most {show(limit, 'V')} is allowed", decided=Verdict.FAIL)


def _range(p, a, w, deck, begin=None, unit=None) -> tuple:
    u = unit or ("s" if a.type == "tran" else {"V": "V", "I": "A"}[deck.scenario.source(a.p["source"]).kind])
    return (parse(p["from"], w, u) if p.get("from") is not None else a.p["start"] if begin is None else begin,
            parse(p["to"], w, u) if p.get("to") is not None else a.p["stop"])


def _cutoff(req: Requirement, plot: Plot, y, drive: float) -> Measured:
    """The frequency at which the response has fallen by ``drop`` below its level at the reference frequency. The reference
    must be a pass band: at least ``min_reference`` (-60 dB unless stated) relative to the source, and flat within 0.5 dB over
    an octave, on the side away from the cutoff if the sweep covers it (otherwise towards the cutoff). A response that already
    falls there has its true cutoff before the one computed, so only a violation of the limit on that side still counts."""
    p, w = req.params, f"requirement {req.id}"
    fr = parse(p["reference_frequency"], w, "Hz")
    for f0, f1, a, b in zip(plot.scale, plot.scale[1:], y, y[1:]):
        # a resonance or notch between two points leaves a phase jump behind
        if (f1 > fr if p["direction"] == "low_pass" else f0 < fr) and min(abs(a), abs(b)) > 1e-12 and abs(cmath.phase(b / a)) > MAX_PHASE_STEP:
            raise TooCoarse(f"between {show(f0, 'Hz')} and {show(f1, 'Hz')} the response changes too fast for this sweep (phase step "
                            f"{math.degrees(abs(cmath.phase(b / a))):.0f} deg); use more points per decade")
    drop = parse(p["drop"], w, "dB") if p.get("drop") is not None else 3.0103
    x, m = [math.log(f) for f in plot.scale], [_db(v) for v in y]
    if max(m) <= -390:
        raise Unmeasurable("the response is zero at every frequency: nothing reaches the probe")
    base = _lerp(math.log(fr), x, m)
    low = parse(p["min_reference"], w, "dB") if p.get("min_reference") is not None else MIN_REFERENCE
    if base - _db(drive) < low:
        raise Unmeasurable(f"the response at the reference frequency is {base - _db(drive):.1f} dB relative to the source, below {low:g} dB "
                           "(min_reference): nothing meaningful reaches the probe there")
    away = p["direction"] == "high_pass"
    ends = [e for e in (((fr, 2 * fr), (fr / 2, fr)) if away else ((fr / 2, fr), (fr, 2 * fr))) if plot.scale[0] <= e[0] * (1 + 1e-9) and e[1] <= plot.scale[-1] * (1 + 1e-9)]
    if not ends:
        raise Unmeasurable("the sweep does not cover an octave at the reference frequency, so it is not known whether it is a pass band")
    octave = _window(x, m, max(math.log(ends[0][0]), x[0]), min(math.log(ends[0][1]), x[-1]))[1]
    sloped = None
    if max(octave) - min(octave) > FLAT:
        sloped = Unmeasurable(f"the response varies by {max(octave) - min(octave):.2f} dB between {show(ends[0][0], 'Hz')} and {show(ends[0][1], 'Hz')}, "
                           "so the reference frequency is not in a flat pass band")
    level = base - drop
    if p["direction"] == "high_pass":
        x, m = [-v for v in reversed(x)], list(reversed(m))
        start = -math.log(fr)
    else:
        start = math.log(fr)
    xs = [start] + [v for v in x if v > start]
    ms = [base] + [v for t, v in zip(x, m) if t > start]
    hits = [i for i in range(1, len(xs)) if (ms[i - 1] >= level) != (ms[i] >= level)]
    if sloped and (not hits or (octave[0] < octave[-1]) != away):
        raise sloped
    if not hits:
        raise Unmeasurable(f"the response does not fall by {drop:g} dB between {show(fr, 'Hz')} and the end of the sweep "
                           f"({show(plot.scale[-1] if p['direction'] == 'low_pass' else plot.scale[0], 'Hz')})")
    if len(hits) > 1:
        raise Unmeasurable(f"the response crosses the {drop:g} dB level {len(hits)} times, so there is no single cutoff frequency")
    i = hits[0]
    f = math.exp(abs_x(xs[i - 1] + (xs[i] - xs[i - 1]) * (ms[i - 1] - level) / (ms[i - 1] - ms[i]), p["direction"]))
    if sloped:
        # already falling towards the cutoff at the reference: the pass band level is higher, so the true cutoff lies before f
        limit = limits(req)[1 if away else 0]
        if limit is None or (f > limit * (1 - 1e-3) if not away else f < limit * (1 + 1e-3)):
            raise sloped
    return Measured(f, f, "Hz", f"{drop:g} dB below the response at {show(fr, 'Hz')}", marks=[{"type": "time", "x": f}, {"type": "level", "y": level}])


def abs_x(x: float, direction: str) -> float:
    return -x if direction == "high_pass" else x


def _moves(xs, ys, t0, t1) -> float:
    """How far the signal moves in the last tenth of the window."""
    tail = [v for t, v in zip(xs, ys) if t >= t1 - (t1 - t0) / 10] + [_lerp(t1 - (t1 - t0) / 10, xs, ys)]
    return max(tail) - min(tail)


def _settling(req: Requirement, plot: Plot, y, a, sim: Sim) -> Measured:
    p, w = req.params, f"requirement {req.id}"
    t0, t1, limit = parse(p["after"], w, "s"), parse(p["until"], w, "s"), parse(p["max"], w, "s")
    xs, ys = _window(plot.scale, y, t0, t1)
    end = p["final"] == "end"
    final = ys[-1] if end else parse(p["final"], w, "V")
    kind, b = _band(p["band"], w)
    band = b * abs(final - ys[0]) if kind == "%" else b
    if band < 1e-9:
        raise Unmeasurable("the signal does not change after the stated time, so a band in percent of the change is meaningless")
    if abs(ys[0] - final) <= band:
        raise Unmeasurable(f"the signal is already within the band at {show(t0, 's')} ({show(ys[0], 'V')}): no transition was observed")
    if end:
        if _moves(xs, ys, t0, t1) > PLATEAU * band:
            raise Unmeasurable(f"the signal still moves by {show(_moves(xs, ys, t0, t1), 'V')} in the last tenth of the window, so its end "
                               "value is not a final value")
        rest = sim.rests.get(t1)
        if rest is None:
            raise Unmeasurable("the point at which the circuit would come to rest could not be computed, so the end value is not known to be final")
        rest = signal(req, sim.deck, rest)[0]
        if abs(rest - final) > PLATEAU * band:
            raise Unmeasurable(f"at the end of the window the signal is at {show(final, 'V')}, but it would come to rest at {show(rest, 'V')}: not a final value")
    marks = [{"type": "band", "y0": final - band, "y1": final + band, "x0": t0, "x1": t1}]
    floor = 0.05 * a.p["step"]
    i = next(i for i in range(len(ys) - 1, -1, -1) if abs(ys[i] - final) > band)
    if i == len(ys) - 1:
        if abs(ys[i] - final) - band < REL_FLOOR * max(1.0, abs(final)):
            raise Unmeasurable("at the end of the window the signal is on the edge of the band")
        if t1 - t0 < limit:
            raise Unmeasurable(f"the signal is not within the band at the end of the window, which is shorter than the limit ({show(t1 - t0, 's')})")
        return Measured(t1 - t0, t1 - t0, "s", f"not within the band at the end of the window (at {show(ys[-1], 'V')}, final {show(final, 'V')})",
                        floor, Verdict.FAIL, marks)
    if _moves(xs, ys, t0, t1) > band:
        raise Unmeasurable(f"the signal still moves by {show(_moves(xs, ys, t0, t1), 'V')} in the last tenth of the window, so it is not known to stay in the band")
    edge = final + math.copysign(band, ys[i] - final)
    t = xs[i] + (xs[i + 1] - xs[i]) * (edge - ys[i]) / (ys[i + 1] - ys[i]) - t0
    marks.append({"type": "time", "x": t0 + t})
    return Measured(t, t, "s", f"to within {show(band, 'V')} of {show(final, 'V')}, until {show(t1, 's')}", floor, None, marks)


def _overshoot(req: Requirement, plot: Plot, y, a) -> Measured:
    p, w = req.params, f"requirement {req.id}"
    t0 = parse(p["after"], w, "s")
    t1 = parse(p["until"], w, "s") if p.get("until") is not None else a.p["stop"]
    v0, v1 = parse(p["initial"], w, "V"), parse(p["final"], w, "V")
    xs, ys = _window(plot.scale, y, t0, t1)
    floor = SAFETY * 100 * _bend(xs, ys, max if v1 > v0 else min) / abs(v1 - v0)
    if abs(ys[0] - v0) > 0.1 * abs(v1 - v0):
        raise Unmeasurable(f"the signal is at {show(ys[0], 'V')} at {show(t0, 's')}, not near the stated initial value {show(v0, 'V')}")
    done = max((v - v0) / (v1 - v0) for v in ys)
    if done < 0.9:
        raise Unmeasurable(f"the signal covers only {100 * max(done, 0):.1f} % of the stated step, so overshoot says nothing")
    if abs(ys[-1] - v1) > NEAR_END * abs(v1 - v0):
        raise Unmeasurable(f"the signal ends at {show(ys[-1], 'V')}, not near the stated final value {show(v1, 'V')}, so overshoot of that value says nothing")
    if _moves(xs, ys, t0, t1) > 2 * NEAR_END * abs(v1 - v0):
        raise Unmeasurable(f"the signal still moves by {show(_moves(xs, ys, t0, t1), 'V')} in the last tenth of the window, so its peak may lie after it")
    # beyond the value the signal settles at, of the step it makes: a settled value off 'final' (a gain error, a part at the end of its
    # tolerance) is no overshoot, and a response that only rises has none
    end = ys[-1]
    peak = max(ys) if v1 > v0 else min(ys)
    pct = (peak - end) / (end - ys[0]) * 100
    return Measured(pct, pct, "%", f"peak beyond the value the signal settles at, {show(end, 'V')}, relative to its step from {show(ys[0], 'V')}", floor,
                    marks=[{"type": "level", "y": end}, {"type": "band", "x0": t0, "x1": t1}])


# ---- limits for ratings

class RatingError(LoadError):
    def __init__(self, text: str, unbound: bool = False):
        super().__init__(text)
        self.unbound = unbound


def rating_limit(req: Requirement, project, design) -> tuple:
    """(largest allowed stress, how it was obtained). Raises RatingError when there is nothing to compare with."""
    p, key, u = req.params, RATING_KEY[req.kind], RATING_UNIT[req.kind]
    part = design.parts.get(p["part"])
    if part is None:
        raise RatingError(f"{p['part']} is not in the actual design")
    if p.get("rating_from") == "field":
        name = p.get("field") or key.capitalize()
        got = part_fields(part).get(name, set())
        if len(got) != 1:
            raise RatingError(f"{part.ref} has {'no' if not got else 'conflicting'} {name} field in the actual design")
        text = next(iter(got))
        try:
            rated = parse(text, f"{part.ref} field {name}", u)
        except QuantityError as e:
            raise RatingError(str(e)) from None
        if not text.rstrip().endswith(u) or rated <= 0:
            raise RatingError(f"{part.ref}: the {name} field {short_repr(text)} is not a rating with the unit {u}")
        scale = _rating_scale(p, f"requirement {req.id}")
        return rated * scale, f"{scale * 100:.4g} % of {text} ({name} field of the actual part)"
    try:
        hit = lookup(project.intent.components, part.ref, "component entry")
    except LoadError as e:
        raise RatingError(str(e)) from None
    if hit is None:
        raise RatingError(f"there is no component data for {part.ref}")
    w = f"component {hit[0]}"
    try:
        d = need_map(hit[1], w)
        bad = identity_problems(parse_expect(d, w), part)
        if bad:
            raise RatingError(f"{w} was written for a different part: {'; '.join(bad)}", unbound=True)
        if d.get("source") in (None, ""):
            raise RatingError(f"{w} names no source for its ratings")
        need_text(d["source"], f"{w}: source")
        if d.get(key) is None:
            raise RatingError(f"{w} has no {key} rating")
        r = need_keys(need_map(d[key], f"{w}: {key}"), f"{w}: {key}", ("absolute_maximum", "recommended", "derating"))
        if p["basis"] == "derated":
            if r.get("absolute_maximum") is None or r.get("derating") is None:
                raise RatingError(f"{w}: {key}: the derated basis needs absolute_maximum and derating")
            v = positive(r["absolute_maximum"], f"{w}: {key}", u) * percent(r["derating"], f"{w}: {key} derating")
            return v, f"{r['derating']} of the absolute maximum {r['absolute_maximum']} ({d['source']})"
        if r.get(p["basis"]) is None:
            raise RatingError(f"{w}: {key} has no {p['basis']}")
        return positive(r[p["basis"]], f"{w}: {key}", u), f"{p['basis']} {r[p['basis']]} ({d['source']})"
    except RatingError:
        raise
    except LoadError as e:
        raise RatingError(str(e)) from None


COMPONENT_KEYS = (*EXPECT, "source", "text", "voltage", "power", "current")


def validate_component(key: str, raw) -> list:
    """Problems in one entry of the components section, as far as ratings are concerned."""
    try:
        d = need_map(raw, f"component {key}")
        for k, u in (("voltage", "V"), ("power", "W"), ("current", "A")):
            if d.get(k) is None:
                continue
            w = f"component {key}: {k}"
            r = need_keys(need_map(d[k], w), w, ("absolute_maximum", "recommended", "derating"))
            for x in ("absolute_maximum", "recommended"):
                if r.get(x) is not None:
                    positive(r[x], f"{w}: {x}", u)
            if r.get("derating") is not None:
                percent(r["derating"], f"{w}: derating")
        if any(d.get(k) is not None for k in ("voltage", "power", "current")):
            need_keys(d, f"component {key}", COMPONENT_KEYS)
            parse_expect(d, f"component {key}")
    except LoadError as e:
        return [str(e)]
    return []


def _implausible(sim: Sim) -> list:
    """A node at rest far beyond everything the scenario supplies: an amplifier model without limits that has run away, whose
    small-signal answer is then no more than arithmetic. Needs no knowledge of pins; a current source can make any voltage."""
    sources = [e for e in sim.deck.elements if e.external and e.letter in "VI"]
    if any(e.letter == "I" and e.value for e in sources) or not _plots(sim) or _plots(sim)[0] is not sim.op:
        return []                 # a transient whose start the scenario states does not start from the operating point
    most = BEYOND * sum(abs(e.value or 0.0) for e in sources) + BATTERY
    stated = {sim.deck.pins.get((r, p)) for r, x, y, *_ in sim.deck.ranges for p in (x, y)}
    out = []
    for e in sim.deck.elements:
        if e.letter == "X":
            for n in dict.fromkeys(e.nodes):
                v = _volts(sim.op, n)[0]
                if n not in stated and abs(v) > most:
                    out.append(f"{e.ref}: {sim.deck.labels.get(n, n)} rests at {show(v, 'V')}, far beyond what the sources of the scenario can give")
    return out


def _plots(sim: Sim) -> list:
    """The results a model's range is judged on: the operating point and the sweep or transient; not the operating point where the
    scenario states the start of a transient (the transient does not start from it)."""
    a = sim.deck.scenario.analysis.type
    return ([] if a == "tran" and sim.deck.scenario.initial else [sim.op]) + ([sim.plot] if a in ("tran", "dc") else [])


def range_violations(sim: Sim) -> list:
    """Stated validity ranges of models that the simulated circuit leaves. The model's answer is then not used."""
    out = []
    plots = _plots(sim)
    for ref, x, y, lo, hi in sim.deck.ranges:
        apart = [p for p in (x, y) if (ref, p) not in sim.deck.raw or sim.deck.raw[(ref, p)] in sim.deck.isolated]
        if apart:
            # a supply pin nobody connected floats to wherever the model's own internals put it, and the model may work on
            out.append(f"{ref}: pin {' and '.join(apart)} is not connected, and its model's validity depends on it")
            continue
        a, b = sim.deck.pins.get((ref, x)), sim.deck.pins.get((ref, y))
        if a is None or b is None or not sim.deck.used(a) or not sim.deck.used(b):
            out.append(f"{ref}: the voltage between pins {x} and {y}, which its model's validity depends on, is not simulated")
            continue
        vs = [p - q for pl in plots for p, q in zip(_volts(pl, a), _volts(pl, b))]
        if min(vs) < lo - 1e-6 or max(vs) > hi + 1e-6:
            out.append(f"{ref}: {show(min(vs), 'V')} to {show(max(vs), 'V')} between pins {x} and {y} is outside the stated range of its model "
                       f"({show(lo, 'V')} to {show(hi, 'V')})")
    out += _implausible(sim)
    return out


def beyond_supply(sim: Sim) -> list:
    """Outputs of models that lie outside their supply at an accepted point. Found once per simulation."""
    if sim.beyond is not None:
        return sim.beyond
    plots = _plots(sim)
    sim.beyond = out = []
    for ref in sorted({r for r, *_ in sim.deck.outputs}):
        pairs = [(x, y) for r, x, y, lo, _ in sim.deck.ranges if r == ref and lo > 0]
        nodes = [sim.deck.pins.get((ref, p)) for pair in pairs for p in pair]
        if any(n is None or not sim.deck.used(n) for n in nodes):
            continue              # reported above
        for _, pin, above, below in (o for o in sim.deck.outputs if o[0] == ref):
            n = sim.deck.pins[(ref, pin)]
            if not sim.deck.used(n):
                continue
            for pl in plots:
                v, rails = _volts(pl, n), [_volts(pl, x) for x in nodes]
                over = max(a - max(r) for a, *r in zip(v, *rails)) if above else 0.0
                under = max(min(r) - a for a, *r in zip(v, *rails)) if below else 0.0
                if max(over, under) > OUTSIDE:
                    out.append(f"{ref}: its output pin {pin} lies {show(max(over, under), 'V')} {'above' if over >= under else 'below'} its supply, "
                               f"which an amplifier cannot do. If this part can (a converter, a charge pump), state a range for pin {pin} in its binding's valid_range")
                    break
    return out


def gaps(req: Requirement, sim: Sim, m: Measured | None) -> list:
    """What this simulation does not establish for this requirement (contract layers 3 and 4), as ``Gap``s. ``m``: the measurement,
    None where there is none. The gaps of the engine itself (a model that assumes the requirement, stability, tolerances) are added
    by it."""
    deck = sim.deck
    out = [contract.model(w, "connect it to what should feed it; if it is meant to be open, state that in the binding (pins: 'open')") for w in deck.unfed]
    out += [contract.model(w.split(". State in its binding")[0], "state in its binding" + w.split(". State in its binding")[1] if ". State in its binding" in w else "")
            for w in deck.unranged]
    for ref, pins, how in deck.unroled:
        out.append(contract.model(f"{ref}: the role of pin {', '.join(pins)} is not known (its symbol gives no pin type other than passive, and its binding "
                                  "states none), so it cannot be established that the model is fed and supplied as the part needs",
                                  f"state the role of every pin in the binding of {ref}: {how} (input, biased_input, output, open_collector, open_emitter, supply, ground, "
                                  "passive or nc)"))
    out += [contract.model(f"a model is used outside its stated range: {w}", "keep the part inside the range its model was made for, or bind a model made for "
                           "this range") for w in range_violations(sim)]
    out += [contract.model(w.split(". If this part can")[0], "if this part can" + w.split(". If this part can")[1] if ". If this part can" in w else "")
            for w in beyond_supply(sim)]
    unseen = unexercised(req, deck)
    if unseen:
        out.append(contract.scenario(unseen, "let the change come earlier in the run, or end the window later, so that it shows the response"))
    p, k, a = req.params, req.kind, deck.scenario.analysis
    ref = p.get("part") or p.get("through")
    if a.type in ("op", "dc"):
        kinds = {e.letter for e in deck.elements if e.ref == ref and not e.external and e.letter in "RCL"} if deck.scenario.source(ref or "") is None else set()
        what = k.split(".")[1]
        if kinds == {"C"} and what in ("current", "power") or kinds == {"L"} and what in ("voltage", "power"):
            out.append(contract.scenario(f"the {what} of {'a capacitor' if kinds == {'C'} else 'an inductor'} is 0 in this analysis ({a.type}) whatever the "
                                         "circuit does", "use a transient scenario"))
        idle = _idle(deck, ref, p) if what in ("current", "power", "voltage", "dc_sweep_bounds") and deck.scenario.source(ref or "") is None else ""
        if idle:
            out.append(contract.scenario(f"{idle}, so what it carries is 0 in this analysis ({a.type}) whatever the circuit does", "use a transient scenario"))
        ends = {deck.node(p["at"]), deck.node(_ref(req, deck))} if "at" in p else set()
        # a net that an inductor of the design ties to ground is 0 V because of the design; the voltage across one is not
        if ends and "0" not in ends and ends <= _by_inductors(deck, min(ends)):
            out.append(contract.scenario(f"the voltage across an inductor is 0 in this analysis ({a.type}) whatever the circuit does", "use a transient scenario"))
    if k in RATING_UNIT and a.type != "tran":
        s = next((s for s in deck.scenario.sources if s.shape), None)
        if s is not None:
            out.append(contract.scenario(f"source {s.name} has a {s.shape[0]}, which this analysis ({a.type}) replaces by its dc value", "judge the rating in the transient"))
    if m is not None and k == "sim.ac_gain" and m.high < (NOTHING_DB if p["unit"] == "dB" else 10 ** (NOTHING_DB / 20)):
        out.append(contract.scenario(f"the response is below {NOTHING_DB:g} dB relative to the source: nothing arrives at {p['at']}",
                                     "check that the input reaches the probe through the design"))
    if m is not None and k == "sim.current" and p["through"] in deck.sources:
        most, flow = max(abs(x) for x in limits(req) if x is not None), max(abs(m.low), abs(m.high))
        if flow < NOTHING * most:
            out.append(contract.scenario(f"practically no current flows; source {p['through']} carries {show(flow, 'A')} against a limit of {show(most, 'A')}, as it "
                                         "would with nothing connected", "check that the source feeds the design"))
    if k == "sim.dc_sweep_bounds" and (p.get("from") is None or p.get("to") is None):
        out.append(contract.scenario("the requirement does not state the range it is about (from and to)", "state from and to"))
    if m is not None and k in ("sim.tran_value", "sim.tran_bounds") and deck.scenario.initial:
        t = parse(p["time"] if k == "sim.tran_value" else p["to"], f"requirement {req.id}", "s")
        held = {deck.node(x): v for x, v in deck.scenario.initial.items()}
        x, y = deck.node(p["at"]), deck.node(_ref(req, deck))
        if t <= 2 * a.p["step"] and {x, y} <= {"0", *held}:
            v0 = held.get(x, 0.0) - held.get(y, 0.0)
            if max(abs(m.low - v0), abs(m.high - v0)) <= 0.01 * max(abs(held.get(x, 0.0)), abs(held.get(y, 0.0)), 1e-3):
                out.append(contract.scenario(f"at the start of the run {p['at']} is where the scenario's initial condition puts it", "judge it later in the run"))
    return out


def no_evidence(req: Requirement, sim: Sim, m: Measured) -> str:
    """Why a value within the limits is no evidence for the requirement ('' if it is). The first of ``gaps``."""
    return next((g.fact for g in gaps(req, sim, m)), "")


def window(req: Requirement, a) -> tuple | None:
    """(start, end) of the part of a transient that a requirement judges as a whole; None for a single time or another analysis."""
    p, w = req.params, f"requirement {req.id}"
    if a.type != "tran":
        return None
    if req.kind in ("sim.settling_time", "sim.overshoot"):
        return parse(p["after"], w, "s"), parse(p["until"], w, "s") if p.get("until") is not None else a.p["stop"]
    if req.kind == "sim.tran_bounds" or req.kind in RATING_UNIT:
        return _range(p, a, w, None, _begin(req.kind, a) if req.kind in RATING_UNIT else None, "s")
    return None


def changes(s, stop: float) -> list:
    """(start, end) of every change of a source of a transient up to ``stop``."""
    kind, v = s.shape or ("", ())
    if kind == "pulse" and v[0] != v[1]:
        lo, hi, td, tr, tf, pw, per = v
        out, t0 = [], td
        while t0 < stop and len(out) < 2000:
            out += [(t0, t0 + tr), (t0 + tr + pw, t0 + tr + pw + tf)]
            if per is None:
                break
            t0 += per
        return out
    if kind == "sine" and v[1]:
        return [(v[3], stop)]
    if kind == "pwl":
        return [(t0, t1) for (t0, x), (t1, y) in zip(v, v[1:]) if x != y]
    return []


def unexercised(req: Requirement, deck: Deck) -> str:
    """Why a window of a transient cannot show the response to a change that the scenario makes in it ('' if it can): every change
    that falls into the window begins in its last tenth, as a step at the very end of a run does, so the window ends before the
    circuit can answer it. Changes before or after the window, and a window in which nothing changes, are what they are: the window
    shows the state they leave. A single time (sim.tran_value) is what it is too: the requirement chose it."""
    sc = deck.scenario
    span = window(req, sc.analysis)
    if span is None or sc.initial:
        return ""
    w0, w1 = span
    late = w1 - (w1 - w0) / 10
    inside = [(name, a, b) for name, a, b in ((s.name, a, b) for s in sc.sources for a, b in changes(s, sc.analysis.p["stop"])) if a < w1 and b > w0]
    if not inside or any(a < late for _, a, _ in inside):
        return ""
    name, t, _ = min(inside, key=lambda x: x[1])
    return (f"the only change of the scenario inside the window ({show(w0, 's')} to {show(w1, 's')}) is that of source {name} at {show(t, 's')}, in the "
            "window's last tenth, so the window ends before the circuit can answer it")


def _idle(deck: Deck, ref: str | None, p: dict) -> str:
    """Why a two-terminal part carries nothing at DC, one element away: it ends at capacitors only, or an inductor is parallel to it.
    The part is the one a requirement names, or that lies between ``at`` and ``ref`` where neither is ground."""
    meters = {e.nodes[1]: e.nodes[0] for e in deck.ammeters.values()}
    parts = {r: {deck.pins[(r, t)] for t in ts} for r, ts in deck.terminals.items() if len(ts) == 2}
    ends = {deck.node(p["at"]), deck.node(p.get("ref") or deck.scenario.ground)} if "at" in p else set()
    for r in [ref] if ref in parts else [r for r, n in parts.items() if n == ends and "0" not in ends]:
        for n in parts[r] - {"0"}:
            rest = [e for e in deck.elements if not any(e is x for x in deck.ammeters.values()) and e.ref != r and n in (meters.get(x, x) for x in e.nodes)]
            if rest and all(e.letter == "C" for e in rest):
                return f"{r} ends at net {deck.labels.get(n, n)}, where only capacitors are connected"
        if len(parts[r]) == 2 and parts[r] <= _by_inductors(deck, min(parts[r]), r):
            return f"an inductor is parallel to {r}"
    return ""


def _by_inductors(deck: Deck, node: str, skip: str | None = None) -> set:
    """The nodes joined to ``node`` by inductors (and ammeters in series with them) alone, other than part ``skip``."""
    out, todo, meters = {node}, [node], list(deck.ammeters.values())
    while todo:
        n = todo.pop()
        for e in deck.elements:
            if n in e.nodes and (e.letter == "L" and e.ref != skip or e in meters):
                new = set(e.nodes) - out
                out |= new
                todo += new
    return out


# ---- verdict

def judge(fine: Measured, coarse: Measured, lo: float | None, hi: float | None) -> tuple:
    """(Verdict, reason, margin or None, uncertainty)."""
    if fine.decided or coarse.decided:
        if fine.decided is coarse.decided:
            return fine.decided, fine.detail, None, 0.0
        return Verdict.INDETERMINATE, "the two numerical runs disagree", None, 0.0
    out, margins, unc = [], [], []
    for value, other, limit, sign, word in ((fine.low, coarse.low, lo, 1, "minimum"), (fine.high, coarse.high, hi, -1, "maximum")):
        if limit is None:
            continue
        diff = abs(value - other)
        u = max(SAFETY * diff, REL_FLOOR * max(abs(value), abs(limit)), ABS_FLOOR.get(fine.unit, 0.0), fine.floor)
        if not (math.isfinite(value) and math.isfinite(u)):
            out.append((Verdict.INDETERMINATE, "the value is not finite"))
            continue
        m = sign * (value - limit)
        margins.append(m)
        unc.append(u)
        text = f"{show(value, fine.unit, 6)}, {word} {show(limit, fine.unit, 6)}"
        if abs(m) <= u:
            out.append((Verdict.INDETERMINATE, f"{text}: too close to decide (numerical uncertainty {show(u, fine.unit, 3)})"))
        else:
            out.append((Verdict.PASS, text) if m > 0 else (Verdict.FAIL, text + " is violated"))
    for v in (Verdict.FAIL, Verdict.INDETERMINATE):
        hit = next((t for x, t in out if x is v), None)
        if hit:
            return v, hit, min(margins, default=None), max(unc, default=0.0)
    return Verdict.PASS, "; ".join(t for _, t in out), min(margins), max(unc)


def unsettled(fine: Measured, coarse: Measured) -> bool:
    """Whether the finer and the other run disagree beyond the floors of ``judge``, so that their difference is the uncertainty."""
    if fine.decided or coarse.decided:
        return fine.decided is not coarse.decided
    diff = max(abs(fine.low - coarse.low), abs(fine.high - coarse.high))
    return SAFETY * diff > max(REL_FLOOR * max(abs(fine.low), abs(fine.high)), ABS_FLOOR.get(fine.unit, 0.0), fine.floor)


def held_diagnosis(sim: Sim, fine: Measured, coarse: Measured) -> list:
    """For a result the two runs leave undecided: a diagnosis of every group of nodes held only through junctions, high-impedance
    model paths or very high resistances (``deck.held_weakly``) whose value the two runs put apart; [] if the runs agree or no such
    node moved. It explains a numerical uncertainty, and the caller attaches it to the result; nothing is decided on it."""
    if not unsettled(fine, coarse):
        return []
    out = []
    for grp in held_weakly(sim.deck):
        runs = _moved(sim, grp["nodes"])
        if runs:
            out.append(_held_by(grp, runs))
    return out


def _moved(sim: Sim, nodes) -> list:
    """{net, fine, coarse, at} of each node that the finer and the other run put apart by more than their tolerances could: at the operating
    point, at the start of a transient (the operating point it starts from), at both ends of a sweep. AC: magnitudes."""
    deck = sim.deck
    kind = deck.scenario.analysis.type
    out = []
    for n in nodes:
        a, b = sim.plot.data.get(f"v({n})"), sim.coarse.data.get(f"v({n})")
        if not a or not b:
            continue
        for i in ([0] if kind in ("op", "tran") else [0, -1]):
            x, y = a[i], b[i]
            if abs(x - y) > 1e-4 * max(abs(x), abs(y)) + (1e-12 if kind == "ac" else 1e-6):
                out.append({"net": deck.labels.get(n, n), "fine": abs(x) if kind == "ac" else x, "coarse": abs(y) if kind == "ac" else y, "at": _where(sim, i)})
                break
    return out


def _where(sim: Sim, i: int) -> str:
    a = sim.deck.scenario.analysis
    if a.type == "op":
        return "at the operating point"
    if a.type == "tran":
        return "at 0 s, the operating point the transient starts from"
    x = sim.plot.scale[i]
    if a.type == "ac":
        return f"at {show(x, 'Hz')} (AC magnitude)"
    src = sim.deck.scenario.source(a.p["source"])
    return f"at {a.p['source']} = {show(x, 'A' if src is not None and src.kind == 'I' else 'V')}"


_VIA = {"junction": "junctions", "a path inside the model that is no low resistance": "model pins without a low-resistance path inside the model"}


def _held_by(grp: dict, runs: list) -> dict:
    """The diagnosis of a group of nodes held only through junctions (and the like), with what the two runs gave there."""
    nets = ", ".join(grp["nets"])
    by: dict = {}
    for h in grp["held_by"]:
        by.setdefault(h["via"], []).append(h.get("pin") or h.get("element"))
    through = " and ".join(f"{', '.join(names)} ({_VIA.get(via, via.replace('a resistance', 'resistances'))})" for via, names in by.items())
    seen = "; ".join(f"{x['net']} is {show(x['fine'], 'V', 4)} in the finer run and {show(x['coarse'], 'V', 4)} in the other, {x['at']}" for x in runs)
    public = {k: v for k, v in grp.items() if k != "nodes"}       # deck node names mean nothing outside the deck
    return {"kind": "held_by_junctions", "class": "design", **public, "runs": runs,
            "missing": f"a resistor, inductor or source path that sets the DC level of {nets}",
            "remedy": f"if {nets} is meant to have a defined DC level, the design lacks a path that sets it (a bias resistor); if the circuit relies on "
                      "leakage there, no simulated verdict can rest on it",
            "template": "",
            "summary": f"{nets} is held only through {through}: no path of resistors below {show(HIGH_OHM, 'ohm')}, inductors or sources joins it to "
                       "ground, so its DC level is set by currents that the models represent only roughly (junction leakage, and the conductance gmin "
                       f"that ngspice adds across every junction and sets differently in the two runs); {seen}"}


def as_measurements(req: Requirement, m: Measured, margin, unc) -> list:
    name = req.kind.split(".")[1]
    if m.low == m.high:
        out = [Measurement(name, m.low, m.unit, req.scenario, m.detail)]
    else:
        out = [Measurement(f"{name} min", m.low, m.unit, req.scenario, m.detail), Measurement(f"{name} max", m.high, m.unit, req.scenario, m.detail)]
    if margin is not None:
        out.append(Measurement("margin", margin, m.unit, req.scenario, "distance to the nearest limit; negative: violated"))
        out.append(Measurement("numerical uncertainty", unc, m.unit, req.scenario, "estimated from a second run with half the step and tighter tolerances; not a bound"))
    return out


def decimate(x: list, ys: list, limit: int = 600) -> tuple:
    """Reduce points to at most ``limit`` while keeping every trace's minimum and maximum within each bucket."""
    n = len(x)
    if n <= limit:
        return list(x), [list(y) for y in ys]
    per = max(1, 2 * len(ys))
    buckets = max(1, (limit - 2) // per)
    keep = {0, n - 1}
    for b in range(buckets):
        i0, i1 = b * n // buckets, (b + 1) * n // buckets
        for y in ys:
            seg = range(i0, i1)
            keep.add(min(seg, key=y.__getitem__))
            keep.add(max(seg, key=y.__getitem__))
    idx = sorted(keep)
    return [x[i] for i in idx], [[y[i] for i in idx] for y in ys]
