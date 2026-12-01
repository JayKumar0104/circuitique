"""Measurements on accepted simulation results, and the verdict rule.

A measurement is taken from the fine and from the coarse run. The difference between the two is the numerical uncertainty
estimate; a requirement whose limit lies within four times that difference (or within the numerical floor) of the value is
INDETERMINATE: the simulation does not decide it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import cmath
import math

from ...model import LoadError, short_repr
from ..model import Measurement, Requirement, Verdict
from ..project import ProjectError, need_keys, need_map, need_text
from ..quantity import QuantityError, parse, show
from .bindings import EXPECT, identity_problems, lookup, parse_expect, part_fields
from .deck import AnchorError, Deck
from .rawfile import Plot
from .scenario import anchor, parse_scenario, positive
from .simulate import Sim

REL_FLOOR = 1e-6
ABS_FLOOR = {"V": 1e-6, "A": 1e-11, "W": 1e-9, "dB": 1e-5, "V/V": 1e-8, "Hz": 0.0, "s": 0.0, "%": 1e-4}
SAFETY = 4.0              # |limit - value| must exceed SAFETY * |fine - coarse|
MAX_PHASE_STEP = math.radians(45)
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
    "sim.current": (("through", "pin", "min", "max"), ("through",)),
    "sim.power": (("part", "min", "max"), ("part",)),
    "sim.ac_gain": (("at", "ref", "input", "frequency", "unit", "min", "max"), ("at", "input", "frequency", "unit")),
    "sim.ac_cutoff": (("at", "ref", "reference_frequency", "drop", "direction", "min", "max"), ("at", "reference_frequency", "direction")),
    "sim.tran_value": (("at", "ref", "time", "min", "max"), ("at", "time")),
    "sim.tran_bounds": (("at", "ref", "from", "to", "min", "max"), ("at", "from", "to")),
    "sim.settling_time": (("at", "ref", "after", "until", "final", "band", "max"), ("at", "after", "until", "final", "band", "max")),
    "sim.overshoot": (("at", "ref", "after", "until", "initial", "final", "max"), ("at", "after", "initial", "final", "max")),
    "sim.dc_sweep_bounds": (("at", "ref", "from", "to", "min", "max"), ("at",)),
    "rating.voltage": (("part", "pins", "basis", "rating_from", "field", "factor", "derating", "from", "to"), ("part",)),
    "rating.power": (("part", "basis", "rating_from", "field", "factor", "derating", "from", "to"), ("part",)),
    "rating.current": (("part", "pin", "basis", "rating_from", "field", "factor", "derating", "from", "to"), ("part",)),
    "sim.deck_matches_kicad": ((), ()),
}


class Unmeasurable(LoadError):
    """The quantity cannot be obtained from this design or result; ``verdict`` says what that means."""

    def __init__(self, text: str, verdict: Verdict = Verdict.INDETERMINATE):
        super().__init__(text)
        self.verdict = verdict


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
    if k == "sim.tran_value":
        _span(parse(p["time"], f"{w}: time", "s"), None, a, f"{w}: time")
    if k in ("sim.tran_bounds", "sim.dc_sweep_bounds") or k in RATING_UNIT:
        lo, hi = p.get("from"), p.get("to")
        if a.type == "op" and (lo is not None or hi is not None):
            raise ProjectError(f"{w}: from / to make no sense for an operating point")
        if a.type != "op":
            u = "s" if a.type == "tran" else {"V": "V", "I": "A"}[sc.source(a.p["source"]).kind]
            x0 = parse(lo, f"{w}: from", u) if lo is not None else a.p["start"]
            x1 = parse(hi, f"{w}: to", u) if hi is not None else a.p["stop"]
            _span(x0, x1, a, f"{w}: from / to")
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
    lo, hi = limits(req)
    if lo is None and hi is None:
        raise ProjectError(f"{w}: needs min or max")
    if lo is not None and hi is not None and lo > hi:
        raise ProjectError(f"{w}: min is above max")
    if k in ("sim.ac_cutoff",) and any(x is not None and x <= 0 for x in (lo, hi)):
        raise ProjectError(f"{w}: limits must be positive frequencies")
    if k == "sim.ac_gain" and p["unit"] == "V/V" and any(x is not None and x < 0 for x in (lo, hi)):
        raise ProjectError(f"{w}: a gain magnitude is not negative")


def _validate_rating(req: Requirement, w: str) -> None:
    p = req.params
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


def _span(x0, x1, a, w):
    if not a.p["start"] <= x0 <= a.p["stop"] or (x1 is not None and not x0 < x1 <= a.p["stop"]):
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
            where = f"{p['at']} and {_ref(req, deck)} are the same net ({deck.labels.get(a, a)}) in the actual design"
            if req.kind in ("sim.settling_time", "sim.overshoot", "sim.ac_cutoff"):
                return Verdict.INDETERMINATE, f"{where}, so there is no signal to measure"
            lo, hi = limits(req)
            if req.kind == "sim.ac_gain" and p["unit"] == "dB":
                return (Verdict.FAIL, f"{where}, so the gain is zero, below the minimum {p['min']}") if lo is not None else \
                    (Verdict.INDETERMINATE, f"{where}, so the limit is met only trivially")
            if (lo is not None and lo > 0) or (hi is not None and hi < 0):
                return Verdict.FAIL, f"{where}, so the value is exactly 0, outside the limits"
            return Verdict.INDETERMINATE, f"{where}, so the limits are met only trivially"
        for anc, n in ((p["at"], a), (_ref(req, deck), b)):
            if not deck.used(n):
                return Verdict.INDETERMINATE, f"nothing in the simulated circuit is connected to {anc}"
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


def _trivial(req: Requirement, deck: Deck, ref: str) -> str:
    """Why the stress on a part is zero by connectivity alone: shorted by the design, or with a pin on no net."""
    t = req.params.get("pins") or deck.terminals.get(ref) or []
    watch = [req.params["pin"]] if req.params.get("pin") else t if len(t) == 2 else []
    for pin in watch:
        if (ref, pin) not in deck.raw or deck.raw[(ref, pin)] in deck.isolated:
            return f"{ref}.{pin} is not connected to anything in the actual design"
    if len(t) == 2 and deck.pins.get((ref, t[0])) == deck.pins.get((ref, t[1])) and deck.pins.get((ref, t[0])) is not None:
        return f"both pins of {ref} are on the same net ({deck.labels.get(deck.pins[(ref, t[0])], '?')}) in the actual design"
    return ""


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
            y = _window(plot.scale, y, *_range(p, a, w, deck))[1]
        top = max(abs(v) for v in y)
        return Measured(top, top, u, "largest magnitude" + ("" if a.type == "op" else f" over {len(y)} points"))
    if k == "sim.voltage":
        v = signal(req, deck, plot)[0]
        return Measured(v, v, u, f"{deck.labels.get(deck.node(p['at']), p['at'])} against {deck.labels.get(deck.node(_ref(req, deck)), 'ground')}")
    if k == "sim.current":
        src = deck.sources.get(p["through"])
        v = -_amps(plot, src)[0] if src else _part_current(deck, plot, p["through"], p.get("pin"))[0]
        return Measured(v, v, u, "delivered by the source" if src else f"into {p['through']}.{p.get('pin') or min(deck.terminals[p['through']])}")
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
        return _cutoff(req, plot, y)
    if k == "sim.tran_value":
        t = parse(p["time"], w, "s")
        v = _lerp(t, plot.scale, y)
        return Measured(v, v, u, f"at {show(t, 's')}", marks=[{"type": "time", "x": t}])
    if k in ("sim.tran_bounds", "sim.dc_sweep_bounds"):
        x0, x1 = _range(p, a, w, deck)
        _, ys = _window(plot.scale, y, x0, x1)
        return Measured(min(ys), max(ys), u, f"over {show(x0)} to {show(x1)}", marks=[{"type": "band", "x0": x0, "x1": x1}])
    if k == "sim.settling_time":
        return _settling(req, plot, y, a)
    return _overshoot(req, plot, y, a)


def _range(p, a, w, deck) -> tuple:
    u = "s" if a.type == "tran" else {"V": "V", "I": "A"}[deck.scenario.source(a.p["source"]).kind]
    return (parse(p["from"], w, u) if p.get("from") is not None else a.p["start"],
            parse(p["to"], w, u) if p.get("to") is not None else a.p["stop"])


def _cutoff(req: Requirement, plot: Plot, y) -> Measured:
    p, w = req.params, f"requirement {req.id}"
    fr = parse(p["reference_frequency"], w, "Hz")
    for f0, f1, a, b in zip(plot.scale, plot.scale[1:], y, y[1:]):
        # a resonance or notch between two points leaves a phase jump behind
        if (f1 > fr if p["direction"] == "low_pass" else f0 < fr) and min(abs(a), abs(b)) > 1e-12 and abs(cmath.phase(b / a)) > MAX_PHASE_STEP:
            raise Unmeasurable(f"between {show(f0, 'Hz')} and {show(f1, 'Hz')} the response changes too fast for this sweep (phase step "
                               f"{math.degrees(abs(cmath.phase(b / a))):.0f} deg); use more points per decade")
    drop = parse(p["drop"], w, "dB") if p.get("drop") is not None else 3.0103
    x, m = [math.log(f) for f in plot.scale], [_db(v) for v in y]
    if max(m) <= -390:
        raise Unmeasurable("the response is zero at every frequency: nothing reaches the probe")
    base = _lerp(math.log(fr), x, m)
    if base <= -300:
        raise Unmeasurable(f"the response at the reference frequency is zero ({base:.0f} dB)")
    level = base - drop
    if p["direction"] == "high_pass":
        x, m = [-v for v in reversed(x)], list(reversed(m))
        start = -math.log(fr)
    else:
        start = math.log(fr)
    xs = [start] + [v for v in x if v > start]
    ms = [base] + [v for t, v in zip(x, m) if t > start]
    hits = [i for i in range(1, len(xs)) if (ms[i - 1] >= level) != (ms[i] >= level)]
    if not hits:
        raise Unmeasurable(f"the response does not fall by {drop:g} dB between {show(fr, 'Hz')} and the end of the sweep "
                           f"({show(plot.scale[-1] if p['direction'] == 'low_pass' else plot.scale[0], 'Hz')})")
    if len(hits) > 1:
        raise Unmeasurable(f"the response crosses the {drop:g} dB level {len(hits)} times, so there is no single cutoff frequency")
    i = hits[0]
    f = math.exp(abs_x(xs[i - 1] + (xs[i] - xs[i - 1]) * (ms[i - 1] - level) / (ms[i - 1] - ms[i]), p["direction"]))
    return Measured(f, f, "Hz", f"{drop:g} dB below the response at {show(fr, 'Hz')}", marks=[{"type": "time", "x": f}, {"type": "level", "y": level}])


def abs_x(x: float, direction: str) -> float:
    return -x if direction == "high_pass" else x


def _settling(req: Requirement, plot: Plot, y, a) -> Measured:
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
        tail = [v for t, v in zip(xs, ys) if t >= t1 - (t1 - t0) / 10] + [_lerp(t1 - (t1 - t0) / 10, xs, ys)]
        if max(tail) - min(tail) > PLATEAU * band:
            raise Unmeasurable(f"the signal still moves by {show(max(tail) - min(tail), 'V')} in the last tenth of the window, so its end "
                               "value is not a final value")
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
    edge = final + math.copysign(band, ys[i] - final)
    t = xs[i] + (xs[i + 1] - xs[i]) * (edge - ys[i]) / (ys[i + 1] - ys[i]) - t0
    marks.append({"type": "time", "x": t0 + t})
    return Measured(t, t, "s", f"to within {show(band, 'V')} of {show(final, 'V')}, until {show(t1, 's')}", floor, None, marks)


def _overshoot(req: Requirement, plot: Plot, y, a) -> Measured:
    p, w = req.params, f"requirement {req.id}"
    t0 = parse(p["after"], w, "s")
    t1 = parse(p["until"], w, "s") if p.get("until") is not None else a.p["stop"]
    v0, v1 = parse(p["initial"], w, "V"), parse(p["final"], w, "V")
    _, ys = _window(plot.scale, y, t0, t1)
    if abs(ys[0] - v0) > 0.1 * abs(v1 - v0):
        raise Unmeasurable(f"the signal is at {show(ys[0], 'V')} at {show(t0, 's')}, not near the stated initial value {show(v0, 'V')}")
    done = max((v - v0) / (v1 - v0) for v in ys)
    if done < 0.9:
        raise Unmeasurable(f"the signal covers only {100 * max(done, 0):.1f} % of the stated step, so overshoot says nothing")
    pct = (done - 1) * 100
    return Measured(pct, pct, "%", f"peak beyond {show(v1, 'V')} relative to the step from {show(v0, 'V')}",
                    marks=[{"type": "level", "y": v1}, {"type": "band", "x0": t0, "x1": t1}])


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


def range_violations(sim: Sim) -> list:
    """Stated validity ranges of models that the simulated circuit leaves. The model's answer is then not used."""
    out = []
    plots = [sim.op] + ([sim.plot] if sim.deck.scenario.analysis.type in ("tran", "dc") else [])
    for ref, x, y, lo, hi in sim.deck.ranges:
        a, b = sim.deck.pins.get((ref, x)), sim.deck.pins.get((ref, y))
        if a is None or b is None or not sim.deck.used(a) or not sim.deck.used(b):
            out.append(f"{ref}: the voltage between pins {x} and {y}, which its model's validity depends on, is not simulated")
            continue
        vs = [p - q for pl in plots for p, q in zip(_volts(pl, a), _volts(pl, b))]
        if min(vs) < lo - 1e-6 or max(vs) > hi + 1e-6:
            out.append(f"{ref}: {show(min(vs), 'V')} to {show(max(vs), 'V')} between pins {x} and {y} is outside the stated range of its model "
                       f"({show(lo, 'V')} to {show(hi, 'V')})")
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


def as_measurements(req: Requirement, m: Measured, margin, unc) -> list:
    name = req.kind.split(".")[1]
    if m.low == m.high:
        out = [Measurement(name, m.low, m.unit, req.scenario, m.detail)]
    else:
        out = [Measurement(f"{name} min", m.low, m.unit, req.scenario, m.detail), Measurement(f"{name} max", m.high, m.unit, req.scenario, m.detail)]
    if margin is not None:
        out.append(Measurement("margin", margin, m.unit, req.scenario, "distance to the nearest limit; negative: violated"))
        out.append(Measurement("numerical uncertainty", unc, m.unit, req.scenario, "from a second run with half the step and tighter tolerances"))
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
