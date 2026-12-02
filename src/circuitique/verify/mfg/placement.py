"""Placement (pick-and-place) file against the actual board, under a convention stated in the intent.

Which point of each part the file gives, where the assembler's zero rotation is and how far a row may be off are resolved per
part (see ``conventions``): intent parts, intent groups, convention-file parts, groups and default, then the placement block.
Nothing is assumed: a part whose point no level states keeps its position uncompared, one whose zero rotation no level states
its rotation, and the result is not a pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import math
import re
import statistics

from ...model import LoadError
from ...values import values_equal
from ..project import ProjectError
from .board_geometry import BoardGeometry, Footprint
from .common import EPS, Check, Incomplete, angle, choice, flag, keys, length, text, texts
from .conventions import (BOTTOM_ROTATION, DERIVE, FRAME_NAMES, POINTS, Convention, Resolved, Rule, load_convention, parse_frame,
                          parse_groups, parse_origin, parse_parts, resolve, show)
from .geometry import rotate
from .table import Table, other_columns, read_table, table_options

ALIASES = {
    "reference": ("ref", "refs", "reference", "designator", "refdes"),
    "x": ("posx", "mid x", "x", "center-x(mm)", "center-x", "pos x", "x (mm)"),
    "y": ("posy", "mid y", "y", "center-y(mm)", "center-y", "pos y", "y (mm)"),
    "rotation": ("rot", "rotation", "angle", "orientation"),
    "side": ("side", "layer", "tb"),
    "value": ("val", "value", "comment"),
    "package": ("package", "footprint", "pattern"),
}
SIDES = {"top": "top", "t": "top", "front": "top", "f.cu": "top", "f": "top", "toplayer": "top", "bottom": "bottom", "b": "bottom",
         "bot": "bottom", "back": "bottom", "b.cu": "bottom", "bottomlayer": "bottom"}
CONVENTION = ("origin", "y_axis", "units", "rotation", "tolerance")       # the point may be stated part by part instead
KEYS = ("columns", "delimiter", "single_side", "origin", "y_axis", "units", "rotation", "bottom", "point", "derive_from", "tolerance",
        "rotation_tolerance", "rotation_zero", "parts", "groups", "convention", "include", "source")
FIELD_KEYS = {"point": "point", "centre": "offset or derive_from", "rotation_offset": "rotation_offset", "tolerance": "tolerance",
              "rotation_tolerance": "rotation_tolerance"}
_NUM = re.compile(r"([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]{1,2})?) ?(mm|in)?\Z")

__all__ = ["BOTTOM_ROTATION", "DERIVE", "POINTS", "PlacementConfig", "check_position", "check_rows", "parse_origin",
           "parse_placement_config", "validate_params"]


@dataclass
class PlacementConfig:
    columns: dict = field(default_factory=dict)
    delimiter: str | None = None
    single_side: str | None = None
    origin: object = None
    y_axis: str | None = None
    units: str | None = None
    rotation: str | None = None
    mirror_x: bool | None = None
    bottom_rotation: str | None = None
    bottom_offset: str | None = None                  # part_frame | file_frame: see rotation_of
    point: str | None = None
    derive: str | None = None
    tolerance: float | None = None
    rotation_tolerance: float = 0.1
    rotation_tolerance_stated: bool = False
    rotation_zero: bool = False                       # rotation_zero: footprint, for every part no other rule covers
    parts: dict = field(default_factory=dict)         # reference -> Rule
    groups: list = field(default_factory=list)        # Rule, in the order stated
    include: dict = field(default_factory=dict)
    source: str = ""
    convention: Convention | None = None
    frame_from: dict = field(default_factory=dict)    # frame field -> where it is stated

    def missing(self) -> list:
        return [k for k in CONVENTION if getattr(self, k) is None]

    def block(self) -> Rule:
        """The placement block as the last level of every part: the project's defaults."""
        return Rule("placement block", point=self.point, derive=self.derive, rotation_offset=0.0 if self.rotation_zero else None,
                    tolerance=self.tolerance, rotation_tolerance=self.rotation_tolerance, source=self.source)

    def levels(self, fp: Footprint) -> list:
        """The entries that cover a part, level by level, highest precedence first."""
        conv, out = self.convention, [[self.parts[fp.ref]] if fp.ref in self.parts else [],
                                      [g for g in self.groups if g.matches(fp.ref, fp.name)]]
        if conv is not None:
            out += [[conv.parts[fp.ref]] if fp.ref in conv.parts else [], [g for g in conv.groups if g.matches(fp.ref, fp.name)],
                    [conv.default] if conv.default is not None else []]
        return out + [[self.block()]]

    def describe(self) -> dict:
        return {"origin": self.origin, "y_axis": self.y_axis, "units": self.units, "rotation": self.rotation, "point": self.point,
                "derive_from": self.derive, "tolerance_mm": self.tolerance, "rotation_tolerance_deg": self.rotation_tolerance,
                "rotation_zero": "footprint" if self.rotation_zero else None,
                "bottom": {"mirror_x": self.mirror_x, "rotation": self.bottom_rotation, "offset": self.bottom_offset},
                "parts": {r: p.describe() for r, p in sorted(self.parts.items())}, "groups": [g.describe() for g in self.groups],
                "convention": self.convention.describe() if self.convention else None, "frame_from": dict(sorted(self.frame_from.items())),
                "include": self.include}


