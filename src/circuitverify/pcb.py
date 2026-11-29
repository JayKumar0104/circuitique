"""Read footprints and pad nets from a KiCad .kicad_pcb.

Handles the pad net forms ``(net "NAME")`` (KiCad 9/10) and ``(net N "NAME")`` (KiCad 8 and earlier,
also resolved through the board's net table when only a number is given). The reference designator
comes from ``(property "Reference" ...)`` (KiCad 8+) or ``(fp_text reference ...)`` (older).
"""
from __future__ import annotations

from .model import Board, LoadError
from .sexp import ParseError, find, find1, parse, uq


def load_pcb(path: str) -> Board:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise LoadError(f"cannot read board {path}: {e}") from e
    try:
        return parse_pcb(text)
    except ParseError as e:
        raise LoadError(f"board {path}: {e}") from e


def _footprint_ref(fp):
    for p in find(fp, "property"):
        if len(p) > 2 and uq(p[1]) == "Reference":
            return uq(p[2])
    for t in find(fp, "fp_text"):
        if len(t) > 2 and t[1] == "reference":
            return uq(t[2])
    return None


def _pad_net(pad, table):
    n = find1(pad, "net")
    if n is None or len(n) < 2:
        return None
    if len(n) >= 3:
        name = uq(n[2])
    else:
        a = uq(n[1])
        name = table.get(a, a) if a.lstrip("-").isdigit() else a
    return name if name != "" else None


def parse_pcb(text: str) -> Board:
    root = parse(text)
    if not root or root[0] != "kicad_pcb":
        raise LoadError("not a KiCad board: top-level form is not (kicad_pcb ...)")
    b = Board()
    v = find1(root, "version")
    b.version = v[1] if v and len(v) > 1 else None
    table = {}
    for n in find(root, "net"):
        if len(n) >= 3:
            table[uq(n[1])] = uq(n[2])
    for fp in find(root, "footprint"):
        ref = _footprint_ref(fp)
        if ref is None:
            raise LoadError("footprint without a Reference")
        if ref in b.footprints:
            raise LoadError(f"duplicate footprint reference {ref} on the board")
        b.footprints[ref] = uq(fp[1]) if len(fp) > 1 and not isinstance(fp[1], list) else ""
        for pad in find(fp, "pad"):
            num = uq(pad[1]) if len(pad) > 1 and not isinstance(pad[1], list) else ""
            if num == "":
                continue
            b.pads.setdefault((ref, num), []).append(_pad_net(pad, table))
    return b
