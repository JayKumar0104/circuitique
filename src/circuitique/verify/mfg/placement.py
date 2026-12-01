"""Placement (pick-and-place) file against the actual board, under a convention stated in the intent."""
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
from .common import EPS, Check, Incomplete, angle, choice, flag, keys, length, lengths, ref_map, text, texts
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
POINTS = ("anchor", "body_centre", "pad_centre")
DERIVE = {"fab_outline": "Fab", "courtyard": "CrtYd"}
BOTTOM_ROTATION = ("as_stored", "negated", "mirrored")
CONVENTION = ("origin", "y_axis", "units", "rotation", "point", "tolerance")
_NUM = re.compile(r"([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]{1,2})?) ?(mm|in)?\Z")


@dataclass
class PartRule:
    point: str | None = None
    derive: str | None = None
    offset: tuple | None = None
    rotation_offset: float = 0.0
    source: str = ""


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
    point: str | None = None
    derive: str | None = None
    tolerance: float | None = None
    rotation_tolerance: float = 0.1
    parts: dict = field(default_factory=dict)
    include: dict = field(default_factory=dict)

    def missing(self) -> list:
        return [k for k in CONVENTION if getattr(self, k) is None]

    def describe(self) -> dict:
        return {"origin": self.origin, "y_axis": self.y_axis, "units": self.units, "rotation": self.rotation, "point": self.point,
                "derive_from": self.derive, "tolerance_mm": self.tolerance, "rotation_tolerance_deg": self.rotation_tolerance,
                "bottom": {"mirror_x": self.mirror_x, "rotation": self.bottom_rotation},
                "parts": {r: {"point": p.point, "derive_from": p.derive, "offset": p.offset, "rotation_offset": p.rotation_offset}
                          for r, p in sorted(self.parts.items())},
                "include": self.include}


def parse_origin(v, where: str):
    if v is None or v in ("page", "drill_origin", "lower_left"):
        return v
    if isinstance(v, list):
        return lengths(v, where, 2)
    raise ProjectError(f"{where}: expected page, drill_origin, lower_left or [x, y] in board file coordinates (mm)")


def parse_placement_config(v, where: str) -> PlacementConfig:
    d = keys(v, where, ("columns", "delimiter", "single_side", "origin", "y_axis", "units", "rotation", "bottom", "point", "derive_from",
                        "tolerance", "rotation_tolerance", "parts", "include", "source"))
    c = PlacementConfig()
    c.columns, c.delimiter = table_options(d, where, ALIASES)
    for name, key, allowed in (("single_side", "single_side", ("top", "bottom")), ("y_axis", "y_axis", ("up", "down")),
                               ("units", "units", ("mm", "inch")), ("rotation", "rotation", ("ccw", "cw")),
                               ("point", "point", POINTS), ("derive", "derive_from", tuple(DERIVE))):
        if d.get(key) is not None:
            setattr(c, name, choice(d[key], f"{where}: {key}", allowed))
    c.origin = parse_origin(d.get("origin"), f"{where}: origin")
    if d.get("tolerance") is not None:
        c.tolerance = length(d["tolerance"], f"{where}: tolerance", minimum=0)
    if d.get("rotation_tolerance") is not None:
        c.rotation_tolerance = angle(d["rotation_tolerance"], f"{where}: rotation_tolerance", minimum=0)
    b = keys(d.get("bottom"), f"{where}: bottom", ("mirror_x", "rotation"))
    if b.get("mirror_x") is not None:
        c.mirror_x = flag(b["mirror_x"], f"{where}: bottom: mirror_x")
    if b.get("rotation") is not None:
        c.bottom_rotation = choice(b["rotation"], f"{where}: bottom: rotation", BOTTOM_ROTATION)
    c.parts = ref_map(d.get("parts"), f"{where}: parts", _part_rule)
    inc = keys(d.get("include"), f"{where}: include", ("through_hole", "smd", "unspecified", "not_in_bom", "dnp", "exclude", "only"))
    for k, x in inc.items():
        c.include[k] = texts(x, f"{where}: include: {k}") if k in ("exclude", "only") else flag(x, f"{where}: include: {k}")
    return c


