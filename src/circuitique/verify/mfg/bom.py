"""Bill of materials against the actual netlist, and against identities stated in the intent."""
from __future__ import annotations

from dataclasses import dataclass, field

from ...model import LoadError
from ...values import values_equal
from ..project import ProjectError
from .common import Check, Unreadable, choice, flag, keys, ref_list, ref_map, text, texts
from .table import Table, other_columns, population, read_table, table_options

ALIASES = {
    "reference": ("reference", "references", "reference(s)", "ref", "refs", "designator", "designators", "refdes"),
    "value": ("value", "val", "comment"),
    "footprint": ("footprint", "package"),
    "quantity": ("quantity", "qty", "count", "quantity per pcb"),
    "dnp": ("dnp", "do not populate", "dnf", "fitted"),
    "mpn": ("mpn", "manufacturer part number", "mfr part number", "manufacturer_part_number"),
    "manufacturer": ("manufacturer", "mfr", "manufacturer_name"),
}
NOT_FITTED = ("dnp", "dnf", "dni", "dnm", "x", "yes", "true", "1", "do not populate", "do not fit", "not fitted", "no fit", "excluded",
              "y", "nm", "no stuff", "nostuff", "do not place", "do not mount", "do not install", "not populated", "not mounted", "unpopulated")
FITTED = ("", "no", "false", "0", "n", "fitted", "populate", "populated", "mount", "mounted", "-")
COMPARE = ("value", "footprint", "quantity", "mpn", "manufacturer")


@dataclass
class BomConfig:
    columns: dict = field(default_factory=dict)
    delimiter: str | None = None
    footprint: str = "full"                # full | name
    mpn_field: str = "MPN"
    manufacturer_field: str = "Manufacturer"
    dnp_parts: str = "either"              # listed | omitted | either


def parse_bom_config(v, where: str) -> BomConfig:
    d = keys(v, where, ("columns", "delimiter", "footprint", "mpn_field", "manufacturer_field", "dnp_parts", "source"))
    cols, delim = table_options(d, where, ALIASES)
    return BomConfig(cols, delim, choice(d.get("footprint", "full"), f"{where}: footprint", ("full", "name")),
                     text(d.get("mpn_field", "MPN"), f"{where}: mpn_field"),
                     text(d.get("manufacturer_field", "Manufacturer"), f"{where}: manufacturer_field"),
                     choice(d.get("dnp_parts", "either"), f"{where}: dnp_parts", ("listed", "omitted", "either")))


@dataclass
class Stated:
    """What the intent states about one part."""

    mpn: tuple = ()
    manufacturer: tuple = ()
    value: str | None = None
    footprint: str | None = None
    populated: bool | None = None


def parse_parts(v, where: str) -> dict:
    def build(d, w):
        d = keys(d, w, ("mpn", "manufacturer", "value", "footprint", "populated", "source", "note"))

        def several(key):
            x = d.get(key)
            return () if x is None else tuple(texts(x, f"{w}: {key}")) if isinstance(x, list) else (text(x, f"{w}: {key}"),)

        s = Stated(several("mpn"), several("manufacturer"), *(None if d.get(k) is None else text(d[k], f"{w}: {k}")
                                                              for k in ("value", "footprint")),
                   None if d.get("populated") is None else flag(d["populated"], f"{w}: populated"))
        if s == Stated():
            raise ProjectError(f"{w}: states nothing")
        return s

    return ref_map(v, where, build)


@dataclass
class Row:
    line: int
    refs: list
    dnp: bool | None          # None: the text is not understood
    cells: dict


def read_bom(data: bytes, cfg: BomConfig, known) -> tuple:
    """(Table, rows). Raises Unreadable for anything that cannot be read unambiguously."""
    t = read_table(data, "BOM", ALIASES, cfg.columns, cfg.delimiter, ("reference",))
    rows = []
    inverted = "dnp" in t.cols and population(t.header[t.cols["dnp"]]) == "positive"
    for line, cells in t.rows:
        row = (line, cells)
        refs = ref_list(t.cell(row, "reference"), known)
        rows.append(Row(line, refs, _dnp(t, row, inverted), {k: t.cell(row, k) for k in t.cols}))
    return t, rows


