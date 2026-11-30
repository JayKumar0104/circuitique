"""Read a KiCad s-expression netlist (.net, as written by `kicad-cli sch export netlist --format kicadsexpr`)."""
from __future__ import annotations

from .model import Design, LibPart, LibPin, LoadError, Part, decode_input, metadata_entry, read_input
from .reader import NetRegistry, check_records, one, parse_nonneg_int, text
from .sexp import ParseError, find, parse, uq

# Exact, case-sensitive allow-lists of the records KiCad's netlist exporter writes at each level
# (eeschema/netlist_exporters/netlist_exporter_xml.cpp, written as s-expressions by netlist_exporter_kicad.cpp, at
# 6.0.11, 7.0.11, 8.0.0, 8.0.9, 9.0.0, 9.0.9 and 10.0.8; attributes become child records). See docs/KICAD_RECORDS.md.
_EXPORT_CHILDREN = frozenset({
    "version", "design", "components", "groups", "variants", "libparts", "libraries", "nets",
})
_DESIGN_CHILDREN = frozenset({"source", "date", "tool", "textvar", "sheet"})
_COMP_CHILDREN = frozenset({
    "ref", "value", "footprint", "datasheet", "description", "fields", "libsource", "property", "sheetpath",
    "tstamps", "units", "component_classes", "duplicate_pin_numbers_are_jumpers", "jumper_pin_groups", "variants",
})
_LIBSOURCE_CHILDREN = frozenset({"lib", "part", "description"})
_LIBPART_CHILDREN = frozenset({"lib", "part", "description", "docs", "footprints", "fields", "pins"})
_LIBPIN_CHILDREN = frozenset({"num", "name", "type"})
_LIBRARY_CHILDREN = frozenset({"logical", "uri"})
_PROP_CHILDREN = frozenset({"name", "value"})
_NET_CHILDREN = frozenset({"code", "name", "class", "node"})
_NODE_CHILDREN = frozenset({"ref", "pin", "pinfunction", "pintype"})


def _collect_field_descriptions(fields_sec, where: str, descs: list[str], evidence: list | None = None,
                                source: str = "") -> None:
    """Validate a (fields ...) section; collect its Description values into ``descs`` and EVERY non-empty field into
    ``evidence`` as a metadata copy (see ``metadata_entry``)."""
    check_records(fields_sec, f"{where} fields", frozenset({"field"}))
    for fld in find(fields_sec, "field"):
        if len(fld) not in (2, 3) or not isinstance(fld[1], list) or not fld[1] or fld[1][0] != "name":
            raise LoadError(f"{where}: malformed (field ...): expected (field (name \"...\") [\"value\"])")
        fname = text(fld, "name", f"{where} field", required=True)
        if len(fld) == 3:
            if not isinstance(fld[2], str):
                raise LoadError(f"{where}: malformed {fname!r} field value")
            fval = uq(fld[2])
            if fname.lower() == "description" and fval and fval not in descs:
                descs.append(fval)
            if evidence is not None:
                _add_evidence(evidence, metadata_entry(f"{source} field", fname, fval))


