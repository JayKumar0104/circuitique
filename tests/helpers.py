"""Builders for small synthetic KiCad-style netlists and boards (test fixtures only)."""


def q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def make_net(parts, nets, tool="Eeschema 10.0.8"):
    """parts: {ref: (value, footprint)}; nets: {name: [(ref, pin), ...]} -> KiCad-style netlist text."""
    out = [f'(export (version "E") (design (source "x.kicad_sch") (tool {q(tool)})) (components']
    for ref, (val, fp) in parts.items():
        out.append(f"(comp (ref {q(ref)}) (value {q(val)}) (footprint {q(fp)}) (libsource (lib \"L\") (part \"P\")))")
    out.append(") (nets")
    for i, (name, nodes) in enumerate(nets.items(), 1):
        out.append(f'(net (code {q(str(i))}) (name {q(name)}) (class "Default")')
        for ref, pin in nodes:
            out.append(f'(node (ref {q(ref)}) (pin {q(pin)}) (pintype "passive"))')
        out.append(")")
    out.append("))")
    return "\n".join(out)


def make_pcb(footprints, version="20260206", legacy=False):
    """footprints: {ref: (fpid, {padnum: netname_or_None})} -> KiCad 10 style .kicad_pcb text.

    legacy=True writes the KiCad 8 style ``(net N "name")`` pads and a net table.
    """
    names = []
    for _, (_, pads) in footprints.items():
        for n in pads.values():
            if n and n not in names:
                names.append(n)
    out = [f'(kicad_pcb (version {version}) (generator "pcbnew")']
    if legacy:
        out.append('(net 0 "")')
        for i, n in enumerate(names, 1):
            out.append(f"(net {i} {q(n)})")
    for ref, (fpid, pads) in footprints.items():
        out.append(f"(footprint {q(fpid)} (layer \"F.Cu\") (property \"Reference\" {q(ref)} (at 0 0 0)) (property \"Value\" \"v\" (at 0 0 0))")
        for num, net in pads.items():
            if net is None:
                out.append(f"(pad {q(num)} smd rect (at 0 0) (size 1 1) (layers \"F.Cu\"))")
            elif legacy:
                out.append(f"(pad {q(num)} smd rect (at 0 0) (size 1 1) (layers \"F.Cu\") (net {names.index(net) + 1} {q(net)}))")
            else:
                out.append(f"(pad {q(num)} smd rect (at 0 0) (size 1 1) (layers \"F.Cu\") (net {q(net)}))")
        out.append(")")
    out.append(")")
    return "\n".join(out)


def serialize_design(design):
    """Render an in-memory ``Design`` back to a KiCad s-expression netlist so mutants can be re-parsed."""
    tool = f" (tool {q(design.tool)})" if design.tool is not None else ""
    out = [f'(export (version "E") (design (source "x.kicad_sch"){tool}) (components']
    for ref, p in sorted(design.parts.items()):
        ls = ""
        if p.lib is not None or p.libpart is not None or p.description is not None:
            parts_ls = []
            if p.lib is not None:
                parts_ls.append(f"(lib {q(p.lib)})")
            if p.libpart is not None:
                parts_ls.append(f"(part {q(p.libpart)})")
            if p.description is not None:
                parts_ls.append(f"(description {q(p.description)})")
            ls = " (libsource " + " ".join(parts_ls) + ")"
        kw = f' (property (name "ki_keywords") (value {q(p.keywords)}))' if p.keywords is not None else ""
        out.append(f"(comp (ref {q(ref)}) (value {q(p.value or '')}) (footprint {q(p.footprint or '')}){ls}{kw})")
    out.append(")")
    if design.libparts:
        out.append("(libparts")
        for (_lib, _part), lp in sorted(design.libparts.items()):
            desc = f" (description {q(lp.description)})" if lp.description is not None else ""
            pins_s = ""
            if lp.pins:
                p_items = " ".join(
                    f"(pin (num {q(p.num)}) (name {q(p.name)}) (type {q(p.pin_type)}))"
                    for p in lp.pins
                )
                pins_s = f" (pins {p_items})"
            out.append(f"(libpart (lib {q(lp.lib)}) (part {q(lp.part)}){desc}{pins_s})")
        out.append(")")
    if design.libraries:
        out.append("(libraries")
        for logical, uri in sorted(design.libraries.items()):
            out.append(f"(library (logical {q(logical)}) (uri {q(uri)}))")
        out.append(")")
    out.append("(nets")
    nets = {}
    for (ref, pin), raw in sorted(design.pins.items()):
        nets.setdefault(raw, []).append((ref, pin))
    for i, (name, nodes) in enumerate(nets.items(), 1):
        out.append(f'(net (code {q(str(i))}) (name {q(name)}) (class "Default")')
        for ref, pin in nodes:
            for pfunc, ptype in design.pin_meta.get((ref, pin), (("", ""),)):
                extra = ""
                if pfunc:
                    extra += f" (pinfunction {q(pfunc)})"
                if ptype:
                    extra += f" (pintype {q(ptype)})"
                out.append(f'(node (ref {q(ref)}) (pin {q(pin)}){extra})')
        out.append(")")
    out.append("))")
    return "\n".join(out)


def serialize_board(board):
    """Render an in-memory ``Board`` back to a KiCad 10 s-expression board so mutants can be re-parsed."""
    ver = f" (version {board.version})" if board.version is not None else ""
    out = [f'(kicad_pcb{ver} (generator "pcbnew")']
    for ref, fpid in sorted(board.footprints.items()):
        out.append(f'(footprint {q(fpid)} (layer "F.Cu") (property "Reference" {q(ref)} (at 0 0 0))')
        if ref in board.values:
            out.append(f'(property "Value" {q(board.values[ref])} (at 0 0 0))')
        if ref in board.descriptions:
            out.append(f'(property "Description" {q(board.descriptions[ref])} (at 0 0 0))')
        if ref in board.descr:
            out.append(f'(descr {q(board.descr[ref])})')
        if ref in board.tags:
            out.append(f'(tags {q(board.tags[ref])})')
        for (r, num), nets in sorted(board.pads.items()):
            if r != ref:
                continue
            metas = board.pad_meta.get((r, num), [("", "")] * len(nets))
            for net, (pfunc, ptype) in zip(nets, metas):
                extra = (f" (pinfunction {q(pfunc)})" if pfunc else "") + (f" (pintype {q(ptype)})" if ptype else "")
                if net is None:
                    out.append(f'(pad {q(num)} smd rect (at 0 0) (size 1 1) (layers "F.Cu"){extra})')
                else:
                    out.append(f'(pad {q(num)} smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net {q(net)}){extra})')
        out.append(")")
    out.append(")")
    return "\n".join(out)
