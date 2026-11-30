"""Read footprints and pad nets from a KiCad .kicad_pcb.

Handles the pad net forms ``(net "NAME")`` (KiCad 9/10) and ``(net N "NAME")`` (KiCad 8 and earlier,
also resolved through the board's net table when only a number is given). The reference designator
comes from ``(property "Reference" ...)`` (KiCad 8+) or ``(fp_text reference ...)`` (older).
"""
from __future__ import annotations

from .model import Board, LoadError, decode_input, metadata_entry, read_input, short_repr
from .reader import NetRegistry, check_records, one, parse_nonneg_int, text as field_text
from .sexp import ParseError, find, is_quoted, parse, uq

_PAD_TYPES = frozenset({"thru_hole", "smd", "connect", "np_thru_hole"})
_PAD_SHAPES = frozenset({"circle", "rect", "oval", "trapezoid", "roundrect", "custom"})
# Exact, case-sensitive allow-lists of the record keywords KiCad's board writers emit as direct children of each level
# (pcbnew/plugins/kicad/pcb_plugin.cpp at 6.0.11 / 7.0.11; pcbnew/pcb_io/kicad_sexpr/pcb_io_kicad_sexpr.cpp at 8.0.0,
# 8.0.9, 9.0.0, 9.0.9 and 10.0.8). docs/KICAD_RECORDS.md lists the writer version(s) behind every name. Unknown records,
# quoted keywords and case variants fail closed with LoadError.
_BOARD_CHILDREN = frozenset({
    "version", "generator", "generator_version", "general", "paper", "title_block", "layers", "setup", "property",
    "variants", "net", "footprint",
    "gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly", "gr_curve", "gr_text", "gr_text_box",
    "dimension", "image", "point", "target", "barcode", "table",
    "segment", "arc", "via", "zone", "group", "generated", "embedded_fonts", "embedded_files",
})
_FOOTPRINT_CHILDREN = frozenset({
    "version", "generator", "generator_version", "locked", "placed", "layer", "tedit", "tstamp", "uuid", "at",
    "descr", "tags", "property", "component_classes", "path", "sheetname", "sheetfile", "units",
    "autoplace_cost90", "autoplace_cost180", "solder_mask_margin", "solder_paste_margin", "solder_paste_ratio",
    "solder_paste_margin_ratio", "clearance", "zone_connect", "thermal_width", "thermal_gap", "attr", "stackup",
    "private_layers", "net_tie_pad_groups", "duplicate_pad_numbers_are_jumpers", "jumper_pad_groups",
    "fp_text", "fp_text_box", "fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve",
    "dimension", "image", "table", "barcode", "point", "pad", "zone", "group", "variant",
    "embedded_fonts", "embedded_files", "model",
})
_FOOTPRINT_BARE = frozenset({"locked", "placed"})   # KiCad 6 / 7 bare flags; KiCad 8+ writes (locked yes) / (placed yes)
_PAD_CHILDREN = frozenset({
    "at", "size", "rect_delta", "drill", "backdrill", "tertiary_drill", "front_post_machining", "back_post_machining",
    "property", "layers", "remove_unused_layers", "keep_end_layers", "zone_layer_connections",
    "roundrect_rratio", "chamfer_ratio", "chamfer", "net", "pinfunction", "pintype", "die_length", "die_delay",
    "solder_mask_margin", "solder_paste_margin", "solder_paste_margin_ratio", "clearance", "zone_connect",
    "thermal_width", "thermal_bridge_width", "thermal_bridge_angle", "thermal_gap",
    "options", "primitives", "teardrops", "padstack", "tenting", "tstamp", "uuid",
})
_PAD_BARE = frozenset({"locked"})   # KiCad 6 / 7 bare flag; KiCad 8+ writes no pad lock


def load_pcb(path: str, data: bytes | None = None) -> Board:
    """Load a board file. ``data`` are the bytes already read from ``path`` (so they can also be hashed)."""
    body = decode_input(read_input(path) if data is None else data, path, "board")
    try:
        return parse_pcb(body)
    except ParseError as e:
        raise LoadError(f"board {path}: {e}") from e


def _footprint_meta(fp, where):
    """Extract (ref, value_or_None, description_or_None, evidence) from footprint property / fp_text records.

    ``evidence`` holds EVERY metadata copy except the Reference, as (source, kind, text) (see ``metadata_entry``).
    """
    refs = []
    vals = []
    descs = []
    ev = []
    for p in find(fp, "property"):
        if len(p) < 3 or not isinstance(p[1], str) or not isinstance(p[2], str):
            raise LoadError(f"{where}: malformed (property ...): expected name and value text tokens")
        name = uq(p[1])
        kind = name.lower()
        val = uq(p[2])
        if kind == "reference":
            refs.append(val)
            continue
        if kind == "value" and val and val not in vals:
            vals.append(val)
        elif kind == "description" and val and val not in descs:
            descs.append(val)
        entry = metadata_entry("board property", name, val)
        if entry is not None:
            ev.append(entry)
    for t in find(fp, "fp_text"):
        if len(t) < 3 or not isinstance(t[1], str) or not isinstance(t[2], str):
            raise LoadError(f"{where}: malformed (fp_text ...): expected kind and text tokens")
        kind = uq(t[1]).lower()
        val = uq(t[2])
        if kind == "reference":
            refs.append(val)
        elif kind == "value":
            if val and val not in vals:
                vals.append(val)
            if val:
                ev.append(("board fp_text value", "value", val))
        elif val:
            ev.append((f"board fp_text {kind}", "text", val))
    if len(refs) > 1:
        raise LoadError(f"{where}: more than one Reference ({', '.join(map(repr, refs))})")
    return ((refs[0] if refs else None), ("; ".join(vals) if vals else None), ("; ".join(descs) if descs else None),
            ev)


