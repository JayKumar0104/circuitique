"""Stated tolerances of the parts, covered at both ends of each tolerance and at the corners towards the limits.

A simulation with the netlist's values says what the nominal parts do. Where a part carries a stated tolerance (an entry of the
intent's tolerances section, or the part's own Tolerance field), a pass is established only if the requirement also holds with
those parts at the ends of their tolerances. Each toleranced part that can move the quantity is simulated at both ends of its
tolerance; that gives the direction in which it moves the result, and shows where it does not move it monotonically (both ends
move it the same way, so its extreme lies inside the range, where no corner is simulated: no pass). The corner with every part at
the end that moves the result towards a limit is then simulated, once per limit, and checked against the sum of the single
changes. Every value simulated, each end and each corner, is compared with both limits: a failure at any of them is a failure,
because the stated tolerances allow that combination. In an operating point or a DC sweep, capacitors and inductors do not enter
the result at all, so only resistors are varied there. A requirement named by a stat requirement, or stated with
``tolerances: nominal``, is about the netlist's values and is left out.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ...model import LoadError
from ..stats.tolerances import field_tolerance, parse_tolerances
from .bindings import lookup, part_fields
from .deck import ZERO_OHM

LINEAR = 0.25          # a corner may differ from the sum of the single changes by this fraction of that sum
MAX_PARTS = 40         # more toleranced parts that can move one quantity than this are left to stat.violation_rate


@dataclass
class Stated:
    parts: dict = field(default_factory=dict)       # ref -> (nominal value, fraction, where it is stated)
    problems: list = field(default_factory=list)    # (ref, why the stated tolerance cannot be used)


def stated(deck, design, intent) -> Stated:
    """The resistors, capacitors and inductors of the deck whose tolerance is stated and that can move this analysis' result."""
    out = Stated()
    try:
        entries = parse_tolerances(intent.tolerances).entries
    except LoadError as e:
        out.problems.append(("tolerances", str(e)))
        return out
    dc = deck.scenario.analysis.type in ("op", "dc")
    for e in deck.elements:
        if e.letter not in "RCL" or e.external or e.ref not in design.parts or e.ref not in deck.terminals or (dc and e.letter != "R"):
            continue
        if e.letter == "R" and e.value <= ZERO_OHM:
            continue
        part = design.parts[e.ref]
        try:
            hit = lookup(entries, e.ref, "tolerance entry")
        except LoadError as err:
            out.problems.append((e.ref, str(err)))
            continue
        if hit is not None and hit[1].tolerance is not None:
            out.parts[e.ref] = (e.value, hit[1].tolerance, f"tolerances entry {hit[0]}")
            continue
        names = [hit[1].field] if hit is not None else [n for n in part_fields(part) if n.strip().lower() == "tolerance"]
        texts = part_fields(part).get(names[0], set()) if names else set()
        if not names or (hit is None and texts <= {"", "~"}):
            continue
        got, why = field_tolerance(part, names[0])
        if got is None:
            out.problems.append((e.ref, why))
            continue
        out.parts[e.ref] = (e.value, got, f"its {names[0]} field")
    return out


def corner(side: str, nominal, ends: dict, parts: dict, noise: float) -> tuple:
    """(fractions {ref: +tol or -tol}, predicted value, slack, not monotonic) of the corner that moves ``side`` ('low' for a minimum,
    'high' for a maximum) of the measurement towards its limit. ``ends``: (ref, +1 or -1) -> measurement with that part at that end
    of its tolerance. A part that moves it by no more than ``noise`` is left nominal, and what it might move is returned as ``slack``,
    which the corner's margin has to cover. ``not monotonic``: the parts whose two ends both move it away from the limit, by more
    than ``noise``: their extreme towards the limit lies inside the range."""
    sign = -1.0 if side == "low" else 1.0
    base = getattr(nominal, side)
    fractions, total, slack, bent = {}, 0.0, 0.0, []
    for ref in sorted({r for r, _ in ends}):
        moves = {s: (getattr(ends[(ref, s)], side) - base) * sign for s in (1, -1) if (ref, s) in ends}
        best = max(moves, key=moves.get)
        if moves[best] <= noise:
            slack += max(abs(v) for v in moves.values())
            if len(moves) == 2 and all(v < -noise for v in moves.values()):
                bent.append(ref)
            continue
        fractions[ref] = best * parts[ref][1]
        total += moves[best]
    return fractions, base + sign * total, slack, bent


def linear(side: str, nominal, at_corner, predicted: float, noise: float) -> bool:
    """Whether the corner agrees with the sum of the single changes, as it does where the result is monotonic and nearly linear."""
    base = getattr(nominal, side)
    return abs(getattr(at_corner, side) - predicted) <= LINEAR * abs(predicted - base) + 2 * noise


def describe(fractions: dict) -> str:
    return ", ".join(f"{ref} {'+' if f > 0 else '-'}{abs(f) * 100:.4g} %" for ref, f in sorted(fractions.items())) or "all nominal"


def listing(st: Stated) -> str:
    return ", ".join(f"{ref} ({tol * 100:.4g} %)" for ref, (_, tol, _) in sorted(st.parts.items()))


def reach(deck, req, parts: dict) -> dict:
    """Of ``parts`` (ref -> stated), those that can move the quantity ``req`` measures: a part in a piece of the circuit that only
    nodes held by the scenario's voltage sources join to what is measured cannot move a voltage there, nor what flows through a
    part measured. Where that cannot be told, all of them."""
    if any(e.letter == "K" for e in deck.elements):
        return dict(parts)            # magnetic coupling joins pieces that no node joins
    try:
        nodes, refs = _probe(deck, req)
    except (LoadError, KeyError, ValueError):
        return dict(parts)
    held = _held(deck)
    up: dict = {}

    def find(x):
        up.setdefault(x, x)
        while up[x] != x:
            up[x] = up[up[x]]
            x = up[x]
        return x

    for e in deck.elements:
        free = [n for n in e.nodes if n not in held]
        for a, b in zip(free, free[1:]):
            up[find(a)] = find(b)
    pieces = {find(n) for n in nodes if n not in held}
    # what flows through a measured part or source: its own value, the pieces it touches, and every element on a held node of it
    mine = [e for e in deck.elements if e.ref in refs]
    pieces |= {find(n) for e in mine for n in e.nodes if n not in held}
    at = {n for e in mine for n in e.nodes if n in held and n != "0"}
    for e in deck.elements:
        if at & set(e.nodes):
            pieces |= {find(n) for n in e.nodes if n not in held}
            refs = refs | {e.ref}
    out = {}
    for ref, v in parts.items():
        own = [e for e in deck.elements if e.ref == ref]
        if ref in refs or any(find(n) in pieces for e in own for n in e.nodes if n not in held):
            out[ref] = v
    return out


def _probe(deck, req) -> tuple:
    """(nodes whose voltage is measured, refs of the parts or sources whose current or stress is measured)."""
    p = req.params
    if req.kind.startswith("rating.") or req.kind == "sim.power":
        return set(), {p["part"]}
    if req.kind == "sim.current":
        return set(), {p["through"]}
    if "at" in p:
        return {deck.node(p["at"]), deck.node(p.get("ref") or deck.scenario.ground)}, set()
    raise ValueError(req.kind)


def _held(deck) -> set:
    """Nodes whose voltage a voltage source of the scenario holds against ground."""
    out, todo = {"0"}, ["0"]
    while todo:
        n = todo.pop()
        for e in deck.elements:
            if e.external and e.letter == "V" and n in e.nodes:
                for m in e.nodes:
                    if m not in out:
                        out.add(m)
                        todo.append(m)
    return out
