"""Read a KiCad s-expression netlist (.net, as written by `kicad-cli sch export netlist --format kicadsexpr`)."""
from __future__ import annotations

from .model import Design, LoadError, Part, decode_input, read_input
from .reader import NetRegistry, one, parse_nonneg_int, text
from .sexp import ParseError, find, parse, uq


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
    d = Design()
    design = one(root, "design", "netlist")
    if design is not None:
        d.tool = text(design, "tool", "netlist design")
    comps = one(root, "components", "netlist")
    nets = one(root, "nets", "netlist")
    if comps is None or nets is None:
        raise LoadError("netlist has no (components ...) or no (nets ...) section")
    for item in comps[1:]:
        if not isinstance(item, list) or not item or item[0] != "comp":
            raise LoadError("netlist (components ...): unexpected entry; expected (comp ...)")
    for item in nets[1:]:
        if not isinstance(item, list) or not item or item[0] != "net":
            raise LoadError("netlist (nets ...): unexpected entry; expected (net ...)")
    for n, comp in enumerate(find(comps, "comp"), 1):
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
            lib = text(ls, "lib", f"component {ref} libsource") or None
            libpart = text(ls, "part", f"component {ref} libsource") or None
            ls_desc = text(ls, "description", f"component {ref} libsource")
            if ls_desc:
                descs.append(ls_desc)
        fields_sec = one(comp, "fields", f"component {ref}")
        if fields_sec is not None:
            for fld in find(fields_sec, "field"):
                fname = text(fld, "name", f"component {ref} field")
                if fname is not None and fname.lower() == "description" and len(fld) >= 3:
                    if not isinstance(fld[2], str):
                        raise LoadError(f"component {ref}: malformed Description field value")
                    fval = uq(fld[2])
                    if fval and fval not in descs:
                        descs.append(fval)
        for prop in find(comp, "property"):
            pname = text(prop, "name", f"component {ref} property")
            if pname is not None and pname.lower() == "description":
                pval = text(prop, "value", f"component {ref} property Description")
                if pval and pval not in descs:
                    descs.append(pval)
        desc = "; ".join(descs) if descs else None
        d.parts[ref] = Part(ref, val, fp if fp else None, description=desc, libpart=libpart, lib=lib)
    codes: set[int] = set()
    net_reg = NetRegistry("netlist")
    for n, net in enumerate(find(nets, "net"), 1):
        name = text(net, "name", f"net #{n}", required=True)
        code_node = one(net, "code", f"net {name!r}")
        if code_node is not None:
            if len(code_node) != 2:
                raise LoadError(f"net {name!r}: malformed (code ...): expected exactly one value")
            code_num = parse_nonneg_int(code_node[1], f"net {name!r} code", allow_quoted=True)
            if code_num in codes:
                raise LoadError(f"net code {code_num!r} is used by more than one net record")
            codes.add(code_num)
        net_reg.declare(name)
        for node in find(net, "node"):
            ref = text(node, "ref", f"node in net {name!r}", required=True)
            pin = text(node, "pin", f"node in net {name!r}", required=True)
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