def parse_placement_config(v, where: str, project=None, files: dict | None = None) -> PlacementConfig:
    """The intent's ``manufacturing.placement``. A convention file it names is read relative to the intent file; its SHA-256 goes
    into ``files``. A frame field or project default stated both here and in the convention file is refused as ambiguous."""
    d = keys(v, where, KEYS)
    c = PlacementConfig()
    c.columns, c.delimiter = table_options(d, where, ALIASES)
    for name, key, allowed in (("single_side", "single_side", ("top", "bottom")), ("point", "point", POINTS),
                               ("derive", "derive_from", tuple(DERIVE))):
        if d.get(key) is not None:
            setattr(c, name, choice(d[key], f"{where}: {key}", allowed))
    for k, x in parse_frame(d, where).items():
        setattr(c, k, x)
        c.frame_from[FRAME_NAMES[k]] = "placement block"
    if d.get("tolerance") is not None:
        c.tolerance = length(d["tolerance"], f"{where}: tolerance", minimum=0)
    if d.get("rotation_tolerance") is not None:
        c.rotation_tolerance = angle(d["rotation_tolerance"], f"{where}: rotation_tolerance", minimum=0)
        c.rotation_tolerance_stated = True
    if d.get("rotation_zero") is not None:
        choice(d["rotation_zero"], f"{where}: rotation_zero", ("footprint",))
        c.rotation_zero = True
    if d.get("source") is not None:
        c.source = text(d["source"], f"{where}: source")
    c.parts = parse_parts(d.get("parts"), f"{where}: parts", "parts", limits=True, convention=False)
    c.groups = parse_groups(d.get("groups"), f"{where}: groups", "group", limits=True, convention=False)
    inc = keys(d.get("include"), f"{where}: include", ("through_hole", "smd", "unspecified", "not_in_bom", "dnp", "exclude", "only"))
    for k, x in inc.items():
        c.include[k] = texts(x, f"{where}: include: {k}") if k in ("exclude", "only") else flag(x, f"{where}: include: {k}")
    if d.get("convention") is not None:
        c.convention = load_convention(project, d["convention"], f"{where}: convention", files)
        _merge(c, where)
    return c


def _merge(c: PlacementConfig, where: str) -> None:
    conv = c.convention
    for k, x in conv.frame.items():
        if getattr(c, k) is not None:
            raise ProjectError(f"{where}: {FRAME_NAMES[k]} is stated here and in the frame of {conv.label}; state it in one place")
        setattr(c, k, x)
        c.frame_from[FRAME_NAMES[k]] = conv.label
    dflt = conv.default
    if dflt is not None:
        for mine, theirs, a, b in (("point", "point", c.point, dflt.point), ("derive_from", "offset or derive_from", c.derive, dflt.get("centre")),
                                   ("rotation_zero", "rotation_offset", c.rotation_zero or None, dflt.rotation_offset)):
            if a is not None and b is not None:
                raise ProjectError(f"{where}: {mine} is stated here and {theirs} in the default of {conv.label}; both say how parts "
                                   "without a rule of their own are placed: state it in one place")


# ---- the file

@dataclass
class Row:
    line: int
    ref: str
    x: float | None            # in file units
    y: float | None
    rot: float | None
    side: str | None
    raw: dict


def read_placement(data: bytes, cfg: PlacementConfig) -> tuple:
    t = read_table(data, "placement file", ALIASES, cfg.columns, cfg.delimiter, ("reference", "x", "y", "rotation"))
    rows = []
    for line, cells in t.rows:
        r = {k: t.cell((line, cells), k) for k in t.cols}

        def num(key, unit, r=r):
            m = _NUM.match(r[key])
            if m is None or (m.group(2) and unit and m.group(2) != unit):
                return None
            v = float(m.group(1))
            return v if abs(v) < 1e7 else None

        unit = {"mm": "mm", "inch": "in"}.get(cfg.units)
        side = cfg.single_side if "side" not in t.cols else SIDES.get(r["side"].lower())
        rows.append(Row(line, r["reference"], num("x", unit), num("y", unit), num("rotation", None), side, r))
    if not rows:
        raise Incomplete("placement file: there are no rows")
    return t, rows


def expected_parts(c: Check, cfg: PlacementConfig, geo: BoardGeometry, parts: dict | None) -> tuple:
    """(refs that need a row, refs where the stated rules do not decide). Every rule is explicit in the intent, except that
    KiCad's own exclusion from position files and DNP are always respected unless dnp is included explicitly."""
    want, open_ = [], []
    inc = cfg.include
    for ref, fp in geo.footprints.items():
        p = parts.get(ref) if parts is not None else None
        if parts is not None and p is None and "board_only" not in fp.attrs and "exclude_from_pos_files" not in fp.attrs:
            c.fail("placement.not_in_netlist", f"{ref} is on the board and not in the netlist", ref)
        if p is not None:
            if p.dnp != fp.dnp:
                c.fail("placement.population_disagrees", f"{ref} is {'do-not-populate' if p.dnp else 'populated'} in the schematic and "
                       f"{'do-not-populate' if fp.dnp else 'populated'} on the board", ref)
            if p.not_in_pos != ("exclude_from_pos_files" in fp.attrs):
                c.fail("placement.exclusion_disagrees", f"{ref}: 'exclude from position files' differs between schematic and board", ref)
        if "exclude_from_pos_files" in fp.attrs or (p is not None and p.not_in_pos):
            continue
        if (fp.dnp or (p is not None and p.dnp)) and not inc.get("dnp", False):
            continue
        if any(fnmatch.fnmatchcase(ref, g) for g in inc.get("exclude", ())):
            continue
        if inc.get("only") and not any(fnmatch.fnmatchcase(ref, g) for g in inc["only"]):
            continue
        need = [fp.mounting] + (["not_in_bom"] if "exclude_from_bom" in fp.attrs or "board_only" in fp.attrs else [])
        answers = [inc.get(k, True if k == "smd" else None) for k in need]
        if False in answers:
            continue
        if None in answers:
            open_.append((ref, need[answers.index(None)]))
            continue
        want.append(ref)
    if parts is not None:
        for ref, p in parts.items():
            if ref not in geo.footprints and not p.dnp and not p.not_in_pos:
                c.fail("placement.not_on_board", f"{ref} is a populated part of the netlist and not on the board", ref)
    return want, open_


