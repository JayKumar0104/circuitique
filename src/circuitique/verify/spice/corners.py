"""Stated tolerances of the parts, covered at the corners towards the limits.

A simulation with the netlist's values says what the nominal parts do. Where a part carries a stated tolerance (an entry of the
intent's tolerances section, or the part's own Tolerance field), a pass is established only if the requirement also holds with
those parts at the ends of their tolerances. One run per toleranced part gives the direction in which it moves the result; the
corner with every part at the end that moves the result towards a limit is then simulated, once per limit. That corner is the
worst one if the result is monotonic in each value over its tolerance; this is checked against the sum of the single changes,
and where they do not agree the pass is withheld (``stat.corners`` runs every combination). A failure at a corner is a failure:
the corner is a combination of values the stated tolerances allow. In an operating point or a DC sweep, capacitors and
inductors do not enter the result at all, so only resistors are varied there.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ...model import LoadError
from ..stats.tolerances import field_tolerance, parse_tolerances
from .bindings import lookup, part_fields
from .deck import ZERO_OHM

LINEAR = 0.25          # a corner may differ from the sum of the single changes by this fraction of that sum
MAX_PARTS = 40         # more toleranced parts in one scenario than this are left to stat.violation_rate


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


def corner(side: str, nominal, singles: dict, parts: dict, noise: float) -> tuple:
    """(fractions {ref: +tol or -tol}, predicted value, slack) of the corner that moves ``side`` ('low' for a minimum, 'high' for a
    maximum) of the measurement towards its limit. ``singles``: ref -> measurement with that part at +tol. A part that moves it by no
    more than ``noise`` is left nominal, and what it might move is returned as ``slack``, which the corner's margin has to cover."""
    sign = -1.0 if side == "low" else 1.0
    base = getattr(nominal, side)
    fractions, total, slack = {}, 0.0, 0.0
    for ref, m in singles.items():
        delta = getattr(m, side) - base
        if abs(delta) <= noise:
            slack += abs(delta)
            continue
        fractions[ref] = parts[ref][1] if delta * sign > 0 else -parts[ref][1]
        total += abs(delta)
    return fractions, base + sign * total, slack


def linear(side: str, nominal, at_corner, predicted: float, noise: float) -> bool:
    """Whether the corner agrees with the sum of the single changes, as it does where the result is monotonic and nearly linear."""
    base = getattr(nominal, side)
    return abs(getattr(at_corner, side) - predicted) <= LINEAR * abs(predicted - base) + 2 * noise


def describe(fractions: dict) -> str:
    return ", ".join(f"{ref} {'+' if f > 0 else '-'}{abs(f) * 100:.4g} %" for ref, f in sorted(fractions.items())) or "all nominal"


def listing(st: Stated) -> str:
    return ", ".join(f"{ref} ({tol * 100:.4g} %)" for ref, (_, tol, _) in sorted(st.parts.items()))
