"""Single electrical faults on the elements of a deck: open pin, short, wrong value, drifted value, stuck source.

An open is a large resistance, because a truly open node has no defined voltage. If no resistance is stated the fault is
evaluated with two of them, and counts only if both give the same answer. A fault with a ``time`` is a switch element that
operates at that time of a transient scenario.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import itertools

from ..project import ProjectError, need_id, need_keys, need_map, need_text
from ..quantity import parse
from ..spice.bindings import PRIMITIVE_UNIT, lookup, parse_binding
from ..spice.deck import AnchorError, Element
from ..spice.scenario import anchor, positive
from ...model import LoadError
from . import evaluate as ev
from .evaluate import Point
from .tolerances import variable_parts

KINDS = ("open", "short", "drift", "value", "stuck")
R_OPEN = (1e9, 1e12)         # both must agree unless the fault states one
R_SHORT = 0.01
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


def faulted(bench, fault: Fault, scenario, reqs, ohm: float | None, refine: int = 1):
    """The deck with the fault in it. Raises _Outcome when there is nothing to simulate."""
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
        if s.shape is None and s.dc == fault.amount:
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
        return bench.deck(sc, reqs, {ref: new})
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
            if any(abs(x - want) > 1e-6 for x in inside):
                return "the fault switch did not operate at the stated time"
        return ""
    return check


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


def respond(bench, fault: Fault, scenario, reqs) -> dict:
    """requirement id -> {class, why, value}: what the fault does to each requirement of one scenario."""
    ohms = [fault.resistance] if fault.resistance is not None else list(R_OPEN) if fault.kind == "open" and fault.time is None else \
        [R_OPEN[0]] if fault.kind == "open" else [R_SHORT] if fault.kind == "short" else [None]
    cells: dict = {r.id: [] for r in reqs}
    value: dict = {}
    for ohm in ohms:
        try:
            deck = faulted(bench, fault, scenario, reqs, ohm)
            got = bench.evaluate(deck, reqs, _switched(fault))
            if fault.time is not None:
                finer = bench.evaluate(faulted(bench, fault, scenario, reqs, ohm, REFINE), reqs, _switched(fault))
                got = {k: converged(got[k], finer[k]) for k in got}
        except _Outcome as e:
            return {r.id: {"class": e.state, "why": str(e), "value": None} for r in reqs}
        except LoadError as e:
            return {r.id: {"class": NOT_APPLICABLE, "why": str(e), "value": None} for r in reqs}
        for r in reqs:
            cells[r.id].append(_class(got[r.id]))
            value.setdefault(r.id, [got[r.id].low, got[r.id].high])
    out = {}
    for r in reqs:
        c, why = _merge(cells[r.id])
        out[r.id] = {"class": c, "why": why, "value": value.get(r.id)}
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