ROWS_KEYS = ()


def check_rows(c: Check, params: dict, cfg: PlacementConfig, data: bytes, geo: BoardGeometry, parts: dict | None) -> None:
    t, rows = read_placement(data, cfg)
    want, open_ = expected_parts(c, cfg, geo, parts)
    for key in sorted({k for _, k in open_}):
        refs = sorted(r for r, k in open_ if k == key)
        c.need(f"whether {key.replace('_', ' ')} parts ({', '.join(refs)}) belong in the placement file is not stated "
               f"(manufacturing.placement.include.{key})", *refs)
    undecided = {r for r, _ in open_}
    if parts is None:
        c.caveat("the project names no netlist; population is taken from the board alone")
    if geo.variants or any(p.variants for p in (parts or {}).values()):
        c.caveat("the design has variants; only the default variant is compared")
    seen: dict = {}
    for r in rows:
        if not r.ref:
            c.unsure("placement.row_without_reference", f"line {r.line} has no reference", f"line {r.line}")
            continue
        seen.setdefault(r.ref, []).append(r)
    for ref in want:
        c.compared += 1
        if ref not in seen:
            c.fail("placement.missing", f"{ref} needs placing and has no row", ref)
    for ref, rs in seen.items():
        if len(rs) > 1:
            c.fail("placement.duplicate", f"{ref} has {len(rs)} rows (lines {', '.join(str(r.line) for r in rs)})", ref)
        fp = geo.footprints.get(ref)
        if fp is None:
            c.fail("placement.unknown_reference", f"{ref} has a row and is not on the board", ref)
            continue
        if ref not in want and ref not in undecided:
            why = ("excluded from position files" if "exclude_from_pos_files" in fp.attrs else
                   "do-not-populate" if fp.dnp or (parts and ref in parts and parts[ref].dnp) else "excluded by the stated rules")
            c.fail("placement.unexpected", f"{ref} has a row, but is {why}", ref)
        for r in rs:
            if "side" not in t.cols and cfg.single_side is None:
                c.need("the file has no side column that could be recognised; name it under manufacturing.placement.columns, or state "
                       "single_side")
            elif r.side is None:
                c.unsure("placement.side_unreadable", f"{ref}: the side {r.raw.get('side')!r} is not understood", ref)
            elif r.side != fp.side:
                c.fail("placement.side", f"{ref} is listed on the {r.side}, and is on the {fp.side} of the board", ref)
    _labels(c, t, seen, geo, parts)
    c.scope.update(rows=len(rows), expected=sorted(want), include=dict(cfg.include),
                   dnp=sorted(r for r, f in geo.footprints.items() if f.dnp))
    c.config["placement_rows"] = {"include": cfg.include, "columns": {k: t.header[i] for k, i in t.cols.items()}}


def _labels(c: Check, t: Table, seen: dict, geo: BoardGeometry, parts: dict | None) -> None:
    """Value and package of the rows against the board; other columns are named."""
    def plain(s):
        return re.sub(r"[\s_]+", "_", s.strip())

    for ref, rs in seen.items():
        fp = geo.footprints.get(ref)
        if fp is None:
            continue
        for r in rs:
            v = r.raw.get("value")
            if v is not None and plain(v) != plain(fp.value) and not values_equal(v, fp.value):
                c.fail("placement.value", f"{ref}: the row gives the value {v!r}, the board {fp.value!r}", ref)
            p = r.raw.get("package")
            if p is not None and plain(p) not in (plain(fp.name), plain(fp.name.rsplit(":", 1)[-1])):
                c.fail("placement.package", f"{ref}: the row gives the package {p!r}, the board {fp.name!r}", ref)
    other_columns(c, t, "placement", "placement", False)


# ---- positions

LOCATIONS = {"anchor": "footprint anchor", "pad_centre": "centre of the numbered pads", "offset": "stated offset",
             "fab_outline": "F.Fab outline centre", "courtyard": "courtyard centre"}


def point_of(res: Resolved, fp: Footprint) -> tuple:
    """(board point, None, location) the row must give for this part, or (None, what is missing, location). ``point``: no level
    states which point it is; ``information``: a body centre, and not how to find it."""
    point = res.values.get("point")
    if point is None:
        return None, "point", ""
    if point == "anchor":
        return (fp.x, fp.y), None, LOCATIONS["anchor"]
    if point == "pad_centre":
        p = fp.pad_centre()
        return p, None if p else "the footprint has no numbered pads", LOCATIONS["pad_centre"]
    centre = res.values.get("centre")
    if centre is None:
        return None, "information", ""
    if centre[0] == "offset":
        return fp.stated(*centre[1]), None, LOCATIONS["offset"]
    p = fp.box_centre(DERIVE[centre[1]])
    return p, None if p else f"the footprint has no usable {centre[1].replace('_', ' ')}", LOCATIONS[centre[1]]


