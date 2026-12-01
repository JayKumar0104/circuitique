"""Second path from the schematic to the passive parts: KiCad's own SPICE export against Circuitique's reading of the netlist."""
from __future__ import annotations

import re

from .deck import automatic, netlist_flags

_SUFFIX = {"": 1.0, "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}


def spice_number(s: str) -> float | None:
    m = re.match(r"(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+(?:e[+-]?\d+)?)(meg|[tgkmunpf])?\Z", s.lower())
    return float(m.group(1)) * _SUFFIX[m.group(2) or ""] if m else None


def read_cards(text: str) -> tuple:
    """({ref: (node, node, value text)}, problems) of the R, C and L cards of a KiCad SPICE netlist."""
    cards, bad = {}, []
    joined = re.sub(r"\n\+", " ", text.replace("\r", ""))
    if ".end" not in joined:
        bad.append("the SPICE export is not complete (no .end)")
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
        cards[t[0]] = (t[1], t[2], t[3])
        if len(t) > 4:
            bad.append(f"{t[0]}: card with more than a value: {line[:60]!r}")
    return cards, bad


def compare(design, project, text: str) -> tuple:
    """(number of parts compared, differences, remarks). Connectivity is compared as a partition of the pins, so net names need
    not agree; values must agree to 1e-9."""
    cards, bad = read_cards(text)
    dnp, _ = netlist_flags(project)
    ours, remarks = {}, []
    for ref in sorted(design.parts):
        kind, value, _ = automatic(design, ref)
        if kind is not None and all((ref, p) in design.pins for p in "12"):
            ours[ref] = (kind, value)
    if not ours:
        return 0, [], ["the design has no automatically recognised resistor, capacitor or inductor"]
    diff = [f"KiCad's SPICE export: {b}" for b in bad]
    for ref in sorted(set(ours) - set(cards)):
        diff.append(f"{ref} is in the netlist but has no card in KiCad's SPICE export")
    for ref in sorted(set(cards) - set(ours)):
        diff.append(f"{ref} has a card in KiCad's SPICE export but is not a recognised passive part of the netlist")
    both = sorted(set(ours) & set(cards))
    fwd: dict = {}
    back: dict = {}
    for ref in both:
        for pin, node in (("1", cards[ref][0]), ("2", cards[ref][1])):
            raw = design.pins[(ref, pin)]
            if fwd.setdefault(raw, node) != node or back.setdefault(node, raw) != raw:
                diff.append(f"{ref}.{pin}: net {raw} in the netlist, node {node} in KiCad's SPICE export (inconsistent with the other parts)")
        v = spice_number(cards[ref][2])
        if v is None or abs(v - ours[ref][1]) > 1e-9 * abs(ours[ref][1]):
            diff.append(f"{ref}: {ours[ref][1]!r} in the netlist, {cards[ref][2]!r} in KiCad's SPICE export")
    skipped = sorted(dnp & set(both))
    if skipped:
        remarks.append(f"do-not-populate parts are compared too: {', '.join(skipped)} (KiCad exports them)")
    remarks.append(f"only resistors, capacitors and inductors are compared ({len(both)} parts); other parts have no KiCad SPICE model here")
    return len(both), diff, remarks