def _dnp(t: Table, row, inverted: bool) -> bool | None:
    s = t.cell(row, "dnp").lower()
    if inverted:
        return (False if s in ("yes", "true", "1", "y", "fitted", "x", "populate", "populated", "mount", "mounted", "placed", "installed") else
                True if s in ("no", "false", "0", "n") or s in NOT_FITTED and s not in ("x", "yes", "true", "1", "y") else None)
    return True if s in NOT_FITTED else False if s in FITTED else None


def _note_rows(c: Check, rows) -> dict:
    """ref -> rows; reports rows that carry no reference, and unreadable DNP marks."""
    where: dict = {}
    for r in rows:
        if not r.refs:
            c.unsure("bom.row_without_reference", f"BOM line {r.line} has no reference, so it is not known what it buys", f"line {r.line}")
        if r.dnp is None:
            c.unsure("bom.dnp_unreadable", f"BOM line {r.line}: {r.cells.get('dnp')!r} in the DNP column is not understood", *r.refs)
        for ref in r.refs:
            where.setdefault(ref, []).append(r)
    return where


def _same_footprint(cfg: BomConfig, a: str, b: str) -> bool:
    if cfg.footprint == "name":
        a, b = a.rsplit(":", 1)[-1], b.rsplit(":", 1)[-1]
    return a == b


CONSISTENCY_KEYS = ("compare",)


def check_consistency(c: Check, params: dict, cfg: BomConfig, data: bytes, parts: dict) -> None:
    compare = texts(params["compare"], "compare", COMPARE) if params.get("compare") is not None else list(COMPARE)
    t, rows = read_bom(data, cfg, parts)
    where = _note_rows(c, rows)
    other_columns(c, t, "bom", "bom")
    for col in ("value", "footprint", "quantity"):
        if col in compare and col not in t.cols:
            c.need(f"the BOM has no {col} column that could be recognised; name it under manufacturing.bom.columns, or leave "
                   f"{col} out of 'compare'")
    if set(compare) != set(COMPARE):
        c.caveat(f"not compared: {', '.join(x for x in COMPARE if x not in compare)}")
    if any(p.variants for p in parts.values()):
        c.caveat("the schematic has design variants; only the default variant is compared")
    left_out: list = []
    for ref, p in parts.items():
        listed = where.get(ref, [])
        if len(listed) > 1:
            c.fail("bom.duplicate", f"{ref} is listed {len(listed)} times (lines {', '.join(str(r.line) for r in listed)})", ref)
        if p.not_in_bom:
            if listed:
                c.fail("bom.excluded_part_listed", f"{ref} is excluded from the BOM in the schematic, but is listed", ref)
            else:
                c.compared += 1
                left_out.append(ref)
            continue
        if not listed:
            if not p.dnp:
                c.fail("bom.missing", f"{ref} ({p.value}) is a populated part of the design and is not in the BOM", ref)
            elif cfg.dnp_parts == "listed":
                c.fail("bom.dnp_missing", f"{ref} is do-not-populate and should be listed as such, but is not in the BOM", ref)
            else:
                c.compared += 1
            continue
        c.compared += 1
        if p.dnp and cfg.dnp_parts == "omitted":
            c.fail("bom.dnp_listed", f"{ref} is do-not-populate and should not be listed", ref)
        for r in listed:
            if p.dnp and r.dnp is False:
                c.fail("bom.dnp_populated", f"{ref} is do-not-populate in the schematic, but BOM line {r.line} does not mark it so", ref)
            if not p.dnp and r.dnp:
                c.fail("bom.populated_dnp", f"{ref} is populated in the schematic, but BOM line {r.line} marks it do-not-populate", ref)
            _compare_row(c, cfg, t, compare, ref, p, r)
    for ref in where:
        if ref not in parts:
            c.fail("bom.unknown_reference", f"the BOM lists {ref}, which is not in the netlist", ref)
    if "quantity" in compare and "quantity" in t.cols:
        for r in rows:
            q = r.cells["quantity"]
            if r.refs and q != str(len(r.refs)) and not (q == "0" and r.dnp and all(x in parts and parts[x].dnp for x in r.refs)):
                c.fail("bom.quantity", f"BOM line {r.line}: quantity {q!r} for {len(r.refs)} reference(s) {','.join(r.refs)}", *r.refs)
    c.scope.update(rows=len(rows), parts=len(parts), compared_fields=compare,
                   dnp=sorted(r for r, p in parts.items() if p.dnp), excluded=sorted(r for r, p in parts.items() if p.not_in_bom))
    c.config["bom"] = {"delimiter": t.delimiter, "columns": {k: t.header[i] for k, i in t.cols.items()}, "footprint": cfg.footprint,
                       "dnp_parts": cfg.dnp_parts, "compare": compare}
    for col in ("mpn", "manufacturer"):
        if c.scope.get(f"{col}_only_in_bom"):
            c.caveat(f"the schematic gives no {col} for {', '.join(c.scope[f'{col}_only_in_bom'])}; what the BOM gives for them was not compared")
    used = [x for x in compare if x in t.cols] + ["reference", "dnp"]
    if [x for x in t.cols if x not in used]:
        c.caveat(f"columns left out of 'compare': {', '.join(x for x in t.cols if x not in used)}")
    if left_out:
        c.caveat(f"excluded from the BOM by the schematic, so nobody is asked to buy or fit them: {', '.join(sorted(left_out))}")
    c.caveat("says that the BOM agrees with the schematic, not that the parts are suitable or can be bought")


