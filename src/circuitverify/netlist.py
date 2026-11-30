"""Read a KiCad s-expression netlist (.net, as written by `kicad-cli sch export netlist --format kicadsexpr`)."""
from __future__ import annotations

from .model import Design, LoadError, Part, decode_input, read_input
from .reader import NetRegistry, check_records, one, parse_nonneg_int, text
from .sexp import ParseError, find, parse, uq

_EXPORT_CHILDREN = frozenset({
    "version", "design", "components", "groups", "variants", "libparts", "libraries", "nets",
})
_DESIGN_CHILDREN = frozenset({"source", "date", "tool", "sheet", "comment", "title_block"})
_COMP_CHILDREN = frozenset({
    "ref", "value", "footprint", "datasheet", "description", "fields", "libsource", "property",
    "sheetpath", "tstamps", "tstamp", "units", "exclude_from_bom", "exclude_from_board", "dnp",
})
_LIBSOURCE_CHILDREN = frozenset({"lib", "part", "description", "docs", "aliases"})
_PROP_CHILDREN = frozenset({"name", "value"})
_NET_CHILDREN = frozenset({"code", "name", "class", "node"})
_NODE_CHILDREN = frozenset({"ref", "pin", "pinfunction", "pintype"})


def load_netlist(path: str, data: bytes | None = None) -> Design:
    """Load a netlist file. ``data`` are the bytes already read from ``path`` (so they can also be hashed)."""
    body = decode_input(read_input(path) if data is None else data, path, "netlist")
    try:
        return parse_netlist(body)
    except ParseError as e:
        raise LoadError(f"netlist {path}: {e}") from e


def parse_netlist(text_: str) -> Design:
    try:
        root = parse(text_)
    except ParseError as e:
        raise LoadError(str(e)) from e
    if not root or root[0] != "export":
        raise LoadError("not a KiCad netlist: top-level form is not (export ...)")
    check_records(root, "netlist", _EXPORT_CHILDREN)
    text(root, "version", "netlist")
    d = Design()
    design = one(root, "design", "netlist")
    if design is not None:
        check_records(design, "netlist design", _DESIGN_CHILDREN)
        d.tool = text(design, "tool", "netlist design")
    groups = one(root, "groups", "netlist")
    if groups is not None:
        check_records(groups, "netlist (groups ...)", frozenset({"group"}))
    variants = one(root, "variants", "netlist")
    if variants is not None:
        check_records(variants, "netlist (variants ...)", frozenset({"variant"}))
    libparts_sec = one(root, "libparts", "netlist")
    if libparts_sec is not None:
        check_records(libparts_sec, "netlist (libparts ...)", frozenset({"libpart"}))
    libraries_sec = one(root, "libraries", "netlist")
    if libraries_sec is not None:
        check_records(libraries_sec, "netlist (libraries ...)", frozenset({"library"}))
    comps = one(root, "components", "netlist")
    nets = one(root, "nets", "netlist")
    if comps is None or nets is None:
        raise LoadError("netlist has no (components ...) or no (nets ...) section")
    check_records(comps, "netlist (components ...)", frozenset({"comp"}))
    check_records(nets, "netlist (nets ...)", frozenset({"net"}))
    for n, comp in enumerate(find(comps, "comp"), 1):
        check_records(comp, f"component #{n}", _COMP_CHILDREN)
        ref = text(comp, "ref", f"component #{n}", required=True)
        if ref == "":
            raise LoadError(f"component #{n}: empty reference")
        if ref in d.parts:
            raise LoadError(f"duplicate reference {ref} in netlist")
        fp = text(comp, "footprint", f"component {ref}")
        val = text(comp, "value", f"component {ref}")
        lib = None
        libpart = None
        descs: list[str] = []
        ls = one(comp, "libsource", f"component {ref}")
        if ls is not None:
            check_records(ls, f"component {ref} libsource", _LIBSOURCE_CHILDREN)
            lib = text(ls, "lib", f"component {ref} libsource") or None
            libpart = text(ls, "part", f"component {ref} libsource") or None
            ls_desc = text(ls, "description", f"component {ref} libsource")
            if ls_desc:
                descs.append(ls_desc)
        fields_sec = one(comp, "fields", f"component {ref}")
        if fields_sec is not None:
            check_records(fields_sec, f"component {ref} fields", frozenset({"field"}))
            for fld in find(fields_sec, "field"):
                if len(fld) not in (2, 3) or not isinstance(fld[1], list) or not fld[1] or fld[1][0] != "name":
                    raise LoadError(f"component {ref}: malformed (field ...): expected (field (name \"...\") [\"value\"])")
                fname = text(fld, "name", f"component {ref} field", required=True)
                if len(fld) == 3:
                    if not isinstance(fld[2], str):
                        raise LoadError(f"component {ref}: malformed {fname!r} field value")
                    fval = uq(fld[2])
                    if fname.lower() == "description" and fval and fval not in descs:
                        descs.append(fval)
        for prop in find(comp, "property"):
            check_records(prop, f"component {ref} property", _PROP_CHILDREN)
            pname = text(prop, "name", f"component {ref} property", required=True)
            pval = text(prop, "value", f"component {ref} property {pname}")
            if pname.lower() == "description" and pval and pval not in descs:
                descs.append(pval)
        desc = "; ".join(descs) if descs else None
        d.parts[ref] = Part(ref, val, fp if fp else None, description=desc, libpart=libpart, lib=lib)
    codes: set[int] = set()
    net_reg = NetRegistry("netlist")
    for n, net in enumerate(find(nets, "net"), 1):
        check_records(net, f"net #{n}", _NET_CHILDREN)
        name = text(net, "name", f"net #{n}", required=True)
        code_node = one(net, "code", f"net {name!r}")
        if code_node is not None:
            if len(code_node) != 2:
                raise LoadError(f"net {name!r}: malformed (code ...): expected exactly one value")
            code_num = parse_nonneg_int(code_node[1], f"net {name!r} code", allow_quoted=True)
            if code_num in codes:
                raise LoadError(f"net code {code_num!r} is used by more than one net record")
            codes.add(code_num)
        for cls in find(net, "class"):
            if len(cls) < 2 or not all(isinstance(x, str) for x in cls[1:]):
                raise LoadError(f"net {name!r}: malformed (class ...)")
        net_reg.declare(name)
        for node in find(net, "node"):
            check_records(node, f"node in net {name!r}", _NODE_CHILDREN)
            ref = text(node, "ref", f"node in net {name!r}", required=True)
            pin = text(node, "pin", f"node in net {name!r}", required=True)
            text(node, "pinfunction", f"node in net {name!r}")
            text(node, "pintype", f"node in net {name!r}")
            if ref not in d.parts:
                raise LoadError(f"net {name!r} has a node on {ref}.{pin}, but {ref} is not a declared component")
            if pin == "":
                raise LoadError(f"net {name!r}: node on {ref} has an empty pin number")
            if d.pins.get((ref, pin)) == name:
                continue   # the same node listed twice in one net (e.g. stacked pins with one number)
            if (ref, pin) in d.pins:
                raise LoadError(f"pin {ref}.{pin} appears in two nets ({d.pins[(ref, pin)]!r} and {name!r})")
            d.pins[(ref, pin)] = name
    return d