def in_frame(cfg: PlacementConfig, fp: Footprint, origin, point) -> tuple:
    x, y = point[0] - origin[0], point[1] - origin[1]
    if cfg.y_axis == "up":
        y = -y
    if fp.side == "bottom" and cfg.mirror_x:
        x = -x
    return x, y


def _flip(cfg: PlacementConfig, fp: Footprint):
    """The bottom rule as a function of an angle; the identity on the top and for as_stored."""
    if fp.side != "bottom":
        return lambda a: a
    return {"negated": lambda a: -a, "mirrored": lambda a: 180 - a}.get(cfg.bottom_rotation, lambda a: a)


def rotation_of(cfg: PlacementConfig, fp: Footprint, offset: float) -> float:
    """The rotation the row must give: KiCad's angle and the assembler's zero-rotation offset, read for a bottom part by the stated
    bottom rule. bottom.offset part_frame adds the offset before the rule (it turns with the part when flipped), file_frame after it;
    the two agree unless ``offset_order_matters``."""
    flip = _flip(cfg, fp)
    a = flip(fp.rot + offset) if cfg.bottom_offset == "part_frame" else flip(fp.rot) + offset
    return (a if cfg.rotation == "ccw" else -a) % 360


def offset_order_matters(cfg: PlacementConfig, fp: Footprint, offset: float) -> bool:
    """Negated: -(a + o) against -a + o; mirrored: 180 - (a + o) against 180 - a + o. Both differ by 2 o: by nothing for offsets of
    0 and 180 deg, by half a turn for 90 and 270. As stored, the order never matters."""
    return fp.side == "bottom" and cfg.bottom_rotation in ("negated", "mirrored") and abs(angle_diff(2 * offset, 0)) > EPS


def angle_diff(a: float, b: float) -> float:
    return (a - b + 180) % 360 - 180


def _candidates(fp: Footprint) -> dict:
    return {k: v for k, v in (("the footprint anchor", (fp.x, fp.y)), ("the pad centre", fp.pad_centre()),
                              ("the F.Fab outline centre", fp.box_centre("Fab")),
                              ("the courtyard centre", fp.box_centre("CrtYd"))) if v}


@dataclass(eq=False)
class _Part:
    """One row compared with its part: what the resolved convention expects, what the file gives (frame coordinates, mm)."""

    row: Row
    fp: Footprint
    res: Resolved
    actual: tuple
    expected: tuple | None = None       # None: the position is not compared
    location: str = ""
    rot: float | None = None            # expected rotation; None: not compared
    near_anchor: float | None = None    # mm between the stated point and the anchor, where the tolerance cannot tell them apart

    @property
    def tol(self) -> float:
        return self.res.values["tolerance"]

    @property
    def rtol(self) -> float:
        return self.res.values["rotation_tolerance"]

    @property
    def dist(self) -> float:
        return math.hypot(self.actual[0] - self.expected[0], self.actual[1] - self.expected[1])

    @property
    def drot(self) -> float:
        return angle_diff(self.row.rot, self.rot)


POSITION_KEYS = ("parts",)