def _part_rule(d, w: str) -> PartRule:
    d = keys(d, w, ("point", "derive_from", "offset", "rotation_offset", "source"))
    r = PartRule(source=text(d["source"], f"{w}: source") if d.get("source") is not None else "")
    if d.get("point") is not None:
        r.point = choice(d["point"], f"{w}: point", POINTS)
    if d.get("derive_from") is not None:
        r.derive = choice(d["derive_from"], f"{w}: derive_from", tuple(DERIVE))
    if d.get("offset") is not None:
        r.offset = lengths(d["offset"], f"{w}: offset", 2)
    if d.get("rotation_offset") is not None:
        r.rotation_offset = angle(d["rotation_offset"], f"{w}: rotation_offset")
    if r.offset is not None and (r.derive is not None or r.point in ("anchor", "pad_centre")):
        raise ProjectError(f"{w}: an offset goes with point: body_centre, and excludes derive_from")
    if not any((r.point, r.derive, r.offset is not None, r.rotation_offset)):
        raise ProjectError(f"{w}: states nothing")
    return r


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

def point_of(cfg: PlacementConfig, fp: Footprint) -> tuple:
    """(board point, None) the row must give for this part, or (None, what is missing)."""
    rule = cfg.parts.get(fp.ref, PartRule())
    point = "body_centre" if rule.offset is not None or (rule.derive and not rule.point) else (rule.point or cfg.point)
    if point == "anchor":
        return (fp.x, fp.y), None
    if point == "pad_centre":
        p = fp.pad_centre()
        return p, None if p else "the footprint has no numbered pads"
    if rule.offset is not None:
        return fp.stated(*rule.offset), None
    derive = rule.derive or cfg.derive
    if derive is None:
        return None, "information"
    p = fp.box_centre(DERIVE[derive])
    return p, None if p else f"the footprint has no usable {derive.replace('_', ' ')}"


def in_frame(cfg: PlacementConfig, fp: Footprint, origin, point) -> tuple:
    x, y = point[0] - origin[0], point[1] - origin[1]
    if cfg.y_axis == "up":
        y = -y
    if fp.side == "bottom" and cfg.mirror_x:
        x = -x
    return x, y


def rotation_of(cfg: PlacementConfig, fp: Footprint) -> float:
    a = fp.rot
    if fp.side == "bottom":
        a = {"negated": -a, "mirrored": 180 - a}.get(cfg.bottom_rotation, a)
    a += cfg.parts.get(fp.ref, PartRule()).rotation_offset
    return (a if cfg.rotation == "ccw" else -a) % 360


def angle_diff(a: float, b: float) -> float:
    return (a - b + 180) % 360 - 180


def _candidates(fp: Footprint) -> dict:
    return {k: v for k, v in (("the footprint anchor", (fp.x, fp.y)), ("the pad centre", fp.pad_centre()),
                              ("the F.Fab outline centre", fp.box_centre("Fab")),
                              ("the courtyard centre", fp.box_centre("CrtYd"))) if v}


POSITION_KEYS = ("parts",)


