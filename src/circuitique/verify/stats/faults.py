"""Single electrical faults on the elements of a deck: open pin, short, wrong value, drifted value, stuck source.

An open is a large resistance, because a truly open node has no defined voltage. If no resistance is stated the fault is
evaluated with two of them, and counts only if both give the same answer. That is not enough: whatever hangs on the cut
connection only can keep its old value through either of them. So both sides are also pulled, through 1e9 ohm, to three
potentials from the lowest to the highest voltage of the scenario's sources. A connected node does not notice; if the answer
depends on it, the node floats and there is no answer. A fault with a ``time`` is a switch element that operates at that time
of a transient scenario.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import itertools

from ..model import Status, Verdict
from ..project import ProjectError, need_id, need_keys, need_map, need_text
from ..quantity import parse
from ..spice.bindings import PRIMITIVE_UNIT, lookup, parse_binding
from ..spice.deck import HIGH_OHM, AnchorError, Element
from ..spice.measure import TooCoarse, finer_sweeps, held_diagnosis, judge, measure
from ..spice.simulate import simulate
from ..spice.scenario import anchor, positive
from ...model import LoadError
from . import evaluate as ev
from .evaluate import Point
from .tolerances import variable_parts

KINDS = ("open", "short", "drift", "value", "stuck")
R_OPEN = (1e9, 1e12)         # both must agree unless the fault states one
R_LEAK = 1e9                 # through which the sides of an open are pulled to other potentials
OPEN_FROM = HIGH_OHM         # a stated or replaced resistance from here on is an open as well
MIN_STEPS = 2                # a fault in time must act for at least so many maximum steps before the last instant that is used
R_SHORT = 0.01
HELD_BELOW = 100.0           # a connection of at most this between two nodes that ideal sources hold says nothing: no real supply is ideal
DEAF, MOVED = 1e-4, 1e-2     # fractions of the span of the sources: below this nothing moved, above this the cut pin did
R_SWITCH_ON, R_SWITCH_OFF = 1e-3, 1e12
RAMP = 100                   # the switch operates within 1/100 of the maximum step
REFINE = 4                   # step and ramp of the second run of a fault in time
CONVERGED = 0.01             # the two runs must agree within this fraction of the value
NOT_APPLICABLE, EQUIVALENT = "not_applicable", "equivalent"
DETECTED, NOT_NOTICED, INDETERMINATE = "detected", "not_noticed", "indeterminate"
CLASSES = (DETECTED, NOT_NOTICED, INDETERMINATE, ev.UNSIMULATABLE, NOT_APPLICABLE, EQUIVALENT, ev.NOT_RUN)
MAX_FAULTS = 400


@dataclass(frozen=True)
class Fault:
    id: str
    kind: str
    a: str = ""                     # open: the pin; short: one end; drift / value: the part; stuck: the source
    b: str = ""                     # short: the other end
    amount: float = 0.0             # drift: relative change; value, stuck: the value
    resistance: float | None = None
    time: float | None = None
    until: float | None = None
    unit: str = ""                  # value, stuck: the unit it was written with, if any

    def text(self) -> str:
        t = {"open": f"{self.a} open", "short": f"{self.a} shorted to {self.b}", "drift": f"{self.a} changed by {self.amount * 100:+g} %",
             "value": f"{self.a} is {self.amount:g} {self.unit}".rstrip(), "stuck": f"source {self.a} stuck at {self.amount:g} {self.unit}".rstrip()}[self.kind]
        if self.resistance is not None:
            t += f" ({self.resistance:g} ohm)"
        return t + (f" from {self.time:g} s" if self.time is not None else "") + (f" to {self.until:g} s" if self.until is not None else "")


def _pin(v, w):
    anchor(v, w)
    if v.startswith("net:"):
        raise ProjectError(f"{w}: an open is at a pin (REF.PIN), not on a net")
    return v


def parse_fault(fid: str, raw) -> Fault:
    w = f"fault {fid}"
    need_id(fid, w)
    d = need_keys(need_map(raw, w), w, (*KINDS, "resistance", "time", "until", "text", "source"))
    for k in ("text", "source"):
        if d.get(k) is not None:
            need_text(d[k], f"{w}: {k}")
    given = [k for k in KINDS if d.get(k) is not None]
    if len(given) != 1:
        raise ProjectError(f"{w}: needs exactly one of {', '.join(KINDS)}")
    k, v = given[0], d[given[0]]
    if k not in ("open", "short"):
        for x in ("resistance", "time", "until"):
            if d.get(x) is not None:
                raise ProjectError(f"{w}: {x} does not go with {k}")
    r = positive(d["resistance"], f"{w}: resistance", "ohm") if d.get("resistance") is not None else None
    time = positive(d["time"], f"{w}: time", "s") if d.get("time") is not None else None
    until = positive(d["until"], f"{w}: until", "s") if d.get("until") is not None else None
    if until is not None and (time is None or until <= time):
        raise ProjectError(f"{w}: until must follow time")
    if k == "open":
        if r is not None and not 1e3 <= r <= 1e12:
            raise ProjectError(f"{w}: the resistance of an open must be from 1 kohm to 1e12 ohm")
        return Fault(fid, k, _pin(v, f"{w}: open"), resistance=r, time=time, until=until)
    if k == "short":
        if not isinstance(v, list) or len(v) != 2 or v[0] == v[1]:
            raise ProjectError(f"{w}: short takes two different anchors")
        if r is not None and not 1e-6 <= r <= 1e6:
            raise ProjectError(f"{w}: the resistance of a short must be from 1e-6 to 1e6 ohm")
        return Fault(fid, k, anchor(v[0], f"{w}: short"), anchor(v[1], f"{w}: short"), resistance=r, time=time, until=until)
    keys = {"drift": ("part", "change"), "value": ("part", "value"), "stuck": ("source", "at")}[k]
    v = need_keys(need_map(v, f"{w}: {k}"), f"{w}: {k}", keys, keys)
    need_text(v[keys[0]], f"{w}: {keys[0]}")
    if k == "drift":
        if not isinstance(v["change"], str) or not v["change"].rstrip().endswith("%"):
            raise ProjectError(f"{w}: change is a percentage, written like '+20 %'")
        c = parse(v["change"], f"{w}: change", "%") / 100
        if c <= -1 or c == 0:
            raise ProjectError(f"{w}: change must be above -100 % and not 0")
        return Fault(fid, k, v["part"], amount=c)
    if k == "value":
        return Fault(fid, k, v["part"], amount=positive(v["value"], f"{w}: value", None), unit=_unit(v["value"], w, ("ohm", "F", "H")))
    return Fault(fid, k, v["source"], amount=parse(v["at"], f"{w}: at"), unit=_unit(v["at"], w, ("V", "A")))


def _unit(v, w: str, units) -> str:
    """The unit a value was written with; '' if it has none. Any other unit is an error."""
    ok = []
    for u in units:
        try:
            parse(v, w, u)
            ok.append(u)
        except LoadError:
            pass
    if not ok:
        raise ProjectError(f"{w}: expected a value in {' or '.join(units)}")
    return ok[0] if len(ok) == 1 else ""


def parse_faults(section: dict) -> dict:
    return {fid: parse_fault(fid, raw) for fid, raw in section.items()}


class _Outcome(Exception):
    """The fault is not simulated; ``state`` and the text say why."""

    def __init__(self, state: str, why: str):
        super().__init__(why)
        self.state = state


def _split(a: str) -> tuple:
    ref, _, pin = a.rpartition(".")
    return ref, pin


def _rewire(e: Element, index: int, node: str) -> Element:
    head = e.card.split(" ", 1 + len(e.nodes))
    if head[0] != e.name or head[1:1 + len(e.nodes)] != e.nodes:
        raise AssertionError(f"unexpected element card {e.card!r}")
    nodes = list(e.nodes)
    nodes[index] = node
    return replace(e, nodes=nodes, card=" ".join([e.name, *nodes, *head[1 + len(e.nodes):]]))


def _attachments(bench, deck, ref: str, pin: str) -> list:
    """(element position, node position) at which the pin of the part meets its net."""
    if (ref, pin) in deck.ammeters:
        return [(deck.elements.index(deck.ammeters[(ref, pin)]), 0)]
    hit = lookup(bench.project.intent.models, ref, "model binding")
    if ref in variable_parts(deck, bench.design):
        order = ["1", "2"]
    else:
        order = parse_binding(*hit).pins if hit else []
    own = [i for i, e in enumerate(deck.elements) if e.ref == ref and len(e.nodes) == len(order) and e.letter not in "VI"]
    return [(own[0], k) for k, p in enumerate(order) if p == pin] if len(own) == 1 else []


def _insert(deck, a: str, b: str, ohm: float, fault: Fault, opens: bool, ramp: float) -> None:
    """Connect a and b permanently through ``ohm``, or through a switch in time."""
    if fault.time is None:
        deck.elements.append(Element("rf1", "R", [a, b], f"rf1 {a} {b} {ohm!r}", f"fault {fault.id}", ohm))
        return
    end = fault.until if fault.until is not None else None
    v0, v1 = (1.0, 0.0) if opens else (0.0, 1.0)
    pts = [(0.0, v0), (fault.time - ramp / 2, v0), (fault.time + ramp / 2, v1)]
    if end is not None:
        pts += [(end - ramp / 2, v1), (end + ramp / 2, v0)]
    ron, roff = (R_SWITCH_ON, ohm) if opens else (ohm, R_SWITCH_OFF)
    deck.elements += [
        Element("vf1", "V", ["f2", "0"], "vf1 f2 0 DC " + repr(v0) + " PWL(" + " ".join(f"{t!r} {x!r}" for t, x in pts) + ")", f"fault {fault.id}", v0),
        Element("sf1", "S", [a, b, "f2", "0"], f"sf1 {a} {b} f2 0 fswitch", f"fault {fault.id}")]
    deck.labels["f2"] = "switch control"
    deck.model_text = "\n".join(x for x in (deck.model_text, f".model fswitch SW(vt=0.5 vh=0.0 ron={ron!r} roff={roff!r})") if x)


def _leak(deck, nodes, level: float) -> None:
    """Pull nodes to a potential through R_LEAK."""
    pull = [n for n in dict.fromkeys(nodes) if n != "0"]
    deck.elements.append(Element("vf2", "V", ["f3", "0"], f"vf2 f3 0 DC {level!r}", "leak of an open connection", level))
    deck.labels["f3"] = "potential of the leak"
    deck.elements += [Element(f"rf{i}", "R", [n, "f3"], f"rf{i} {n} f3 {R_LEAK!r}", "leak of an open connection", R_LEAK) for i, n in enumerate(pull, 2)]


def _shape_values(s) -> list:
    """The extreme values of a time-dependent source."""
    kind, p = s.shape or ("", ())
    return {"pulse": lambda: list(p[:2]), "sine": lambda: [p[0] - abs(p[1]), p[0] + abs(p[1])], "pwl": lambda: [x[1] for x in p], "": list}[kind]()


def _values(s, analysis: str) -> list:
    """The values the source takes in an analysis of that type."""
    return _shape_values(s) if s.shape and (analysis == "tran" or s.dc is None) else [s.dc]


def levels(scenario) -> tuple:
    """Three potentials from the lowest to the highest voltage that the sources of the scenario have against ground."""
    seen = [0.0]
    for s in scenario.sources:
        if s.kind != "V":
            continue
        v = [] if s.dc is None else [s.dc]
        v += _shape_values(s)
        a = scenario.analysis
        if a.type == "dc" and a.p["source"] == s.name:
            v += [a.p["start"], a.p["stop"]]
        seen += [-x for x in v] if s.plus == scenario.ground else v
    lo, hi = min(seen), max(seen)
    if hi - lo < 1e-3:
        hi = lo + 1.0
    return lo, hi, (lo + hi) / 2


def window(req, scenario) -> tuple:
    """(first, last) instant of a transient that the requirement looks at."""
    t = {k: parse(req.params[k], req.id, "s") for k in ("time", "from", "after", "to", "until") if req.params.get(k) is not None}
    if "time" in t:
        return t["time"], t["time"]
    return t.get("from", t.get("after", 0.0)), t.get("to", t.get("until", scenario.analysis.p["stop"]))


def unseen(fault: Fault, req, scenario):
    """(class, why) if the requirement does not look at the circuit after the fault, or not long enough, otherwise None."""
    if fault.time is None or scenario.analysis.type != "tran":
        return None
    end, step = window(req, scenario)[1], scenario.analysis.p["step"]
    if fault.time >= end:
        return NOT_APPLICABLE, f"the fault begins at {fault.time:g} s, but the last instant {req.id} looks at is {end:g} s"
    if min(fault.until or end, end) - fault.time < MIN_STEPS * step * (1 - 1e-9):
        return INDETERMINATE, (f"the fault acts for {min(fault.until or end, end) - fault.time:.3g} s before the last instant {req.id} looks at, "
                               f"less than {MIN_STEPS} maximum steps of {step:g} s: too short to have an effect that could be seen")
    return None


def faulted(bench, fault: Fault, scenario, reqs, ohm: float | None, refine: int = 1, leak: float | None = None):
    """The deck with the fault in it. Raises _Outcome when there is nothing to simulate. ``leak``: the potential to which the
    sides of an open connection are pulled; None if the fault opens nothing, or for the plain run."""
    sc = scenario
    a = sc.analysis
    if fault.time is not None:
        if a.type != "tran":
            raise _Outcome(NOT_APPLICABLE, "a fault in time needs a transient scenario")
        if not fault.time < (fault.until or a.p["stop"]) <= a.p["stop"] or fault.time <= a.p["step"]:
            raise _Outcome(NOT_APPLICABLE, "the fault does not lie inside the simulated time")
        sc = replace(sc, analysis=replace(a, p={**a.p, "step": a.p["step"] / refine}))
    if fault.kind == "stuck":
        s = sc.source(fault.a)
        if s is None:
            raise _Outcome(NOT_APPLICABLE, f"the scenario has no source {fault.a}")
        if a.type == "ac" and s.ac or a.type == "dc" and a.p["source"] == s.name:
            raise _Outcome(NOT_APPLICABLE, f"the analysis itself drives source {fault.a}")
        if fault.unit and fault.unit != s.kind.replace("I", "A"):
            raise _Outcome(NOT_APPLICABLE, f"source {fault.a} is a {'voltage' if s.kind == 'V' else 'current'} source, the fault is in {fault.unit}")
        if all(abs(v - fault.amount) <= 1e-9 * abs(v) for v in _values(s, a.type)):
            raise _Outcome(EQUIVALENT, f"source {fault.a} has that value anyway")
        return bench.deck(replace(sc, sources=[replace(x, dc=fault.amount, shape=None) if x is s else x for x in sc.sources]), reqs)
    deck = bench.deck(sc, reqs)
    if not deck.simulatable:
        why = (deck.unbound and deck.unbound[0][1]) or (deck.unsupported and deck.unsupported[0]) or deck.blocked[0][1]
        raise _Outcome(NOT_APPLICABLE, f"the circuit without the fault cannot be simulated: {why}")
    ref = fault.a if fault.kind in ("drift", "value") else _split(fault.a)[0]
    if fault.kind != "short":
        if ref in deck.dnp:
            raise _Outcome(EQUIVALENT, f"{ref} is marked do-not-populate, so the circuit is the same with the fault")
        if ref not in deck.terminals:
            raise _Outcome(NOT_APPLICABLE, f"{ref} is not a simulated part of this scenario")
    if fault.kind in ("drift", "value"):
        values = variable_parts(deck, bench.design)
        if ref not in values:
            raise _Outcome(NOT_APPLICABLE, f"{ref} has no value that could change (it is simulated by a model)")
        letter = next(e.letter for e in deck.elements if e.ref == ref and e.letter in PRIMITIVE_UNIT)
        if fault.unit and fault.unit != PRIMITIVE_UNIT[letter]:
            raise _Outcome(NOT_APPLICABLE, f"{ref} is a {letter}, the fault is in {fault.unit}")
        new = values[ref] * (1 + fault.amount) if fault.kind == "drift" else fault.amount
        if new == values[ref]:
            raise _Outcome(EQUIVALENT, f"{ref} has that value anyway")
        deck = bench.deck(sc, reqs, {ref: new})
        if leak is not None:
            e = next(e for e in deck.elements if e.ref == ref and e.letter in PRIMITIVE_UNIT)
            _leak(deck, e.nodes, leak)
        return deck
    ramp = a.p["step"] / refine / RAMP if fault.time is not None else 0.0
    if fault.kind == "open":
        _, pin = _split(fault.a)
        if (ref, pin) not in deck.raw or deck.raw[(ref, pin)] in deck.isolated:
            if pin in deck.terminals[ref]:
                raise _Outcome(EQUIVALENT, f"{fault.a} is not connected to anything in the actual design")
            raise _Outcome(NOT_APPLICABLE, f"{fault.a} is not a connected pin of the simulated design")
        at = _attachments(bench, deck, ref, pin)
        if not at:
            raise _Outcome(NOT_APPLICABLE, f"{fault.a} is not connected by the model that stands for {ref}")
        net = deck.pins[(ref, pin)]
        for i, k in at:
            new = _rewire(deck.elements[i], k, "f1")
            if deck.elements[i] is deck.ammeters.get((ref, pin)):
                deck.ammeters[(ref, pin)] = new
            deck.elements[i] = new
        deck.labels["f1"] = f"{fault.a} (cut off)"
        deck.pins[(ref, pin)] = "f1"          # the stress on the part is measured at the part, not at the net it is cut from
        _insert(deck, net, "f1", ohm, fault, True, ramp)
        if leak is not None:
            _leak(deck, [net, "f1"], leak)
        return deck
    ends = []
    for x in (fault.a, fault.b):
        try:
            ends.append(deck.node(x))
        except AnchorError as e:
            raise _Outcome(NOT_APPLICABLE, str(e)) from None
    if ends[0] == ends[1]:
        raise _Outcome(EQUIVALENT, f"{fault.a} and {fault.b} are on the same net already")
    idle = [x for x, n in zip((fault.a, fault.b), ends) if not deck.used(n)]
    if idle:
        raise _Outcome(EQUIVALENT, f"nothing in the simulated circuit is connected to {idle[0]}")
    _insert(deck, ends[0], ends[1], ohm, fault, False, ramp)
    return deck


def _switched(fault: Fault):
    """The control of the switch must be seen to have moved, at the stated time."""
    def check(sim):
        if fault.time is None:
            return ""
        t, v = sim.plot.scale, sim.plot.data["v(f2)"]
        step = sim.deck.scenario.analysis.p["step"]
        for when, until in ((0.0, fault.time), (fault.time, fault.until or t[-1]), *([(fault.until, t[-1])] if fault.until else [])):
            inside = [x for s, x in zip(t, v) if when + step / RAMP < s < until - step / RAMP]
            want = v[0] if when == 0.0 or when == fault.until else 1 - v[0]
            if when == fault.time and not inside:
                return "the fault was not resolved in time"
            if any(abs(x - want) > 1e-6 for x in inside):
                return "the fault switch did not operate at the stated time"
        return ""
    return check


def explained(bench, deck, reqs, check=None, notes: dict | None = None) -> dict:
    """``bench.evaluate``, and then for every point it leaves unknown: one whose sweep was too coarse for the response is measured again
    with more points per decade (``measure.finer_sweeps``; one run per level and deck, shared by the requirements), and the reason of one
    that the two runs leave undecided is extended by the diagnosis of the nodes held only through junctions that the runs put apart
    (``measure.held_diagnosis``). ``notes`` collects reason -> what belongs to it ('refined', 'diagnosis'). A point changes only where a
    finer sweep resolves it, to what it would have been with that sweep from the start."""
    seen: list = []

    def keep(sim):
        why = check(sim) if check else ""
        seen.append((sim, why))
        return why
    got = bench.evaluate(deck, reqs, keep)
    if len(seen) != 1:
        return got
    sim, wrong = seen[0]
    finer: dict = {}
    for r in reqs:
        p = got.get(r.id)
        if p is None or p.state != ev.UNKNOWN:
            continue
        extra, s = {}, sim
        if _too_coarse(r, sim):
            p, refined, s = _refine(bench, r, deck, wrong or sim.unstable, p, finer)
            if refined:
                extra["refined"] = refined
        found = _undecided(bench, r, s, p) if s is not None and p.state == ev.UNKNOWN else []
        if found:
            p = replace(p, why=f"{p.why}. {found[0]['summary']}")
            extra["diagnosis"] = found
        got[r.id] = p
        if extra and notes is not None:
            notes[p.why] = extra
    return got


def _too_coarse(r, sim) -> bool:
    try:
        measure(r, sim)
        measure(r, sim, sim.coarse)
    except TooCoarse:
        return True
    except LoadError:
        pass
    return False


def _refine(bench, r, deck, doubt, p, finer) -> tuple:
    """(point, record, run) of a requirement whose sweep was too coarse for the response, measured again with more points per decade.
    The run is None where none resolved it; the record None where nothing finer may be run. The original run's doubts still apply."""
    ppd = deck.scenario.analysis.p["ppd"]
    tried, outcome = [], ""
    for n in finer_sweeps(deck.scenario.analysis):
        if n not in finer:
            finer[n] = simulate(deck.with_points(n), bench.exe, workdir=bench.workdir, timeout=bench.timeout, cancel=bench.cancel, stability=False)
            bench.evaluated += 1
        s = finer[n]
        tried.append(n)
        if s.status is not Status.COMPLETED:
            outcome = f"the run with {n} points per decade did not complete: {s.message}"
            break
        q = bench._point(r, s, doubt)
        if _too_coarse(r, s):
            outcome = f"with {n} points per decade too: {q.why}"
            continue
        return (replace(q, why=f"{q.why} (with {n} points per decade; with the scenario's {ppd}: {p.why})"),
                {"reason": p.why, "points_per_decade": [ppd, *tried], "outcome": f"resolved with {n} points per decade"}, s)
    if not tried:
        return p, None, None
    return replace(p, why=f"{p.why}; {outcome}"), {"reason": p.why, "points_per_decade": [ppd, *tried], "outcome": f"not resolved: {outcome}"}, None