def check_position(c: Check, params: dict, cfg: PlacementConfig, data: bytes, geo: BoardGeometry, parts: dict | None) -> None:
    missing = cfg.missing()
    if missing:
        c.need(f"the convention of the placement file is not stated: manufacturing.placement needs {', '.join(missing)}"
               + (f" (the frame may also come from {cfg.convention.label})" if cfg.convention else "")
               + ". Origin, axes, units and the reference point are the assembler's to define and are not guessed")
        return
    try:
        origin = geo.origin(cfg.origin)
    except LoadError as e:
        c.need(f"the stated origin cannot be used: {e}")
        return
    t, rows = read_placement(data, cfg)
    only = texts(params["parts"], "parts") if params.get("parts") is not None else None
    if only is not None:
        c.caveat(f"only {', '.join(only)} were compared")
    scale = 25.4 if cfg.units == "inch" else 1.0
    c.caveat(f"columns of the file not compared here: {', '.join(h for i, h in enumerate(t.header) if i not in [t.cols[k] for k in ('reference', 'x', 'y', 'rotation')])}"
             if len(t.header) > 4 else "no other columns in the file")
    if cfg.include.get("only"):
        c.caveat("include.only decides which parts need a row (mfg.placement_rows); it does not limit the rows compared here, which the "
                 "requirement's parts does")
    items: list = []
    for r in rows:
        fp = geo.footprints.get(r.ref)
        if only is not None and r.ref not in only:
            continue
        if fp is None:
            c.fail("placement.unknown_reference", f"{r.ref or 'a row without a reference'} (line {r.line}) is not on the board", r.ref)
            continue
        if None in (r.x, r.y, r.rot):
            c.unsure("placement.unreadable_row", f"{r.ref}: x {r.raw['x']!r}, y {r.raw['y']!r}, rotation {r.raw['rotation']!r} cannot be "
                     f"read as numbers in {cfg.units} and degrees", r.ref)
            continue
        if fp.side == "bottom" and (cfg.mirror_x is None or cfg.bottom_rotation is None):
            c.need(f"{r.ref} is on the bottom, and how the file gives bottom parts is not stated (manufacturing.placement.bottom: "
                   "mirror_x, rotation)", r.ref)
            continue
        it = _Part(r, fp, resolve(cfg.levels(fp)), (r.x * scale, r.y * scale))
        items.append(it)
        if it.res.clashes:
            for name, stating in it.res.clashes:
                who = " and ".join(f"{rule.where} ({show(name, v)})" for v, rule in stating)
                c.need(f"{r.ref} ({fp.name}): {who} cover it and state {FIELD_KEYS[name]} differently, so the part is not compared; "
                       f"state {FIELD_KEYS[name]} for {r.ref} under manufacturing.placement.parts, or make the groups' match exclusive", r.ref)
            continue
        p, why, it.location = point_of(it.res, fp)
        if p is not None:
            it.expected = in_frame(cfg, fp, origin, p)
        elif why == "point":
            c.need(f"{r.ref} ({fp.name}): the point the file gives for this part is not established; state point for the part or a group, "
                   "a convention-file entry, or point in the placement block", r.ref)
        elif why == "information":
            cand = ", ".join(f"{k} ({_xy(in_frame(cfg, fp, origin, v))})" for k, v in _candidates(fp).items())
            c.need(f"{r.ref}: the file must give the body centre, and where that is has not been stated (an offset from the footprint "
                   f"origin, or derive_from). The assembler's or manufacturer's drawing decides; candidates from the footprint, for "
                   f"information: {cand}; the row gives ({_xy(it.actual)})", r.ref)
        else:
            c.unsure("placement.no_reference_point", f"{r.ref}: {why}", r.ref)
        offset = it.res.values.get("rotation_offset")
        if offset is None:
            c.need(f"{r.ref} ({fp.name}): the assembler's zero rotation is not established; state rotation_offset for the part or a group, "
                   "a convention-file entry, or rotation_zero: footprint", r.ref)
        elif cfg.bottom_offset is None and offset_order_matters(cfg, fp, offset):
            c.need(f"{r.ref} is on the bottom with a zero-rotation offset of {offset:g} deg; how the offset combines with the bottom rule is "
                   "not stated (manufacturing.placement.bottom.offset: part_frame | file_frame)", r.ref)
        else:
            it.rot = rotation_of(cfg, fp, offset)
    listed = {r.ref for r in rows}
    quiet = Check("x")
    want, _ = expected_parts(quiet, cfg, geo, parts)
    stated_absent = sorted(x for x in cfg.parts if x not in geo.footprints and (only is None or x in only))
    for ref in stated_absent:
        c.fail("placement.stated_part_absent", f"the intent states a placement rule for {ref}, which is not on the board", ref)
    absent = sorted(x for x in (only if only is not None else want) if x not in listed and x not in stated_absent)
    if absent:
        c.need(f"no row to compare for {', '.join(absent)}", *absent)
    done = [it for it in items if it.expected is not None]
    turned = [it for it in items if it.rot is not None]
    c.compared += sum(1 for it in items if it.expected is not None or it.rot is not None)
    bad = [it for it in done if it.dist > it.tol + EPS]
    badrot = [it for it in turned if abs(it.drot) > it.rtol + EPS]
    # the tolerances actually applied: the largest, and every one where they differ (the block's alone when nothing was compared)
    tols, rtols = sorted({it.tol for it in done}) or [cfg.tolerance], sorted({it.rtol for it in turned}) or [cfg.rotation_tolerance]
    c.limits = {"tolerance_mm": tols[-1], "rotation_tolerance_deg": rtols[-1], **({"tolerances_mm": tols} if len(tols) > 1 else {}),
                **({"rotation_tolerances_deg": rtols} if len(rtols) > 1 else {})}
    whole = _whole_file(c, cfg, geo, origin, done, bad)
    for it in bad:
        c.fail("placement.position", _position_message(cfg, it, whole or _explain(cfg, it, origin)), it.row.ref)
    for it in badrot:
        c.fail("placement.rotation", _rotation_message(cfg, it), it.row.ref)
    _whole_rotation(c, turned, badrot)
    if done:        # tolerances may differ from part to part: say whose error it is and what it is judged against
        w = max(done, key=lambda it: it.dist)
        c.measure("largest_position_error", round(w.dist, 6), "mm", f"{w.row.ref}, tolerance {w.tol:g} mm ({_limit_from(cfg, w, 'tolerance')[0]})")
    if turned:
        w = max(turned, key=lambda it: abs(it.drot))
        c.measure("largest_rotation_error", round(abs(w.drot), 6), "deg",
                  f"{w.row.ref}, tolerance {w.rtol:g} deg ({_limit_from(cfg, w, 'rotation_tolerance')[0]})")
    for it in done:
        fab = it.fp.box_centre("Fab")
        if it.location == LOCATIONS["offset"] and fab and math.dist(in_frame(cfg, it.fp, origin, fab), it.expected) > max(it.tol, 0.01):
            c.caveat(f"{it.row.ref}: the stated body-centre offset differs from the centre of the footprint's F.Fab outline "
                     f"({_xy(in_frame(cfg, it.fp, origin, fab))}); confirm the offset against the part's drawing")
    _near_anchor(c, cfg, origin, done)
    _status_caveats(c, items)
    failed = set(bad) | set(badrot)
    c.scope.update(rows=sorted((_record(cfg, it, it in failed) for it in items), key=lambda x: x["ref"]), file_rows=len(rows),
                   parts=sorted(it.row.ref for it in items if it.expected is not None or it.rot is not None),
                   points={it.row.ref: (cfg.parts[it.row.ref].source or "stated for this part") for it in done if it.row.ref in cfg.parts},
                   frame=_frame(cfg, None), convention=cfg.convention.describe() if cfg.convention else None)
    c.config["placement"] = {**cfg.describe(), "origin_mm": origin, "columns": {k: t.header[i] for k, i in t.cols.items()}}
    c.caveat("compares the file with the board under the stated convention; that the assembler works to that convention is not "
             "established here")