def check_position(c: Check, params: dict, cfg: PlacementConfig, data: bytes, geo: BoardGeometry, parts: dict | None) -> None:
    missing = cfg.missing()
    if missing:
        c.need(f"the convention of the placement file is not stated: manufacturing.placement needs {', '.join(missing)}. Origin, axes, "
               "units and the reference point are the assembler's to define and are not guessed")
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
    c.limits = {"tolerance_mm": cfg.tolerance, "rotation_tolerance_deg": cfg.rotation_tolerance}
    c.caveat(f"columns of the file not compared here: {', '.join(h for i, h in enumerate(t.header) if i not in [t.cols[k] for k in ('reference', 'x', 'y', 'rotation')])}"
             if len(t.header) > 4 else "no other columns in the file")
    done: list = []                       # (row, fp, expected xy, actual xy mm, expected rot)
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
        p, why = point_of(cfg, fp)
        if p is None:
            cand = ", ".join(f"{k} ({_xy(in_frame(cfg, fp, origin, v))})" for k, v in _candidates(fp).items())
            if why == "information":
                c.need(f"{r.ref}: the file must give the body centre, and where that is has not been stated (an offset from the footprint "
                       f"origin, or derive_from). The assembler's or manufacturer's drawing decides; candidates from the footprint, for "
                       f"information: {cand}; the row gives ({_xy((r.x * scale, r.y * scale))})", r.ref)
            else:
                c.unsure("placement.no_reference_point", f"{r.ref}: {why}", r.ref)
            continue
        done.append((r, fp, in_frame(cfg, fp, origin, p), (r.x * scale, r.y * scale), rotation_of(cfg, fp)))
    listed = {r.ref for r in rows}
    quiet = Check("x")
    want, _ = expected_parts(quiet, cfg, geo, parts)
    stated_absent = sorted(x for x in cfg.parts if x not in geo.footprints and (only is None or x in only))
    for ref in stated_absent:
        c.fail("placement.stated_part_absent", f"the intent states a placement rule for {ref}, which is not on the board", ref)
    absent = sorted(x for x in (only if only is not None else want) if x not in listed and x not in stated_absent)
    if absent:
        c.need(f"no row to compare for {', '.join(absent)}", *absent)
    bad, badrot = [], []
    for item in done:
        r, fp, e, a, rot = item
        c.compared += 1
        if math.hypot(a[0] - e[0], a[1] - e[1]) > cfg.tolerance + EPS:
            bad.append(item)
        if abs(angle_diff(r.rot, rot)) > cfg.rotation_tolerance + EPS:
            badrot.append(item)
    whole = _whole_file(c, cfg, geo, origin, done, bad)
    for r, fp, e, a, _rot in bad:
        c.fail("placement.position", f"{r.ref}: the row gives ({_xy(a)}) mm, expected ({_xy(e)}) mm, off by "
               f"({a[0] - e[0]:+.4g}, {a[1] - e[1]:+.4g}); {whole or _explain(cfg, fp, origin, e, a)}", r.ref)
    for r, fp, _e, _a, rot in badrot:
        d = angle_diff(r.rot, rot)
        note = f"off by {d:+.4g} deg"
        if abs(d) > 1 and abs(d / 90 - round(d / 90)) < 1e-3:
            note += " (a quarter-turn multiple: another zero-rotation convention, or the part is turned)"
        elif abs(angle_diff(r.rot, -rot)) <= cfg.rotation_tolerance + EPS:
            note += " (fits the opposite direction of rotation)"
        c.fail("placement.rotation", f"{r.ref}: the row gives {r.rot:g} deg, expected {rot:g} deg; {note}", r.ref)
    _whole_rotation(c, cfg, done, badrot)
    if done:
        c.measure("largest_position_error", round(max(math.hypot(a[0] - e[0], a[1] - e[1]) for _, _, e, a, _ in done), 6), "mm")
        c.measure("largest_rotation_error", round(max(abs(angle_diff(r.rot, rot)) for r, _, _, _, rot in done), 6), "deg")
    for r, fp, e, a, _rot in done:
        rule = cfg.parts.get(r.ref)
        if rule and rule.offset is not None:
            fab = fp.box_centre("Fab")
            if fab and math.dist(in_frame(cfg, fp, origin, fab), e) > max(cfg.tolerance, 0.01):
                c.caveat(f"{r.ref}: the stated body-centre offset differs from the centre of the footprint's F.Fab outline "
                         f"({_xy(in_frame(cfg, fp, origin, fab))}); confirm the offset against the part's drawing")
    c.scope.update(rows=len(rows), parts=sorted(r.ref for r, *_ in done), points={
        r.ref: (cfg.parts[r.ref].source or "stated for this part") for r, *_ in done if r.ref in cfg.parts})
    c.config["placement"] = {**cfg.describe(), "origin_mm": origin, "columns": {k: t.header[i] for k, i in t.cols.items()}}
    c.caveat("compares the file with the board under the stated convention; that the assembler uses this convention, and that a "
             "component's zero rotation in the tape matches the footprint's, is not established")


def _xy(p) -> str:
    return f"{p[0]:.4f}, {p[1]:.4f}"


