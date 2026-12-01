"""Second path from the schematic to the passive parts: KiCad's own SPICE export against the R, C and L of Circuitique's decks.

It shows that the simulated passive parts are those of the schematic. It says nothing about parts simulated by a model, nor
about parts that KiCad exports without a value."""
from __future__ import annotations

import math
import re

from ...model import LoadError, decode_input, read_input
from ...sexp import ParseError, find, parse as parse_sexp, uq
from ...values import normalise_quantity
from .bindings import PRIMITIVE_UNIT
from .deck import ZERO_OHM, automatic, build_deck, netlist_flags, stated_value

_SUFFIX = {"": 1.0, "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}


def spice_number(s: str) -> float | None:
    m = re.match(r"(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+(?:e[+-]?\d+)?)(meg|[tgkmunpf])?\Z", s.lower())
    return float(m.group(1)) * _SUFFIX[m.group(2) or ""] if m else None


def read_cards(text: str) -> tuple:
    """({ref: (node, node, value text)}, problems) of the R, C and L cards of a KiCad SPICE netlist."""
    cards, bad = {}, []
    joined = re.sub(r"\n\+", " ", text.replace("\r", ""))
    if not any(line.strip().lower() == ".end" for line in joined.splitlines()):
        raise LoadError("KiCad's SPICE export is cut off (no .end), so nothing was compared")
    for line in joined.splitlines():
        t = line.split()
        if not t or t[0][0].upper() not in "RCL":
            continue
        if len(t) < 4:
            if len(t) != 2 or not t[1].startswith("__"):
                bad.append(f"card {line[:60]!r} is incomplete")
            continue
        if t[0] in cards:
            bad.append(f"{t[0]} has two cards")
        cards[t[0]] = (t[1], t[2], " ".join(t[3:]))
        if any("=" in x for x in t[4:]):
            bad.append(f"{t[0]}: card with more than a value: {line[:60]!r}")
    return cards, bad


def excluded_parts(paths) -> dict:
    """reference -> why KiCad's SPICE export or netlist leaves the part out, from the attributes of the schematic files. Parts on
    sheets that are used more than once count if every place agrees."""
    out: dict = {}
    roots = []
    for path in paths:
        try:
            roots.append(parse_sexp(decode_input(read_input(path), path, "schematic")))
        except (ParseError, RecursionError) as e:
            raise LoadError(f"schematic {path}: {e}") from e

    def why(item) -> str:
        flag = {k: next((uq(x[1]) for x in find(item, k) if len(x) > 1), "") for k in ("exclude_from_sim", "dnp", "on_board")}
        return "excluded from simulation" if flag["exclude_from_sim"] == "yes" else "do not populate" if flag["dnp"] == "yes" else \
            "not on the board" if flag["on_board"] == "no" else ""

    # a sheet passes its attributes on to everything below it; the path of a part names the sheets it is on
    sheets = {uq(u[1]): why(s) for root in roots for s in find(root, "sheet") for u in find(s, "uuid") if len(u) > 1}
    for root in roots:
        for sym in find(root, "symbol"):
            places = [(uq(x[1]), uq(pa[1])) for inst in find(sym, "instances") for pr in find(inst, "project") for pa in find(pr, "path") if len(pa) > 1
                      for x in find(pa, "reference") if len(x) > 1]
            places = places or [(uq(x[2]), "") for x in find(sym, "property") if len(x) > 2 and uq(x[1]) == "Reference"]
            for ref, path in places:
                out.setdefault(ref, set()).add(why(sym) or next((f"{sheets[u]}, with its sheet" for u in path.split("/") if sheets.get(u)), ""))
    return {r: next(iter(w)) for r, w in out.items() if len(w) == 1 and "" not in w}


def _same(kind: str, text: str, value: float) -> bool | None:
    """Whether KiCad's value text states the simulated value; None if the text is not a value that can be read."""
    q = normalise_quantity(text)
    if q is not None and q.unit_text not in ("", "f", "h", "R"):     # KiCad writes '1F' and '1e-8F' as they are; SPICE would read femto
        got = float(q.value) if q.unit == PRIMITIVE_UNIT[kind] else math.nan
    else:
        got = spice_number(text)
        if got is None:
            got = stated_value(kind, text)
    if got is None:
        return None
    return abs(got - value) <= 1e-9 * abs(value)


def compare(design, project, text: str) -> tuple:
    """(number of parts compared, differences, remarks) with the decks of every scenario of the project."""
    from .scenario import parse_scenario
    decks = [build_deck(design, project, parse_scenario(n, s)) for n, s in project.intent.scenarios.items()]
    n, diff, remarks, left = compare_decks(design, project, text, decks, {})
    return n, diff, [*left, *remarks]


def compare_decks(design, project, text: str, decks: list, excluded: dict) -> tuple:
    """(number of parts compared, differences, remarks, what could not be compared).

    The resistors, capacitors and inductors of the decks, as they would be simulated, against KiCad's export. Connectivity is
    compared as a partition of the pins, so net names need not agree; values must agree to 1e-9. Without any scenario there is
    no deck, and the automatic reading of the netlist is compared instead."""
    cards, bad = read_cards(text)
    dnp, _ = netlist_flags(project)
    ours: dict = {}
    remarks, left, unbound = [], [], {}
    diff = [f"KiCad's SPICE export: {b}" for b in bad]
    for d in decks:
        outer = {e.nodes[1]: e.nodes[0] for e in d.ammeters.values()}
        seen: dict = {}
        for e in d.elements:
            if e.external or e.letter not in "RCL" or e.ref not in design.parts:
                continue
            seen.setdefault(e.ref, []).append((e.letter, e.value, tuple(outer.get(x, x) for x in e.nodes)))
        by_node = {n: raw for raw, n in d.nodes.items()}
        for ref, els in seen.items():
            kind, value, nodes = els[0]
            item = (kind, value, tuple(by_node.get(n, n) for n in nodes))
            if len(els) > 1 or ours.setdefault(ref, item) != item:
                diff.append(f"{ref} is not simulated as one part with one value in every scenario")
        unbound.update({r: f"it is simulated by a model: {m}" for r, m in d.models.items() if r in design.parts and r not in seen})
        unbound.update({r: w for r, w in d.unbound if r in design.parts})
    if not decks:
        remarks.append("the project has no scenario; the automatic reading of the netlist is compared")
        for ref in sorted(design.parts):
            kind, value, _ = automatic(design, ref)
            if kind is not None and ref not in dnp and all((ref, p) in design.pins for p in "12"):
                ours[ref] = (kind, value, tuple(design.pins[(ref, p)] for p in "12"))
    skipped = {r: "do not populate" for r in dnp}
    skipped.update({r: w for r, w in excluded.items() if r not in dnp})
    for ref in sorted(set(ours) - set(cards)):
        if ref in skipped:
            left.append(f"{ref} is simulated but KiCad leaves it out ({skipped[ref]})")
        else:
            diff.append(f"{ref} is simulated but has no card in KiCad's SPICE export")
    for ref in sorted(set(cards) - set(ours)):
        if ref in skipped:
            continue
        if ref in unbound:
            left.append(f"{ref} is not simulated ({unbound[ref]})")
        else:
            diff.append(f"{ref} has a card in KiCad's SPICE export but is not simulated as a resistor, capacitor or inductor")
    if not ours and not diff:
        return 0, [], [*remarks, "the design has no resistor, capacitor or inductor that is simulated"], left
    both = sorted(set(ours) & set(cards))
    fwd: dict = {}
    back: dict = {}
    n = 0
    for ref in both:
        kind, value, nodes = ours[ref]
        for pin, raw, node in zip("12", nodes, cards[ref][:2]):
            if fwd.setdefault(raw, node) != node or back.setdefault(node, raw) != raw:
                diff.append(f"{ref}.{pin}: net {raw} in the deck, node {node} in KiCad's SPICE export (inconsistent with the other parts)")
        same = _same(kind, cards[ref][2], value)
        if same is False and value == ZERO_OHM and kind == "R" and (spice_number(cards[ref][2]) or 0.0) < ZERO_OHM and spice_number(cards[ref][2]) is not None:
            same = True          # 0 ohm is simulated as 1 micro-ohm
        if same is None:
            diff.append(f"{ref}: {value!r} in the deck; {cards[ref][2]!r} in KiCad's SPICE export is not a value")
        elif not same:
            diff.append(f"{ref}: {value!r} in the deck, {cards[ref][2]!r} in KiCad's SPICE export")
        else:
            n += 1
    out = sorted(r for r in skipped if r in cards or r in design.parts)
    if out:
        remarks.append("left out: " + ", ".join(f"{r} ({skipped[r]})" for r in out))
    remarks.append(f"only resistors, capacitors and inductors are compared ({n} parts); other parts have no KiCad SPICE model here")
    return n, diff, remarks, left
