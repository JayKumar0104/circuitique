"""Read a KiCad s-expression netlist (.net, as written by `kicad-cli sch export netlist --format kicadsexpr`)."""
from __future__ import annotations

from .model import Design, LoadError, Part
from .sexp import ParseError, find, find1, parse, uq


def _val(node, head):
    n = find1(node, head)
    return uq(n[1]) if n is not None and len(n) > 1 else None


def load_netlist(path: str) -> Design:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise LoadError(f"cannot read netlist {path}: {e}") from e
    try:
        return parse_netlist(text)
    except ParseError as e:
        raise LoadError(f"netlist {path}: {e}") from e


def parse_netlist(text: str) -> Design:
    root = parse(text)
    if not root or root[0] != "export":
        raise LoadError("not a KiCad netlist: top-level form is not (export ...)")
    d = Design()
    design = find1(root, "design")
    if design is not None:
        d.tool = _val(design, "tool")
    comps = find1(root, "components")
    nets = find1(root, "nets")
    if comps is None or nets is None:
        raise LoadError("netlist has no (components ...) or no (nets ...) section")
    for comp in find(comps, "comp"):
        ref = _val(comp, "ref")
        if ref is None:
            raise LoadError("component without a (ref ...)")
        if ref in d.parts:
            raise LoadError(f"duplicate reference {ref} in netlist")
        fp = _val(comp, "footprint")
        d.parts[ref] = Part(ref, _val(comp, "value"), fp if fp else None)
    for net in find(nets, "net"):
        name = _val(net, "name")
        if name is None:
            raise LoadError("net without a (name ...)")
        for node in find(net, "node"):
            ref, pin = _val(node, "ref"), _val(node, "pin")
            if ref is None or pin is None:
                raise LoadError(f"malformed node in net {name!r}")
            if d.pins.get((ref, pin)) == name:
                continue   # the same node listed twice in one net (e.g. stacked pins with one number)
            if (ref, pin) in d.pins:
                raise LoadError(f"pin {ref}.{pin} appears in two nets ({d.pins[(ref, pin)]!r} and {name!r})")
            d.pins[(ref, pin)] = name
    return d