def _xy(p) -> str:
    return f"{p[0]:.4f}, {p[1]:.4f}"


def _near_anchor(c: Check, cfg: PlacementConfig, origin, done: list) -> None:
    """Parts whose stated point is not the anchor but lies within the tolerance of it: a row at the anchor (KiCad's own export) would
    pass for them. Reported, not judged: the tolerance is the requirement author's."""
    near = []
    for it in done:
        if it.res.values.get("point") != "anchor":
            d = math.dist(in_frame(cfg, it.fp, origin, (it.fp.x, it.fp.y)), it.expected)
            if EPS < d <= it.tol + EPS:
                it.near_anchor = d
                near.append(f"{it.row.ref}: the footprint anchor lies {d:.4g} mm from the stated point, within the {it.tol:g} mm tolerance")
    if near:
        c.caveat("; ".join(near) + ", so a row at the anchor would pass")


def _frame(cfg: PlacementConfig, fp: Footprint | None) -> dict:
    """The frame the rows are read in; the bottom rules only for a bottom part (fp None: all of it)."""
    out = {"origin": cfg.origin, "y_axis": cfg.y_axis, "units": cfg.units, "rotation": cfg.rotation}
    if fp is None or fp.side == "bottom":
        out["bottom"] = {"mirror_x": cfg.mirror_x, "rotation": cfg.bottom_rotation, "offset": cfg.bottom_offset}
    return out


def _frame_text(cfg: PlacementConfig, fp: Footprint) -> str:
    o = cfg.origin if isinstance(cfg.origin, str) else f"({cfg.origin[0]:g}, {cfg.origin[1]:g}) of the board file"
    out = f"frame: origin {o}, y axis {cfg.y_axis}, {cfg.units}, rotation {cfg.rotation}"
    if fp.side == "bottom":
        out += f"; bottom: x {'mirrored' if cfg.mirror_x else 'not mirrored'}, rotation {cfg.bottom_rotation.replace('_', ' ')}"
        if cfg.bottom_offset:
            out += f", offset in the {cfg.bottom_offset.replace('_', ' ')}"
    return out


def _limit_from(cfg: PlacementConfig, it: _Part, name: str) -> tuple:
    """(where the tolerance ``name`` comes from, its source text)."""
    rule = it.res.rules[name]
    if rule.where == "placement block" and name == "rotation_tolerance" and not cfg.rotation_tolerance_stated:
        return "default", ""
    return rule.where, rule.source


def _limit_text(cfg: PlacementConfig, it: _Part, name: str, unit: str) -> str:
    where, source = _limit_from(cfg, it, name)
    how = "the default; rotation_tolerance is not stated" if where == "default" else where + (f": {source}" if source else "")
    return f"the tolerance of {it.res.values[name]:g} {unit} ({how})"


def _point_from(it: _Part) -> str:
    point, centre = it.res.rules.get("point"), it.res.rules.get("centre")
    out = point.where if point else ""
    if centre is not None and centre is not point:
        out += f"; {show('centre', it.res.values['centre'])} from {centre.where}"
    return out


def _rotation_how(cfg: PlacementConfig, it: _Part) -> str:
    """How the expected rotation follows from KiCad's: the bottom rule, the zero-rotation offset and where it is stated."""
    fp, rule = it.fp, it.res.rules["rotation_offset"]
    offset = f"zero-rotation offset {it.res.values['rotation_offset']:g} deg ({rule.where}{', ' + rule.status if rule.status != 'user' else ''})"
    if fp.side != "bottom" or cfg.bottom_rotation == "as_stored":
        out = f"KiCad {fp.rot:g} deg, {offset}"
    else:
        flip = "negated" if cfg.bottom_rotation == "negated" else "subtracted from 180 deg"
        out = (f"KiCad {fp.rot:g} deg and the {offset}, then {flip} for the bottom" if cfg.bottom_offset == "part_frame" else
               f"KiCad {fp.rot:g} deg, {flip} for the bottom, then the {offset}")
    return out + (", taken clockwise" if cfg.rotation == "cw" else "")


def _position_message(cfg: PlacementConfig, it: _Part, why: str) -> str:
    a, e = it.actual, it.expected
    rot = f"{it.rot:g} deg" if it.rot is not None else "rotation not established"
    return (f"{it.row.ref}: the row gives ({_xy(a)}) mm, {it.row.rot:g} deg; expected ({_xy(e)}) mm ({it.location}, {_point_from(it)}), "
            f"{rot}; off by ({_r(a[0] - e[0]):+.4g}, {_r(a[1] - e[1]):+.4g}) mm, {it.dist:.4g} mm against {_limit_text(cfg, it, 'tolerance', 'mm')}; "
            f"{_frame_text(cfg, it.fp)}; {why}")