def _add_evidence(evidence: list, entry) -> None:
    if entry is not None:
        evidence.append(entry)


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
        for n, lp in enumerate(find(libparts_sec, "libpart"), 1):
            where = f"libpart #{n}"
            check_records(lp, where, _LIBPART_CHILDREN)
            lp_lib = text(lp, "lib", where, required=True)
            lp_part = text(lp, "part", where, required=True)
            if not lp_lib or not lp_part:
                raise LoadError(f"{where}: empty lib or part name")
            where = f"libpart {lp_lib}:{lp_part}"
            if (lp_lib, lp_part) in d.libparts:
                raise LoadError(f"duplicate {where} in netlist")
            lp_descs: list[str] = []
            lp_ev: list = []
            lp_desc = text(lp, "description", where)
            if lp_desc:
                lp_descs.append(lp_desc)
                lp_ev.append(("libpart description", "description", lp_desc))
            lp_docs = text(lp, "docs", where)
            if lp_docs:
                lp_ev.append(("libpart docs", "datasheet", lp_docs))
            lp_fields = one(lp, "fields", where)
            if lp_fields is not None:
                _collect_field_descriptions(lp_fields, where, lp_descs, lp_ev, "libpart")
            lp_fps = one(lp, "footprints", where)
            if lp_fps is not None:
                check_records(lp_fps, f"{where} footprints", frozenset({"fp"}))
                filters = []
                for fpn in find(lp_fps, "fp"):
                    if len(fpn) != 2 or not isinstance(fpn[1], str):
                        raise LoadError(f"{where}: malformed (fp ...): expected exactly one footprint filter text")
                    filters.append(uq(fpn[1]))
                if any(filters):
                    lp_ev.append(("libpart footprints", "fp_filters", " ".join(filters)))
            lp_pins_list: list[LibPin] = []
            lp_pins_sec = one(lp, "pins", where)
            if lp_pins_sec is not None:
                check_records(lp_pins_sec, f"{where} pins", frozenset({"pin"}))
                for pnode in find(lp_pins_sec, "pin"):
                    pwhere = f"{where} pin"
                    check_records(pnode, pwhere, _LIBPIN_CHILDREN)
                    pnum = text(pnode, "num", pwhere, required=True)
                    if pnum == "":
                        raise LoadError(f"{pwhere}: empty pin number")
                    pname = text(pnode, "name", pwhere) or ""
                    ptype = text(pnode, "type", pwhere) or ""
                    lp_pins_list.append(LibPin(pnum, pname, ptype))
            d.libparts[(lp_lib, lp_part)] = LibPart(
                lp_lib, lp_part, "; ".join(lp_descs) if lp_descs else None, tuple(lp_pins_list), tuple(lp_ev),
            )
    libraries_sec = one(root, "libraries", "netlist")
    if libraries_sec is not None:
        check_records(libraries_sec, "netlist (libraries ...)", frozenset({"library"}))
        for n, libnode in enumerate(find(libraries_sec, "library"), 1):
            where = f"library #{n}"
            check_records(libnode, where, _LIBRARY_CHILDREN)
            logical = text(libnode, "logical", where, required=True)
            uri = text(libnode, "uri", where, required=True)
            if not logical:
                raise LoadError(f"{where}: empty logical library name")
            if logical in d.libraries:
                raise LoadError(f"duplicate library {logical!r} in netlist")
            d.libraries[logical] = uri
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
        kws: list[str] = []
        # Every metadata copy the record carries (Review 8): nothing accepted by the allow-list is dropped before the
        # equivalence assessment, which needs every copy to agree with the stock non-polar evidence.
        ev: list = []
        c_desc = text(comp, "description", f"component {ref}")
        if c_desc:
            descs.append(c_desc)
            ev.append(("netlist comp description", "description", c_desc))
        c_ds = text(comp, "datasheet", f"component {ref}")
        if c_ds:
            ev.append(("netlist comp datasheet", "datasheet", c_ds))
        ls = one(comp, "libsource", f"component {ref}")
        if ls is not None:
            check_records(ls, f"component {ref} libsource", _LIBSOURCE_CHILDREN)
            lib = text(ls, "lib", f"component {ref} libsource") or None
            libpart = text(ls, "part", f"component {ref} libsource") or None
            ls_desc = text(ls, "description", f"component {ref} libsource")
            if ls_desc:
                if ls_desc not in descs:
                    descs.append(ls_desc)
                ev.append(("netlist libsource description", "description", ls_desc))
        fields_sec = one(comp, "fields", f"component {ref}")
        if fields_sec is not None:
            _collect_field_descriptions(fields_sec, f"component {ref}", descs, ev, "netlist comp")
        for prop in find(comp, "property"):
            check_records(prop, f"component {ref} property", _PROP_CHILDREN)
            pname = text(prop, "name", f"component {ref} property", required=True)
            pval = text(prop, "value", f"component {ref} property {pname}")
            _add_evidence(ev, metadata_entry("netlist comp property", pname, pval))
            if pname.lower() == "description" and pval and pval not in descs:
                descs.append(pval)
            elif pname.lower() == "ki_keywords" and pval and pval not in kws:
                kws.append(pval)
        desc = "; ".join(descs) if descs else None
        d.parts[ref] = Part(ref, val, fp if fp else None, description=desc, libpart=libpart, lib=lib,
                            keywords="; ".join(kws) if kws else None, evidence=tuple(ev))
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
            pfunc = text(node, "pinfunction", f"node in net {name!r}")
            ptype = text(node, "pintype", f"node in net {name!r}")
            if ref not in d.parts:
                raise LoadError(f"net {name!r} has a node on {ref}.{pin}, but {ref} is not a declared component")
            if pin == "":
                raise LoadError(f"net {name!r}: node on {ref} has an empty pin number")
            # Every occurrence's (pinfunction, pintype) is kept, in file order, without duplicates: a pin listed more
            # than once with different metadata is an ambiguous definition, which the equivalence assessment treats as
            # polarity evidence (the swap stays genuine). Nothing is resolved by keeping only one occurrence.
            entry = (pfunc or "", ptype or "")
            seen = d.pin_meta.get((ref, pin), ())
            if entry not in seen:
                d.pin_meta[(ref, pin)] = seen + (entry,)
            if d.pins.get((ref, pin)) == name:
                continue   # the same node listed twice in one net (e.g. stacked pins with one number)
            if (ref, pin) in d.pins:
                raise LoadError(f"pin {ref}.{pin} appears in two nets ({d.pins[(ref, pin)]!r} and {name!r})")
            d.pins[(ref, pin)] = name
    return d