def _undecided(bench, r, sim, p) -> list:
    """The diagnosis of a point that the two runs leave undecided (``measure.held_diagnosis``); [] for any other."""
    try:
        fine, coarse = measure(r, sim), measure(r, sim, sim.coarse)
        verdict, text, _, _ = judge(fine, coarse, *bench.limits(r))
    except LoadError:
        return []
    return held_diagnosis(sim, fine, coarse) if verdict is Verdict.INDETERMINATE and p.why.startswith(text) else []


def _class(p: Point) -> tuple:
    return {ev.OK: NOT_NOTICED, ev.VIOLATED: DETECTED, ev.UNSIMULATABLE: ev.UNSIMULATABLE, ev.NOT_RUN: ev.NOT_RUN}.get(p.state, INDETERMINATE), p.why


def _merge(cells: list) -> tuple:
    """One class from several evaluations of the same fault: only an agreement is an answer."""
    kinds = {c for c, _ in cells}
    if len(kinds) == 1:
        return cells[0]
    for k in (ev.NOT_RUN, ev.UNSIMULATABLE):
        if k in kinds:
            return next(c for c in cells if c[0] == k)
    if kinds == {DETECTED, NOT_NOTICED}:
        return INDETERMINATE, ("the answer depends on the resistance assumed for the open connection: " + "; ".join(w for _, w in cells))
    return next(c for c in cells if c[0] == INDETERMINATE)