def _rotation_message(cfg: PlacementConfig, it: _Part) -> str:
    d = it.drot
    note = f"off by {d:+.4g} deg against {_limit_text(cfg, it, 'rotation_tolerance', 'deg')}"
    if abs(d) > 1 and abs(d / 90 - round(d / 90)) < 1e-3:
        note += " (a quarter-turn multiple: another zero-rotation convention, or the part is turned)"
    elif abs(angle_diff(it.row.rot, -it.rot)) <= it.rtol + EPS:
        note += " (fits the opposite direction of rotation)"
    at = f"({_xy(it.expected)}) mm" if it.expected is not None else "a position that is not compared"
    return (f"{it.row.ref}: the row gives {it.row.rot:g} deg at ({_xy(it.actual)}) mm; expected {it.rot:g} deg ({_rotation_how(cfg, it)}) "
            f"at {at}; {note}; {_frame_text(cfg, it.fp)}")


def _once(rules) -> list:
    out: list = []
    for r in rules:
        if not any(r is x for x in out):
            out.append(r)
    return out


def _used(it: _Part) -> dict:
    """aspect -> the entries its convention rests on."""
    return {"point": _once(it.res.rules[k] for k in ("point", "centre") if k in it.res.rules),
            "rotation": [it.res.rules["rotation_offset"]] if "rotation_offset" in it.res.rules else []}


def _status_caveats(c: Check, items: list) -> None:
    """One caveat for the parts whose convention rests on the author's word, one for derived ones, one per document."""
    user, derived, docs = set(), set(), {}
    for it in items:
        for rules in _used(it).values():
            for rule in rules:
                if rule.status == "documented":
                    docs.setdefault(rule.reference, set()).add(it.row.ref)
                else:
                    (user if rule.status == "user" else derived).add(it.row.ref)
    if user:
        c.caveat(f"the placement convention of {', '.join(sorted(user))} rests on the requirement author's own statement (status user), "
                 "not on a document of the assembler")
    if derived:
        c.caveat(f"the placement convention of {', '.join(sorted(derived))} is derived (status derived), not taken from a document of the "
                 "assembler")
    for ref_text, refs in sorted(docs.items()):
        c.caveat(f"placement convention documented in {ref_text}: {', '.join(sorted(refs))}")


def _record(cfg: PlacementConfig, it: _Part, failed: bool) -> dict:
    """What was compared for one part, with where every number comes from."""
    res, used, e = it.res, _used(it), it.expected
    compared = [k for k, v in (("position", e), ("rotation", it.rot)) if v is not None]
    tol_from, tol_source = _limit_from(cfg, it, "tolerance") if "tolerance" in res.rules else (None, "")
    rtol_from, rtol_source = _limit_from(cfg, it, "rotation_tolerance") if "rotation_tolerance" in res.rules else (None, "")
    rules = _once(used["point"] + used["rotation"])
    point_status = res.status("point", "centre") if res.values.get("point") == "body_centre" else res.status("point")
    out = {
        "ref": it.row.ref, "footprint": it.fp.name, "side": it.fp.side,
        "expected": {"x": None if e is None else _r(e[0]), "y": None if e is None else _r(e[1]), "rotation": _r(it.rot)},
        "observed": {"x": _r(it.actual[0]), "y": _r(it.actual[1]), "rotation": it.row.rot},
        "error": {"position_mm": None if e is None else _r(it.dist), "dx_mm": None if e is None else _r(it.actual[0] - e[0]),
                  "dy_mm": None if e is None else _r(it.actual[1] - e[1]), "rotation_deg": None if it.rot is None else _r(it.drot)},
        "tolerance": {"position_mm": res.values.get("tolerance"), "rotation_deg": res.values.get("rotation_tolerance"), "from": tol_from,
                      "source": tol_source, "rotation_from": rtol_from, "rotation_source": rtol_source},
        "indistinct_from_anchor_mm": _r(it.near_anchor),        # the anchor is within the tolerance of the stated point: see _near_anchor
        "frame": _frame(cfg, it.fp),
        "convention": {"point": res.values.get("point"), "location": it.location or None, "point_from": _point_from(it) or None,
                       "point_status": point_status, "rotation_offset": res.values.get("rotation_offset"),
                       "rotation_from": res.rules["rotation_offset"].where if "rotation_offset" in res.rules else None,
                       "rotation_status": res.status("rotation_offset"),
                       "source": "; ".join(dict.fromkeys(x.source for x in rules if x.source)),
                       "reference": "; ".join(dict.fromkeys(x.reference for x in rules if x.reference))},
        "compared": compared,
        "result": "fail" if failed else "pass" if len(compared) == 2 else "not compared",
    }
    if res.clashes:
        out["clashes"] = [{"field": FIELD_KEYS[name], "entries": [rule.where for _, rule in stating]} for name, stating in res.clashes]
    return out


def _r(v):
    return None if v is None else round(v, 6) + 0.0      # + 0.0: no negative zero in the report


