"""Read footprints and pad nets from a KiCad .kicad_pcb.

Handles the pad net forms ``(net "NAME")`` (KiCad 9/10) and ``(net N "NAME")`` (KiCad 8 and earlier,
also resolved through the board's net table when only a number is given). The reference designator
comes from ``(property "Reference" ...)`` (KiCad 8+) or ``(fp_text reference ...)`` (older).
"""
from __future__ import annotations

import re

from .model import Board, LoadError, decode_input, norm_net, read_input
from .reader import one
from .sexp import ParseError, find, is_quoted, parse, uq


def load_pcb(path: str, data: bytes | None = None) -> Board:
    """Load a board file. ``data`` are the bytes already read from ``path`` (so they can also be hashed)."""
    body = decode_input(read_input(path) if data is None else data, path, "board")
    try:
        return parse_pcb(body)
    except ParseError as e:
        raise LoadError(f"board {path}: {e}") from e


_INT = re.compile(r"-?[0-9]{1,18}\Z")   # at most 18 digits: a longer number is not a net number (and int() has a digit limit)


def _footprint_ref(fp, where):
    refs = []
    for p in find(fp, "property"):
        if len(p) < 2 or not isinstance(p[1], str):
            raise LoadError(f"{where}: malformed (property ...): the property name must be a text token")
        if uq(p[1]) == "Reference":
            if len(p) < 3 or not isinstance(p[2], str):
                raise LoadError(f"{where}: malformed (property \"Reference\" ...)")
            refs.append(uq(p[2]))
    for t in find(fp, "fp_text"):
        if len(t) < 2 or not isinstance(t[1], str):
            raise LoadError(f"{where}: malformed (fp_text ...): the text kind must be a text token")
        if t[1] == "reference":
            if len(t) < 3 or not isinstance(t[2], str):
                raise LoadError(f"{where}: malformed (fp_text reference ...)")
            refs.append(uq(t[2]))
    if len(refs) > 1:
        raise LoadError(f"{where}: more than one Reference ({', '.join(map(repr, refs))})")
    return refs[0] if refs else None


def _net_table(root):
    """Legacy board-level net table ``(net N "NAME")`` -> {N: NAME}. KiCad 10 boards have none."""
    table: dict = {}
    names: set = set()
    for n in find(root, "net"):
        if len(n) != 3 or not isinstance(n[1], str) or not isinstance(n[2], str) or is_quoted(n[1]) or not _INT.match(n[1]):
            raise LoadError(f"board net table: malformed entry {n!r}; expected (net NUMBER \"NAME\")")
        num, name = int(n[1]), uq(n[2])
        if num in table:
            raise LoadError(f"board net table: net number {num} defined twice")
        if name != "" and name in names:
            raise LoadError(f"board net table: net name {name!r} defined twice")
        table[num] = name
        names.add(name)
    return table


def _pad_net(pad, table, where):
    """The net name of a pad, or None for no net. Forms: ``(net "NAME")`` (KiCad 10), ``(net N "NAME")`` (KiCad 9 and
    earlier, N checked against the board's net table), ``(net N)`` (N resolved through the table)."""
    n = one(pad, "net", where)
    if n is None:
        return None
    if len(n) not in (2, 3) or not all(isinstance(x, str) for x in n[1:]):
        raise LoadError(f"{where}: malformed (net ...); expected (net \"NAME\"), (net N \"NAME\") or (net N)")
    if len(n) == 3:
        if is_quoted(n[1]) or not _INT.match(n[1]):
            raise LoadError(f"{where}: (net {n[1]} ...): the net number must be an unquoted integer of at most 18 digits")
        num, name = int(n[1]), uq(n[2])
        if table:
            if num not in table:
                raise LoadError(f"{where}: net number {num} is not in the board's net table")
            if table[num] != name:
                raise LoadError(f"{where}: net number {num} is {table[num]!r} in the board's net table but {name!r} on the pad")
        elif num != 0 or name != "":
            raise LoadError(f"{where}: (net {num} {name!r}) but the board has no net table to check it against")
    elif is_quoted(n[1]):
        name = uq(n[1])
    elif _INT.match(n[1]):
        num = int(n[1])
        if num in table:
            name = table[num]
        elif num == 0:
            name = ""
        else:
            raise LoadError(f"{where}: net number {num} is not in the board's net table")
    else:
        raise LoadError(f"{where}: (net {n[1]}): an unquoted net token must be an integer of at most 18 digits")
    return name if name != "" else None


def parse_pcb(text: str) -> Board:
    root = parse(text)
    if not root or root[0] != "kicad_pcb":
        raise LoadError("not a KiCad board: top-level form is not (kicad_pcb ...)")
    b = Board()
    v = one(root, "version", "board")
    if v is not None:
        if len(v) != 2 or not isinstance(v[1], str):
            raise LoadError("board: malformed (version ...)")
        b.version = v[1]
    table = _net_table(root)
    for n, fp in enumerate(find(root, "footprint"), 1):
        where = f"footprint #{n}"
        ref = _footprint_ref(fp, where)
        if ref is None or ref == "":
            raise LoadError(f"{where}: footprint without a Reference")
        where = f"footprint {ref}"
        if ref in b.footprints:
            raise LoadError(f"duplicate footprint reference {ref} on the board")
        if len(fp) < 2 or not isinstance(fp[1], str):
            raise LoadError(f"{where}: missing or malformed footprint name")
        b.footprints[ref] = uq(fp[1])
        for pad in find(fp, "pad"):
            if len(pad) < 2 or not isinstance(pad[1], str):
                raise LoadError(f"{where}: pad without a number token")
            num = uq(pad[1])
            net = _pad_net(pad, table, f"{where} pad {num!r}")
            if num == "":
                continue
            b.pads.setdefault((ref, num), []).append(net)
    shown: dict = {}   # name with the leading '/' removed -> the raw name that owns it (as the netlist reader does)
    for nets in b.pads.values():
        for n in nets:
            nn = norm_net(n)
            if nn is not None and shown.setdefault(nn, n) != n:
                raise LoadError(f"ambiguous board net names {shown[nn]!r} and {n!r}: two different nets would be called {nn!r} "
                                f"once the leading '/' is removed, so they cannot be compared by name")
    return b