def _compare_row(c: Check, cfg, t: Table, compare, ref, p, r: Row) -> None:
    if "value" in compare and "value" in t.cols and not values_equal(r.cells["value"], p.value):
        c.fail("bom.value", f"{ref}: BOM value {r.cells['value']!r}, schematic value {p.value!r}", ref)
    if "footprint" in compare and "footprint" in t.cols and not _same_footprint(cfg, r.cells["footprint"], p.footprint):
        c.fail("bom.footprint", f"{ref}: BOM footprint {r.cells['footprint']!r}, schematic footprint {p.footprint!r}", ref)
    for col, name in (("mpn", cfg.mpn_field), ("manufacturer", cfg.manufacturer_field)):
        if col not in compare:
            continue
        want = p.fields.get(name, "").strip()
        if col not in t.cols:
            if want:
                c.caveat(f"the BOM has no {col} column; the schematic field {name} was not compared")
        elif want and r.cells[col] != want:
            c.fail(f"bom.{col}", f"{ref}: BOM {col} {r.cells[col]!r}, schematic field {name} {want!r}", ref)
        elif not want and r.cells[col]:
            c.info(f"bom.{col}_only_in_bom", f"{ref}: the BOM gives {col} {r.cells[col]!r}; the schematic gives none", ref)
            c.scope.setdefault(f"{col}_only_in_bom", []).append(ref)
        elif not want:
            c.scope.setdefault(f"without_{col}", []).append(ref)


INTENT_KEYS = ("parts", "complete")