def opens(bench, fault: Fault, scenario, reqs, ohm) -> bool:
    """Whether the fault interrupts a connection, so that something may float."""
    if fault.kind == "open":
        return ohm is None or ohm >= OPEN_FROM
    if fault.kind not in ("drift", "value"):
        return False
    deck = bench.deck(scenario, reqs)
    old = variable_parts(deck, bench.design)[fault.a]
    e = next(e for e in deck.elements if e.ref == fault.a and e.letter in PRIMITIVE_UNIT)
    new = old * (1 + fault.amount) if fault.kind == "drift" else fault.amount
    return e.letter == "R" and new >= OPEN_FROM > old


def _held(deck, a: str, b: str) -> bool:
    """Whether voltage sources (and at an operating point inductors) alone fix the voltage between two nodes."""
    reach, todo = {a}, [a]
    while todo:
        n = todo.pop()
        for e in deck.elements:
            if n in e.nodes and (e.letter == "V" or e.letter == "L" and deck.scenario.analysis.type in ("op", "dc")) and not set(e.nodes) <= reach:
                todo += set(e.nodes) - reach
                reach |= set(e.nodes)
    return b in reach


def _blind(bench, fault: Fault, scenario, reqs, ohms) -> str:
    """Why this circuit cannot show what the fault does, although it can be simulated ('' if nothing is known against it)."""
    deck = bench.deck(scenario, reqs)
    if fault.kind == "short" or fault.kind in ("value", "drift"):
        e = None if fault.kind == "short" else next(e for e in deck.elements if e.ref == fault.a and e.letter in PRIMITIVE_UNIT)
        ends = [deck.node(x) for x in (fault.a, fault.b)] if e is None else e.nodes
        ohm = ohms[0] if e is None else variable_parts(deck, bench.design)[fault.a] * (1 + fault.amount) if fault.kind == "drift" else fault.amount
        if (e is None or e.letter == "R" and ohm < e.value) and ohm <= HELD_BELOW and _held(deck, *ends):
            return f"ideal sources of the scenario hold both ends of these {ohm:g} ohm, whatever current that takes; no real supply does"
        return ""
    ref, pin = _split(fault.a)
    if fault.kind != "open" or scenario.analysis.type == "ac" or not any(e.ref == ref and e.letter == "X" for e in deck.elements):
        return ""
    net = deck.pins[(ref, pin)]
    runs: list = []

    def keep(sim):
        runs.append({n: 0.0 if n == "0" else sim.plot.data[f"v({n})"][-1] for n in ("0", *sim.deck.circuit_nodes())})
        return ""
    bench.evaluate(deck, reqs, keep)
    bench.evaluate(faulted(bench, fault, scenario, reqs, ohms[-1]), reqs, keep)
    if len(runs) != 2:
        return ""
    lo, hi, _ = levels(scenario)
    was, now = runs
    others = [n for n in was if n in now and not (n in ("f1",) or _behind(deck, ref, pin, n))]
    if abs(now["f1"] - was[net]) > MOVED * (hi - lo) and all(abs(now[n] - was[n]) <= DEAF * (hi - lo) for n in others):
        return f"{fault.a} moves from {was[net]:.4g} V to {now['f1']:.4g} V and nothing in the circuit notices, so the model of {ref} does not use this pin"
    return ""


