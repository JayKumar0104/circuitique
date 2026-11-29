"""Read a KiCad s-expression netlist (.net, as written by `kicad-cli sch export netlist --format kicadsexpr`)."""
from __future__ import annotations

from .model import Design, LoadError, Part, decode_input, norm_net, read_input
from .reader import one, text
from .sexp import ParseError, find, parse


def load_netlist(path: str, data: bytes | None = None) -> Design:
    """Load a netlist file. ``data`` are the bytes already read from ``path`` (so they can also be hashed)."""
    body = decode_input(read_input(path) if data is None else data, path, "netlist")
    try:
        return parse_netlist(body)
    except ParseError as e:
        raise LoadError(f"netlist {path}: {e}") from e


def parse_netlist(text_: str) -> Design:
    root = parse(text_)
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
    for n, comp in enumerate(find(comps, "comp"), 1):
        ref = text(comp, "ref", f"component #{n}", required=True)
        if ref == "":
            raise LoadError(f"component #{n}: empty reference")
        if ref in d.parts:
            raise LoadError(f"duplicate reference {ref} in netlist")
        fp = text(comp, "footprint", f"component {ref}")
        d.parts[ref] = Part(ref, text(comp, "value", f"component {ref}"), fp if fp else None)
    codes: set = set()
    raw_names: set = set()
    display: dict = {}   # display name (leading '/' stripped) -> the raw name that owns it
    for n, net in enumerate(find(nets, "net"), 1):
        name = text(net, "name", f"net #{n}", required=True)
        code = text(net, "code", f"net {name!r}")
        if code is not None:
            if code in codes:
                raise LoadError(f"net code {code!r} is used by more than one net record")
            codes.add(code)
        shown = norm_net(name)
        if shown is not None:
            if name in raw_names:
                raise LoadError(f"net name {name!r} is used by more than one net record")
            if shown in display:
                raise LoadError(f"ambiguous net names {display[shown]!r} and {name!r}: two different nets would be called {shown!r} "
                                f"once the leading '/' is removed, so they cannot be compared by name")
            raw_names.add(name)
            display[shown] = name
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