def _explain(cfg: PlacementConfig, it: _Part, origin) -> str:
    fp, e, a = it.fp, it.expected, it.actual
    tol = it.tol + EPS
    for name, p in _candidates(fp).items():
        if math.dist(in_frame(cfg, fp, origin, p), a) <= tol:
            extra = " (the footprint origin, often pin 1, where another point is required)" if "anchor" in name else ""
            return f"equals {name}{extra}"
    for name, q in (("the mirrored y", (e[0], -e[1])), ("the mirrored x", (-e[0], e[1])), ("exchanged x and y", (e[1], e[0])),
                    ("a unit factor of 25.4", (e[0] * 25.4, e[1] * 25.4)), ("a unit factor of 1/25.4", (e[0] / 25.4, e[1] / 25.4))):
        if math.dist(q, a) <= tol:
            return f"fits {name}"
    if it.location == LOCATIONS["offset"]:
        ox, oy = it.res.values["centre"][1]
        for name, (dx, dy) in (("mirrored in y", (ox, -oy)), ("mirrored in x", (-ox, oy))):
            if math.dist(in_frame(cfg, fp, origin, fp.stated(dx, dy)), a) <= tol:
                return f"fits the stated offset {name}"
        for turn in (90, 180, 270):
            dx, dy = rotate(ox, oy, turn)
            if math.dist(in_frame(cfg, fp, origin, fp.stated(dx, dy)), a) <= tol:
                return f"fits the stated offset turned by {turn} deg"
    return "no common cause recognised"


def _whole_file(c: Check, cfg: PlacementConfig, geo: BoardGeometry, origin, done, bad) -> str:
    """If one other convention explains the file as a whole, say so once. The stated convention is violated either way. Every row
    is judged with its own tolerance."""
    if len(done) < 3 or len(bad) < 2:
        return ""
    tols = [it.tol + EPS for it in done]
    best = None
    points = {"stated": {i: it.expected for i, it in enumerate(done)}}
    for name in ("the footprint anchor", "the pad centre", "the F.Fab outline centre"):
        points[name] = {i: in_frame(cfg, it.fp, origin, _candidates(it.fp).get(name, (it.fp.x, it.fp.y))) for i, it in enumerate(done)}
    origins = {}
    for name in ("page", "drill_origin", "lower_left"):
        try:
            o = geo.origin(name)
        except LoadError:
            continue
        s = (origin[0] - o[0], origin[1] - o[1])
        origins[name] = (s[0], -s[1] if cfg.y_axis == "up" else s[1])
    for cost_p, (pname, pts) in enumerate(points.items()):
        for cost_t, (tname, f) in enumerate((("", lambda x, y: (x, y)), ("the opposite y axis", lambda x, y: (x, -y)),
                                             ("a mirrored x axis", lambda x, y: (-x, y)), ("exchanged x and y", lambda x, y: (y, x)),
                                             ("mirrored x and y axes", lambda x, y: (-x, -y)))):
            for cost_u, (uname, k) in enumerate((("", 1.0), ("values 25.4 times too large", 25.4),
                                                 ("values 25.4 times too small", 1 / 25.4))):
                for shifted in (False, True):
                    if not (cost_p or cost_t or cost_u or shifted):
                        continue
                    d = []
                    for i, it in enumerate(done):
                        x, y = f(*pts[i])
                        d.append((it.actual[0] / k - x, it.actual[1] / k - y))
                    s = (statistics.median(v[0] for v in d), statistics.median(v[1] for v in d)) if shifted else (0.0, 0.0)
                    n = sum(math.hypot(v[0] - s[0], v[1] - s[1]) <= (max(t, t / k) if k < 1 else t) for v, t in zip(d, tols))
                    if n * 3 < len(done) * 2 or n <= len(done) - len(bad):
                        continue
                    cost = (bool(cost_p) + bool(cost_t) + bool(cost_u) + shifted, cost_p, cost_t, cost_u)
                    if best is None or (-n, cost) < best[0]:
                        what = [x for x in (tname, uname, f"{pname} as the reference point" if cost_p else "") if x]
                        if shifted:
                            o = next((f"the {m.replace('_', ' ')} as origin" for m, v in origins.items() if math.dist(v, s) <= min(tols)), None)
                            what.append(o or f"a constant shift of ({s[0]:+.4f}, {s[1]:+.4f}) mm")
                        best = ((-n, cost), n, ", ".join(what))
    if best is None:
        return ""
    _, n, what = best
    if n == len(done):
        c.fail("placement.convention", f"all {n} rows are consistent with a different convention: {what}. The file does not follow the "
               "stated convention")
        return f"the whole file fits {what}"
    c.info("placement.convention", f"{n} of {len(done)} rows fit {what}")
    return f"{n} of {len(done)} rows fit {what}"


def _whole_rotation(c: Check, done, badrot) -> None:
    """``done``: the rows whose rotation is compared, each with its own tolerance."""
    if len(done) < 3 or len(badrot) < 2:
        return
    if all(abs(angle_diff(it.row.rot, -it.rot)) <= it.rtol + EPS for it in done):
        c.info("placement.rotation_convention", "all rotations fit the opposite direction of rotation")
    d = done[0].drot
    if all(abs(angle_diff(it.row.rot - d, it.rot)) <= it.rtol + EPS for it in done):
        c.info("placement.rotation_convention", f"all rotations are off by the same {d:+.4g} deg")


def validate_params(kind: str, params: dict, where: str) -> None:
    keys(params, where, ROWS_KEYS if kind == "mfg.placement_rows" else POSITION_KEYS)
    if params.get("parts") is not None:
        texts(params["parts"], f"{where}: parts")