def _behind(deck, ref: str, pin: str, node: str) -> bool:
    e = deck.ammeters.get((ref, pin))
    return e is not None and node == e.nodes[1]


def _side(p: Point, limits) -> set:
    """On which side of the limits a violating value lies ('' if it does not rest on a number)."""
    lo, hi = limits
    out = {s for s, hit in (("-", lo is not None and p.low is not None and p.low < lo), ("+", hi is not None and p.high is not None and p.high > hi)) if hit}
    return out or {""}


def respond(bench, fault: Fault, scenario, reqs) -> dict:
    """requirement id -> {class, why, value}: what the fault does to each requirement of one scenario."""
    out = {r.id: {"class": c[0], "why": c[1], "value": None} for r in reqs if (c := unseen(fault, r, scenario))}
    reqs = [r for r in reqs if r.id not in out]
    if not reqs:
        return out
    ohms = [fault.resistance] if fault.resistance is not None else list(R_OPEN) if fault.kind == "open" else \
        [R_SHORT] if fault.kind == "short" else [None]
    cells: dict = {r.id: [] for r in reqs}
    value: dict = {}
    sides: dict = {}
    notes: dict = {}         # reason of a point -> what explains it: 'diagnosis', 'refined' (explained)
    try:
        for ohm in ohms:
            deck = faulted(bench, fault, scenario, reqs, ohm)
            got = explained(bench, deck, reqs, _switched(fault), notes)
            if fault.time is not None:
                finer = explained(bench, faulted(bench, fault, scenario, reqs, ohm, REFINE), reqs, _switched(fault), notes)
                got = {k: converged(got[k], finer[k]) for k in got}
            for r in reqs:
                cells[r.id].append(_class(got[r.id]))
                value.setdefault(r.id, [got[r.id].low, got[r.id].high])
                sides.setdefault(r.id, []).append(_side(got[r.id], bench.limits(r)))
        floats = opens(bench, fault, scenario, reqs, ohms[-1])
        merged = {r.id: _merge(cells[r.id]) for r in reqs}
        pulled: dict = {r.id: [] for r in reqs}
        for level in levels(scenario) if floats else ():
            # only requirements that have an answer so far, and only until it is contradicted
            todo = [r for r in reqs if merged[r.id][0] in (DETECTED, NOT_NOTICED) and all(c == merged[r.id][0] for c, _ in pulled[r.id])]
            if not todo:
                break
            got = explained(bench, faulted(bench, fault, scenario, reqs, ohms[-1], leak=level), reqs, _switched(fault), notes)
            for r in todo:
                pulled[r.id].append(_class(got[r.id]))
                sides[r.id].append(_side(got[r.id], bench.limits(r)))
        quiet = [r for r in reqs if merged[r.id][0] == NOT_NOTICED and all(c == NOT_NOTICED for c, _ in pulled[r.id])]
        blind = _blind(bench, fault, scenario, quiet, ohms) if quiet else ""
        # a fault that is not over by the last instant: does it take effect later?
        early = [r for r in quiet if fault.time is not None and (fault.until is None or fault.until >= window(r, scenario)[1])]
        from_start = bench.evaluate(faulted(bench, replace(fault, time=None, until=None), scenario, early, ohms[0]), early) if early else {}
    except _Outcome as e:
        return {**out, **{r.id: {"class": e.state, "why": str(e), "value": None} for r in reqs}}
    except LoadError as e:
        return {**out, **{r.id: {"class": NOT_APPLICABLE, "why": str(e), "value": None} for r in reqs}}
    for r in reqs:
        c, why = merged[r.id]
        odd = next(((k, w) for k, w in pulled[r.id] if k != c), None)
        if odd is not None and odd[0] == ev.NOT_RUN:
            c, why = odd
        elif odd is not None:
            c, why = INDETERMINATE, (f"floating: the answer depends on the potential that what was cut off drifts to; as computed: {why}; pulled to "
                                     f"another potential through {R_LEAK:g} ohm: {odd[1]}")
        elif c == DETECTED and floats and not set.intersection(*sides[r.id]):
            c, why = INDETERMINATE, (f"floating: depending on the potential that what was cut off drifts to, {r.id} is violated on either side of its limits, "
                                     f"and so met in between ({why})")
        elif r in quiet and blind:
            c, why = INDETERMINATE, blind
        elif r.id in from_start and from_start[r.id].state != ev.OK:
            c, why = INDETERMINATE, (f"not noticed until the last instant {r.id} looks at ({window(r, scenario)[1] - fault.time:.3g} s after the fault began), but not met with "
                                     f"the fault present from the start, so it may only need longer to show: {from_start[r.id].why}")
        out[r.id] = {"class": c, "why": why, "value": value.get(r.id)}
        out[r.id].update(next((x for k, x in notes.items() if k in why), {}))
    return out