def _net_table(root, net_reg: NetRegistry):
    """Legacy board-level net table ``(net N "NAME")`` -> {N: NAME}. KiCad 10 boards have none."""
    table: dict[int, str] = {}
    for n in find(root, "net"):
        if len(n) != 3 or not isinstance(n[1], str) or not isinstance(n[2], str):
            raise LoadError(f"board net table: malformed entry {short_repr(n)}; expected (net NUMBER \"NAME\")")
        num = parse_nonneg_int(n[1], "board net table", allow_quoted=False)
        name = uq(n[2])
        if num == 0 and name != "":
            raise LoadError(f"board net table: net 0 must have an empty name, found {name!r}")
        if num != 0 and name == "":
            raise LoadError(f"board net table: net {num} has an empty name")
        if num in table:
            raise LoadError(f"board net table: net number {num} defined twice")
        net_reg.declare(name, allow_empty=(num == 0))
        table[num] = name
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
        num = parse_nonneg_int(n[1], f"{where}: (net {n[1]} ...)", allow_quoted=False)
        name = uq(n[2])
        if num == 0 and name != "":
            raise LoadError(f"{where}: net 0 must have an empty name, found {name!r}")
        if table:
            if num not in table:
                raise LoadError(f"{where}: net number {num} is not in the board's net table")
            if table[num] != name:
                raise LoadError(f"{where}: net number {num} is {table[num]!r} in the board's net table but {name!r} on the pad")
        elif num != 0 or name != "":
            raise LoadError(f"{where}: (net {num} {name!r}) but the board has no net table to check it against")
    elif is_quoted(n[1]):
        name = uq(n[1])
    else:
        num = parse_nonneg_int(n[1], f"{where}: (net {n[1]})", allow_quoted=False)
        if table:
            if num not in table:
                raise LoadError(f"{where}: net number {num} is not in the board's net table")
            name = table[num]
        elif num == 0:
            name = ""
        else:
            raise LoadError(f"{where}: net number {num} is not in the board's net table")
    if name != "" and name.lstrip("/") == "":
        raise LoadError(f"{where}: net name {name!r} has no name after leading '/'")
    return name if name != "" else None


def parse_pcb(text: str) -> Board:
    try:
        root = parse(text)
    except ParseError as e:
        raise LoadError(str(e)) from e
    if not root or root[0] != "kicad_pcb":
        raise LoadError("not a KiCad board: top-level form is not (kicad_pcb ...)")
    if find(root, "module"):
        raise LoadError("board: legacy (module ...) footprints are not supported; convert to KiCad 6+ (footprint ...) format")
    check_records(root, "board", _BOARD_CHILDREN)
    b = Board()
    v = one(root, "version", "board")
    if v is not None:
        if len(v) != 2 or not isinstance(v[1], str):
            raise LoadError("board: malformed (version ...)")
        b.version = uq(v[1])
    net_reg = NetRegistry("board")
    table = _net_table(root, net_reg)
    for n, fp in enumerate(find(root, "footprint"), 1):
        where = f"footprint #{n}"
        if len(fp) < 2 or not isinstance(fp[1], str):
            raise LoadError(f"{where}: missing or malformed footprint name")
        check_records(fp, where, _FOOTPRINT_CHILDREN, start=2, allowed_bare=_FOOTPRINT_BARE)
        ref, fval, fdesc, fev = _footprint_meta(fp, where)
        if ref is None or ref == "":
            raise LoadError(f"{where}: footprint without a Reference")
        where = f"footprint {ref}"
        if ref in b.footprints:
            raise LoadError(f"duplicate footprint reference {ref} on the board")
        b.footprints[ref] = uq(fp[1])
        if fval is not None:
            b.values[ref] = fval
        if fdesc is not None:
            b.descriptions[ref] = fdesc
        fdescr = field_text(fp, "descr", where)
        if fdescr:
            b.descr[ref] = fdescr
            fev.append(("board descr", "text", fdescr))
        ftags = field_text(fp, "tags", where)
        if ftags:
            b.tags[ref] = ftags
            fev.append(("board tags", "text", ftags))
        b.evidence[ref] = tuple(fev)
        for pad in find(fp, "pad"):
            if len(pad) < 4 or not isinstance(pad[1], str):
                raise LoadError(f"{where}: malformed (pad ...): expected (pad NUMBER TYPE SHAPE ...)")
            num = uq(pad[1])
            pad_where = f"{where} pad {num!r}"
            if not isinstance(pad[2], str) or is_quoted(pad[2]) or pad[2] not in _PAD_TYPES:
                raise LoadError(f"{pad_where}: invalid pad type {short_repr(pad[2])}")
            if not isinstance(pad[3], str) or is_quoted(pad[3]) or pad[3] not in _PAD_SHAPES:
                raise LoadError(f"{pad_where}: invalid pad shape {short_repr(pad[3])}")
            check_records(pad, pad_where, _PAD_CHILDREN, start=4, allowed_bare=_PAD_BARE)
            net = _pad_net(pad, table, pad_where)
            net_reg.observe(net)
            if num == "":
                if net is not None:
                    raise LoadError(f"{where}: unnumbered pad carries net {net!r} and cannot be checked against the netlist")
                continue
            b.pads.setdefault((ref, num), []).append(net)
            b.pad_meta.setdefault((ref, num), []).append(
                (field_text(pad, "pinfunction", pad_where) or "", field_text(pad, "pintype", pad_where) or ""))
    return b