def check_intent(c: Check, params: dict, cfg: BomConfig, stated: dict, data: bytes, known) -> None:
    complete = flag(params["complete"], "complete") if params.get("complete") is not None else False
    if params.get("parts") is not None:
        names = [r for x in texts(params["parts"], "parts") for r in ref_list(x)]
        missing = [r for r in names if r not in stated]
        if missing:
            c.need(f"the requirement names {', '.join(missing)}, but manufacturing.parts states nothing about it")
        stated = {r: s for r, s in stated.items() if r in names}
    if not stated:
        c.need("manufacturing.parts states no part identities")
        return
    t, rows = read_bom(data, cfg, known | set(stated))
    where = _note_rows(c, rows)
    other_columns(c, t, "bom", "bom_intent")
    unused = sorted(k for k in t.cols if k != "reference" and k not in ("quantity", "dnp") and not any(getattr(s, k) for s in stated.values()))
    if unused or "quantity" in t.cols:
        c.caveat(f"columns the intent states nothing about, not compared here: {', '.join(unused + (['quantity'] if 'quantity' in t.cols else []))}")
    for ref, s in stated.items():
        listed = where.get(ref, [])
        fitted = [r for r in listed if r.dnp is False]
        c.compared += 1
        if s.populated is False:
            if fitted:
                c.fail("bom_intent.populated", f"{ref} must not be populated, but BOM line {fitted[0].line} lists it for assembly", ref)
            if not listed:
                continue
        elif not listed:
            c.fail("bom_intent.missing", f"{ref} is stated in the intent, and is not in the BOM", ref)
            continue
        elif not fitted and any(r.dnp for r in listed) and s.populated is not None:
            c.fail("bom_intent.not_populated", f"{ref} must be populated, but the BOM marks it do-not-populate", ref)
        elif s.populated is None and any(r.dnp for r in listed):
            c.unsure("bom_intent.not_fitted", f"the BOM marks {ref} do-not-populate, and whether it must be fitted is not stated "
                     "(manufacturing.parts: populated)", ref)
        for r in listed:
            for col, want in (("mpn", s.mpn), ("manufacturer", s.manufacturer)):
                if want and col not in t.cols:
                    c.need(f"the BOM has no {col} column that could be recognised; {ref} cannot be compared", ref)
                elif want and r.cells[col] not in want:
                    c.fail(f"bom_intent.{col}", f"{ref}: BOM {col} {r.cells[col]!r}, stated {' or '.join(map(repr, want))}", ref)
            for col, want, same in (("value", s.value, values_equal), ("footprint", s.footprint, lambda a, b: _same_footprint(cfg, a, b))):
                if want is not None and col not in t.cols:
                    c.need(f"the BOM has no {col} column that could be recognised; {ref} cannot be compared", ref)
                elif want is not None and not same(r.cells[col], want):
                    c.fail(f"bom_intent.{col}", f"{ref}: BOM {col} {r.cells[col]!r}, stated {want!r}", ref)
    loose = sorted(r for r, rs in where.items() if r not in stated or not (stated[r].mpn or stated[r].populated is False))
    if loose:
        text_ = f"no part number is stated in the intent for {', '.join(loose)}"
        if complete:
            c.need(text_, *loose)
        else:
            c.caveat(text_)
    c.scope.update(parts=sorted(stated), rows=len(rows))
    c.config["bom"] = {"delimiter": t.delimiter, "columns": {k: t.header[i] for k, i in t.cols.items()}, "footprint": cfg.footprint}
    c.caveat("compares part numbers as text; it does not establish what a part number stands for")


def validate_params(kind: str, params: dict, where: str) -> None:
    if kind == "mfg.bom_consistency":
        keys(params, where, CONSISTENCY_KEYS)
        if params.get("compare") is not None:
            texts(params["compare"], f"{where}: compare", COMPARE)
    else:
        keys(params, where, INTENT_KEYS)
        if params.get("complete") is not None:
            flag(params["complete"], f"{where}: complete")
        for x in texts(params["parts"], f"{where}: parts") if params.get("parts") is not None else ():
            try:
                ref_list(x)
            except Unreadable as e:
                raise ProjectError(f"{where}: {e}") from e


__all__ = ["ALIASES", "BomConfig", "LoadError", "check_consistency", "check_intent", "parse_bom_config", "parse_parts", "read_bom"]