def converged(a: Point, b: Point) -> Point:
    """The step-size guard of faults in time: the answer of the finer run, if the coarser run agrees with it."""
    if not a.known or not b.known:
        return a if not a.known else b
    if a.state != b.state:
        return Point(ev.UNKNOWN, "the maximum step is too large for this fault: a run with a quarter of it gives the opposite answer")
    for x, y in ((a.low, b.low), (a.high, b.high)):
        if (x is None) != (y is None) or (x is not None and abs(x - y) > CONVERGED * max(abs(x), abs(y)) + 1e-9):
            return Point(ev.UNKNOWN, f"the maximum step is too large for this fault: the value moves from {x!r} to {y!r} with a quarter of it")
    if a.margin is not None and b.margin is not None and abs(a.margin - b.margin) * 4 > abs(b.margin):
        return Point(ev.UNKNOWN, "the maximum step is too large for this fault: the limit is closer than the remaining numerical error")
    return b


def systematic(bench, decks: dict, kinds, drift: float, only=None) -> list:
    """The single-fault list over the simulated parts and sources of the decks (scenario name -> deck)."""
    out: list = []
    seen: set = set()

    def add(f):
        if f.id not in seen:
            seen.add(f.id)
            out.append(f)

    terminals: dict = {}
    values: dict = {}
    for deck in decks.values():
        for ref, pins in deck.terminals.items():
            terminals[ref] = list(pins)
        values.update(variable_parts(deck, bench.design))
        for ref in deck.dnp:
            terminals.setdefault(ref, sorted({p for r, p in bench.design.pins if r == ref}))
    for ref in sorted(terminals):
        if only and ref not in only:
            continue
        pins = sorted(terminals[ref], key=lambda p: (len(p), p))
        if "open" in kinds:
            for p in pins[:1] if len(pins) == 2 else pins:
                add(Fault(f"{ref}.{p}:open", "open", f"{ref}.{p}"))
        if "short" in kinds:
            for a, b in itertools.pairwise(pins):
                add(Fault(f"{ref}.{a}-{b}:short", "short", f"{ref}.{a}", f"{ref}.{b}"))
        if "drift" in kinds and (ref in values or any(ref in d.dnp for d in decks.values())):
            for c in (drift, -drift):
                add(Fault(f"{ref}:{c * 100:+g}%", "drift", ref, amount=c))
    if "stuck" in kinds:
        for deck in decks.values():
            for s in deck.scenario.sources:
                if not only or s.name in only:
                    add(Fault(f"{s.name}:stuck_0", "stuck", s.name, amount=0.0))
    return out