def _explain(cfg: PlacementConfig, fp: Footprint, origin, e, a) -> str:
    tol = cfg.tolerance + EPS
    for name, p in _candidates(fp).items():
        if math.dist(in_frame(cfg, fp, origin, p), a) <= tol:
            extra = " (the footprint origin, often pin 1, where another point is required)" if "anchor" in name else ""
            return f"equals {name}{extra}"
    for name, q in (("the mirrored y", (e[0], -e[1])), ("the mirrored x", (-e[0], e[1])), ("exchanged x and y", (e[1], e[0])),
                    ("a unit factor of 25.4", (e[0] * 25.4, e[1] * 25.4)), ("a unit factor of 1/25.4", (e[0] / 25.4, e[1] / 25.4))):
        if math.dist(q, a) <= tol:
            return f"fits {name}"
    rule = cfg.parts.get(fp.ref)
    if rule and rule.offset is not None:
        for name, (dx, dy) in (("mirrored in y", (rule.offset[0], -rule.offset[1])), ("mirrored in x", (-rule.offset[0], rule.offset[1]))):
            if math.dist(in_frame(cfg, fp, origin, fp.stated(dx, dy)), a) <= tol:
                return f"fits the stated offset {name}"
        for turn in (90, 180, 270):
            dx, dy = rotate(*rule.offset, turn)
            if math.dist(in_frame(cfg, fp, origin, fp.stated(dx, dy)), a) <= tol:
                return f"fits the stated offset turned by {turn} deg"
    return "no common cause recognised"


def _whole_file(c: Check, cfg: PlacementConfig, geo: BoardGeometry, origin, done, bad) -> str:
    """If one other convention explains the file as a whole, say so once. The stated convention is violated either way."""
    if len(done) < 3 or len(bad) < 2:
        return ""
    tol = cfg.tolerance + EPS
    best = None
    points = {"stated": {i: e for i, (_, _, e, _, _) in enumerate(done)}}
    for name in ("the footprint anchor", "the pad centre", "the F.Fab outline centre"):
        points[name] = {i: in_frame(cfg, fp, origin, _candidates(fp).get(name, (fp.x, fp.y))) for i, (_, fp, _, _, _) in enumerate(done)}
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
                    for i, (_, _, _, a, _) in enumerate(done):
                        x, y = f(*pts[i])
                        d.append((a[0] / k - x, a[1] / k - y))
                    s = (statistics.median(v[0] for v in d), statistics.median(v[1] for v in d)) if shifted else (0.0, 0.0)
                    lim = max(tol, tol / k) if k < 1 else tol
                    n = sum(math.hypot(v[0] - s[0], v[1] - s[1]) <= lim for v in d)
                    if n * 3 < len(done) * 2 or n <= len(done) - len(bad):
                        continue
                    cost = (bool(cost_p) + bool(cost_t) + bool(cost_u) + shifted, cost_p, cost_t, cost_u)
                    if best is None or (-n, cost) < best[0]:
                        what = [x for x in (tname, uname, f"{pname} as the reference point" if cost_p else "") if x]
                        if shifted:
                            o = next((f"the {m.replace('_', ' ')} as origin" for m, v in origins.items() if math.dist(v, s) <= tol), None)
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


def _whole_rotation(c: Check, cfg: PlacementConfig, done, badrot) -> None:
    if len(done) < 3 or len(badrot) < 2:
        return
    tol = cfg.rotation_tolerance + EPS
    if all(abs(angle_diff(r.rot, -rot)) <= tol for r, _, _, _, rot in done):
        c.info("placement.rotation_convention", "all rotations fit the opposite direction of rotation")
    d = angle_diff(done[0][0].rot, done[0][4])
    if all(abs(angle_diff(r.rot - d, rot)) <= tol for r, _, _, _, rot in done):
        c.info("placement.rotation_convention", f"all rotations are off by the same {d:+.4g} deg")


def validate_params(kind: str, params: dict, where: str) -> None:
    keys(params, where, ROWS_KEYS if kind == "mfg.placement_rows" else POSITION_KEYS)
    if params.get("parts") is not None:
        texts(params["parts"], f"{where}: parts")
