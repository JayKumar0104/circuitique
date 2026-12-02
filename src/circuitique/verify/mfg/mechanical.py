"""Orientation, body overhang, board size and keep-out areas, from the actual board file."""
from __future__ import annotations

from dataclasses import dataclass, field
import math

from ...model import LoadError
from ..project import ProjectError
from .board_geometry import JOIN, BoardGeometry, Footprint
from .common import EPS, Check, angle, choice, flag, keys, length, lengths, ref_map, text, texts
from .geometry import bbox, crosses, edges, inside, nearest, rect_points, shape_distance

EDGES = ("left", "right", "top", "bottom")
FROM = {"fab": "Fab", "courtyard": "CrtYd"}
DIRECTIONS = {"right": 0, "up_right": 45, "up": 90, "up_left": 135, "left": 180, "down_left": 225, "down": 270, "down_right": 315}
SUPPORT = ("geometry only: whether an overhanging or connected part is mechanically supported, and whether it fits its enclosure or "
           "mating part, is not assessed")


# ---- orientation

@dataclass
class Orient:
    pin: str | None = None
    direction: str | None = None
    relative_to: str = "body"
    body_direction: str | None = None
    rotation: float | None = None
    side: str | None = None
    tolerance: float = 0.1
    at: tuple | None = None
    at_tolerance: float | None = None


def parse_orientation(v, where: str) -> dict:
    def build(d, w):
        d = keys(d, w, ("pin", "direction", "relative_to", "body_direction", "rotation", "side", "at", "at_tolerance", "source", "note"))
        o = Orient()
        if d.get("pin") is not None:
            o.pin = text(d["pin"], f"{w}: pin")
        for key, allowed in (("direction", tuple(DIRECTIONS)), ("body_direction", tuple(DIRECTIONS)), ("relative_to", ("body", "pads")),
                             ("side", ("top", "bottom"))):
            if d.get(key) is not None:
                setattr(o, key, choice(d[key], f"{w}: {key}", allowed))
        if d.get("rotation") is not None:
            o.rotation = angle(d["rotation"], f"{w}: rotation")
        if (d.get("at") is None) != (d.get("at_tolerance") is None):
            raise ProjectError(f"{w}: at goes with at_tolerance")
        if d.get("at") is not None:
            o.at = lengths(d["at"], f"{w}: at", 2)
            o.at_tolerance = length(d["at_tolerance"], f"{w}: at_tolerance", minimum=0)
        if o.direction and o.pin is None:
            raise ProjectError(f"{w}: a direction needs the pin it is about")
        return o

    return ref_map(v, where, build)


def _direction(c: Check, kind: str, what: str, ref: str, start, end, want: str) -> None:
    dx, dy = end[0] - start[0], start[1] - end[1]          # y up, as seen from the top side
    if math.hypot(dx, dy) < 0.01:
        c.unsure(f"{kind}_unclear", f"{ref}: {what} coincide, so there is no direction", ref)
        return
    have = math.degrees(math.atan2(dy, dx)) % 360
    off = abs((have - DIRECTIONS[want] + 180) % 360 - 180)
    c.compared += 1
    if off > 50:
        near = min(DIRECTIONS, key=lambda d: abs((have - DIRECTIONS[d] + 180) % 360 - 180))
        c.fail(kind, f"{ref}: {what}: the direction is {near.replace('_', ' ')} ({have:.0f} deg), expected {want.replace('_', ' ')}", ref)
    elif off > 40:
        c.unsure(f"{kind}_unclear", f"{ref}: {what}: the direction ({have:.0f} deg) is between two directions; state it as, for example, "
                 "up_left, or relative_to: pads", ref)


def _at(c: Check, ref: str, fp: Footprint, o: Orient, geo: BoardGeometry, frame) -> None:
    if frame is None:
        c.need(f"{ref}: a position is stated, and its origin and y axis are not (manufacturing.board_frame)", ref)
        return
    try:
        x0, y0 = geo.origin(frame[0])
    except LoadError as e:
        c.need(f"{ref}: the stated origin cannot be used: {e}", ref)
        return
    x, y = fp.x - x0, (y0 - fp.y) if frame[1] == "up" else fp.y - y0
    c.compared += 1
    if math.hypot(x - o.at[0], y - o.at[1]) > o.at_tolerance + EPS:
        c.fail("orientation.position", f"{ref}: the footprint origin is at ({x:.4f}, {y:.4f}) mm, stated ({o.at[0]:g}, {o.at[1]:g})", ref)


def check_orientation(c: Check, params: dict, orient: dict, geo: BoardGeometry, bodies: dict, frame=None) -> None:
    if params.get("parts") is not None:
        names = texts(params["parts"], "parts")
        for ref in names:
            if ref not in orient:
                c.need(f"{ref}: manufacturing.orientation does not state how it must sit", ref)
        orient = {k: v for k, v in orient.items() if k in names}
    if not orient:
        c.need("manufacturing.orientation states no parts")
        return
    for ref, o in orient.items():
        fp = geo.footprints.get(ref)
        if fp is None:
            c.fail("orientation.absent", f"{ref} has a stated orientation and is not on the board", ref)
            continue
        if o.at is not None:
            _at(c, ref, fp, o, geo, frame)
        if not (o.direction or o.body_direction or o.rotation is not None or o.at):
            c.need(f"{ref} needs its orientation confirmed, and no expected direction is stated (the pin 1 or polarity direction on the "
                   "board, from the part's drawing and the enclosure or mating side)", ref)
            continue
        if o.side is not None:
            c.compared += 1
            if fp.side != o.side:
                c.fail("orientation.side", f"{ref} is on the {fp.side}, expected {o.side}", ref)
        if o.rotation is not None:
            c.compared += 1
            d = (fp.rot - o.rotation + 180) % 360 - 180
            if abs(d) > o.tolerance:
                c.fail("orientation.rotation", f"{ref}: the footprint is at {fp.rot % 360:g} deg, expected {o.rotation % 360:g} deg", ref)
        pads, body = fp.pad_centre(), _body_centre(fp, bodies.get(ref))
        if o.body_direction:
            if pads is None or body is None:
                c.unsure("orientation.no_reference", f"{ref}: no body outline or no pads to take a direction from", ref)
            else:
                _direction(c, "orientation.body", "from the pads to the body centre", ref, pads, body, o.body_direction)
        if o.direction:
            hits = [p for p in fp.pads if p.num == o.pin]
            start = body if o.relative_to == "body" else pads
            if not hits:
                c.fail("orientation.no_pin", f"{ref} has no pad {o.pin}", f"{ref}.{o.pin}")
            elif len(hits) > 1:
                c.unsure("orientation.many_pads", f"{ref} has {len(hits)} pads numbered {o.pin}", ref)
            elif start is None:
                c.unsure("orientation.no_reference", f"{ref}: no {'body outline' if o.relative_to == 'body' else 'pads'} to take a direction "
                         "from", ref)
            else:
                _direction(c, "orientation.pin", f"pad {o.pin} seen from the {'body' if o.relative_to == 'body' else 'pad'} centre", ref,
                           start, (hits[0].cx, hits[0].cy), o.direction)
    c.scope.update(parts=sorted(orient))
    c.config["orientation"] = {r: vars(o) for r, o in sorted(orient.items())}
    c.caveat("directions are as seen from the top side, from the pads of the board file; which terminal of the real part sits on that "
             "pad, and the assembler's zero-rotation convention, are not established")


# ---- bodies

@dataclass
class Body:
    name: str
    source: str | None = None                 # fab | courtyard
    rect: tuple | None = None
    limits: dict = field(default_factory=dict)
    cutouts: bool = False
    ref: str = ""

    def points(self, fp: Footprint) -> list | None:
        if self.rect is not None:
            return [fp.stated(x, y) for x, y in rect_points(*self.rect)]
        return fp.box_points(FROM[self.source])


def parse_bodies(v, where: str) -> dict:
    def one(d, w, name):
        d = keys(d, w, ("name", "from", "rect", "max_overhang", "cutouts", "source", "note"))
        b = Body(text(d["name"], f"{w}: name") if d.get("name") is not None else name)
        if (d.get("from") is None) == (d.get("rect") is None):
            raise ProjectError(f"{w}: state either 'from' (fab or courtyard) or 'rect'")
        if d.get("from") is not None:
            b.source = choice(d["from"], f"{w}: from", tuple(FROM))
        else:
            x1, y1, x2, y2 = lengths(d["rect"], f"{w}: rect", 4)
            if x1 == x2 or y1 == y2:
                raise ProjectError(f"{w}: rect has no area")
            b.rect = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            text(d.get("source"), f"{w}: source (a stated rect needs one)")
        b.limits = {k: length(x, f"{w}: max_overhang: {k}", minimum=0) for k, x in keys(d.get("max_overhang"), f"{w}: max_overhang", EDGES).items()}
        if d.get("cutouts") is not None:
            b.cutouts = choice(d["cutouts"], f"{w}: cutouts", ("allowed",)) == "allowed"
        return b

    def build(d, w):
        if not isinstance(d, list):
            return [one(d, w, "body")]
        out = [one(x, f"{w}[{i}]", f"body {i + 1}") for i, x in enumerate(d)]
        if not out or len({b.name for b in out}) != len(out):
            raise ProjectError(f"{w}: expected one or more bodies with different names")
        return out

    return ref_map(v, where, build)


def _body_centre(fp: Footprint, bodies) -> tuple | None:
    if bodies:
        boxes = []
        for b in bodies:
            box = b.rect and [(x, -y if fp.side == "bottom" else y) for x, y in rect_points(*b.rect)]
            if box is None:
                lb = fp.local_box(FROM[b.source])
                if lb is None:
                    return None
                box = rect_points(*lb)
            boxes += box
        x1, y1, x2, y2 = bbox(boxes)
        return fp.at((x1 + x2) / 2, (y1 + y2) / 2)
    return fp.box_centre("Fab")


def _bodies(c: Check, geo: BoardGeometry, stated: dict, others: str | None, only=None) -> list:
    """[(ref, Body, board points)] for the stated bodies and, if asked, the derived body of every other footprint."""
    out = []
    skipped = []
    for ref, bodies in stated.items():
        if only is not None and ref not in only:
            continue
        fp = geo.footprints.get(ref)
        if fp is None:
            c.fail("body.absent", f"a body is stated for {ref}, which is not on the board", ref)
            continue
        for b in bodies:
            pts = b.points(fp)
            if pts is None:
                c.unsure("body.no_outline", f"{ref}: the footprint has no usable {b.source} outline", ref)
            else:
                out.append((ref, b, pts))
    for ref in only or ():
        if ref not in geo.footprints and ref not in stated:
            c.fail("body.absent", f"the requirement names {ref}, which is not on the board", ref)
        elif ref not in stated and others is None:
            c.need(f"the body of {ref} is not stated (manufacturing.bodies)", ref)
    if others is not None:
        for ref, fp in geo.footprints.items():
            if ref in stated or (only is not None and ref not in only):
                continue
            pts = fp.box_points(FROM[others])
            if pts is not None:
                out.append((ref, Body("body", others), pts))
            elif "exclude_from_pos_files" in fp.attrs and not fp.odd.get(fp.layer(FROM[others])):
                skipped.append(ref)
            else:
                c.unsure("body.no_outline", f"{ref}: the footprint has no usable {others} outline, and no body is stated", ref)
    if skipped:
        c.caveat(f"not checked, because nothing is placed there and no {others} outline is drawn: {', '.join(sorted(skipped))}")
    return out


def overhang(pts, outline) -> tuple:
    """(overhang by edge direction, smallest inside clearance or None, the case is too irregular to measure).

    For a point outside the outline, the overhang is the vector from the nearest outline point to it, split into left/right/
    top/bottom. With a convex board the largest overhang of a convex body is at one of its corners, so this is exact there."""
    over = dict.fromkeys(EDGES, 0.0)
    out = False
    for p in pts:
        if inside(p, outline):
            continue
        d, q = nearest(p, outline)
        if d <= EPS:
            continue
        out = True
        dx, dy = p[0] - q[0], p[1] - q[1]
        for k, v in (("left", -dx), ("right", dx), ("top", -dy), ("bottom", dy)):
            over[k] = max(over[k], v)
    irregular = any(inside(v, pts) and nearest(v, pts)[0] > EPS for v in outline)
    if not out and not irregular:
        irregular = any(crosses(a, b, c, d, EPS) for a, b in edges(pts) for c, d in edges(outline))
    clear = None
    if not out and not irregular:
        clear = min(min(nearest(p, outline)[0] for p in pts), min(nearest(v, pts)[0] for v in outline))
    if out and irregular:
        # corners of the board under the body: exact only if the outline is convex
        irregular = not _convex(outline)
    return over, clear, irregular


def _convex(poly) -> bool:
    sign = 0
    n = len(poly)
    for i in range(n):
        a, b, p = poly[i], poly[(i + 1) % n], poly[(i + 2) % n]
        z = (b[0] - a[0]) * (p[1] - b[1]) - (b[1] - a[1]) * (p[0] - b[0])
        if abs(z) < 1e-9:
            continue
        if sign and (z > 0) != (sign > 0):
            return False
        sign = 1 if z > 0 else -1
    return True


def _outline_ok(c: Check, geo: BoardGeometry) -> bool:
    for p in geo.outline.problems[:5]:
        c.unsure("outline.unusable", p, "Edge.Cuts")
    return not geo.outline.problems


EDGE_KEYS = ("parts", "others", "clearance")


def check_edge(c: Check, params: dict, bodies: dict, geo: BoardGeometry) -> None:
    only = texts(params["parts"], "parts") if params.get("parts") is not None else None
    others = params.get("others")
    need = length(params["clearance"], "clearance", minimum=0) if params.get("clearance") is not None else 0.0
    if not bodies and others is None:
        c.need("no component bodies are stated (manufacturing.bodies, or others: fab | courtyard). KiCad's DRC does not report a body "
               "over the board edge")
        return
    if not _outline_ok(c, geo):
        return
    margin = 0.001 if geo.outline.curved else EPS
    c.limits = {"clearance_mm": need, "max_overhang_mm": {r: {b.name: b.limits for b in bs} for r, bs in bodies.items() if any(b.limits for b in bs)}}
    worst = None
    supported = []
    checked = _bodies(c, geo, bodies, others, only)
    _unchecked(c, geo, {ref for ref, _, _ in checked}, only)
    for ref, b, pts in checked:
        c.compared += 1
        name = f"{ref} {b.name}" if b.name != "body" else ref
        over, clear, irregular = overhang(pts, geo.outline.outer)
        total = max(over.values())
        if total > EPS or irregular:
            for k, v in over.items():
                lim = b.limits.get(k, 0.0)
                if v > lim + margin:
                    c.fail("edge.overhang", f"{name} reaches {v:.4f} mm past the {k} board edge, allowed {lim:g} mm", ref, k)
                elif v > lim + EPS:
                    c.unsure("edge.overhang_at_limit", f"{name} reaches {v:.4f} mm past the {k} edge; the limit is {lim:g} mm and the "
                             "outline is curved, so this cannot be decided", ref, k)
            if irregular:
                (c.unsure if b.limits else c.fail)("edge.overhang_irregular", f"{name} reaches over a part of the board edge that is not "
                                                   "straight; the amount is not measured", ref)
            if total > EPS:
                c.measure(f"overhang {name}", round(total, 6), "mm", ", ".join(f"{k} {v:.4f}" for k, v in over.items() if v > EPS))
                supported.append(name)
        elif b.limits and need > 0:
            c.caveat(f"{name} has stated overhang limits, so the edge clearance is not required of it")
        else:
            worst = clear if worst is None or clear < worst else worst
            if clear < need - EPS:
                c.fail("edge.clearance", f"{name} is {clear:.4f} mm from the board edge, required {need:g} mm", ref)
        for hole in geo.outline.holes:
            touches = (any(inside(v, pts) and nearest(v, pts)[0] > EPS for v in hole)
                       or any(inside(p, hole) and nearest(p, hole)[0] > EPS for p in pts)
                       or any(crosses(p, q, v, w, EPS) for p, q in edges(pts) for v, w in edges(hole)))
            if touches and not b.cutouts:
                c.fail("edge.over_cutout", f"{name} lies over a cutout of the board", ref)
                break
    if supported:
        c.caveat(f"past the edge within the stated limits, or beyond them: {', '.join(sorted(supported))}. The amount was measured, not the support")
    if worst is not None:
        c.measure("smallest_edge_clearance", round(worst, 6), "mm")
    derived = sorted(({ref for ref in bodies for b in bodies[ref] if b.source} | (set(geo.footprints) - set(bodies) if others else set()))
                     & {ref for ref, _, _ in checked})
    if derived:
        c.caveat(f"the body is the box around the footprint's drawn outline ({others or 'fab / courtyard'}) for: {', '.join(derived)}; the "
                 "real part was not consulted")
    c.scope.update(parts=sorted(bodies), others=others, curved_outline=geo.outline.curved)
    c.config["edge"] = {"others": others, "clearance": need, "margin_mm": margin,
                        "bodies": {r: [vars(b) for b in bs] for r, bs in sorted(bodies.items())}}
    c.caveat(SUPPORT)


def _unchecked(c: Check, geo: BoardGeometry, checked: set, only) -> None:
    """Parts whose body is not compared: named, and refused if not even their pads (or their origin) are on the board."""
    rest = sorted(r for r in geo.footprints if r not in checked)
    for ref in rest:
        fp = geo.footprints[ref]
        pts = [(p.x, p.y) for p in fp.pads] or ([(fp.x, fp.y)] if "exclude_from_pos_files" not in fp.attrs else [])
        off = [p for p in pts if not inside(p, geo.outline.outer) and nearest(p, geo.outline.outer)[0] > JOIN]
        if off and (only is None or ref in only):
            c.fail("edge.off_board", f"{ref}: {len(off)} of {len(pts)} pad(s) lie outside the board; no body of it is stated", ref)
    if rest:
        c.caveat(f"no body is stated or derived for {', '.join(rest)}: only their pads were compared with the board edge"
                 if only is None else f"only {', '.join(only)} were checked")


# ---- board size

SIZE_KEYS = ("width", "height", "tolerance", "rectangular", "orientation")
ORIENTATIONS = ("as_drawn", "either")
ASSIGNMENTS = {"as drawn": "as drawn", "exchanged": "exchanged (the board is drawn a quarter turn from the stated orientation)",
               "both": "both as drawn and exchanged"}


def check_size(c: Check, params: dict, geo: BoardGeometry) -> None:
    """Extents of the outline against the stated width (x) and height (y). ``orientation: either`` also accepts them exchanged."""
    w, h, tol = (length(params[k], k, minimum=0) for k in ("width", "height", "tolerance"))
    if not _outline_ok(c, geo):
        return
    x1, y1, x2, y2 = geo.outline.box
    c.limits = {"width_mm": w, "height_mm": h, "tolerance_mm": tol}
    if params.get("orientation") == "either":
        _either(c, x2 - x1, y2 - y1, w, h, tol)
    else:
        for name, have, want in (("width", x2 - x1, w), ("height", y2 - y1, h)):
            c.compared += 1
            c.measure(name, round(have, 6), "mm")
            if abs(have - want) > tol + EPS:
                c.fail("board_size", f"the board {name} is {have:.4f} mm, required {want:g} +/- {tol:g} mm", name)
    if params.get("rectangular") is not True:
        c.caveat("only the extents are compared, not the shape of the outline")
    if geo.outline.holes:
        c.caveat(f"the board has {len(geo.outline.holes)} cutout(s), which are not compared with anything here")
    if params.get("rectangular") is True:
        c.compared += 1
        box = rect_points(x1, y1, x2, y2)
        mids = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in edges(geo.outline.outer)]
        if any(nearest(p, box)[0] > 2 * JOIN for p in geo.outline.outer + mids):
            c.fail("board_size.shape", "the board outline is not a plain rectangle", "outline")
    c.scope.update(width_mm=round(x2 - x1, 6), height_mm=round(y2 - y1, 6), cutouts=len(geo.outline.holes))
    c.config["board_size"] = dict(params)


def _either(c: Check, sx: float, sy: float, w: float, h: float, tol: float) -> None:
    """The x and y extents against width and height in either order (a quarter turn of the whole board). Measurements and scope say
    which assignment fits; a failure gives the differences of the closer one."""
    fits = {"as drawn": (("width", sx, "x"), ("height", sy, "y")), "exchanged": (("width", sy, "y"), ("height", sx, "x"))}
    want = {"width": w, "height": h}
    ok = [k for k, sides in fits.items() if all(abs(have - want[name]) <= tol + EPS for name, have, _ in sides)]
    closer = min(fits, key=lambda k: max(abs(have - want[name]) for name, have, _ in fits[k]))      # a tie keeps as drawn
    use = ok[0] if ok else closer
    c.caveat("width and height may be exchanged; this compares the outline's extents, not its shape, and does not cover a board drawn "
             "at another angle")
    c.scope.update(orientation="either", assignment="both" if len(ok) == 2 else ok[0] if ok else None, closer=None if ok else closer)
    for name, have, axis in fits[use]:
        c.compared += 1
        c.measure(name, round(have, 6), "mm", f"the {axis} extent of the outline, {use}")
        if not ok and abs(have - want[name]) > tol + EPS:
            c.fail("board_size", f"the board {name} is {have:.4f} mm (its {axis} extent; {closer} is the closer of the two assignments), "
                   f"required {want[name]:g} +/- {tol:g} mm", name)


# ---- keep-out areas

@dataclass
class Area:
    name: str
    edge: str | None = None
    width: float = 0.0
    rect: tuple | None = None
    line: tuple | None = None
    distance: float = 0.0
    items: tuple = ("bodies", "pads", "drills")
    allow: tuple = ()


def parse_keepouts(v, where: str) -> dict:
    out = {}
    for name, d in keys(v, where, v if isinstance(v, dict) else ()).items():
        w = f"{where}: {name}"
        d = keys(d, w, ("edge", "width", "rect", "line", "distance", "items", "allow", "source", "note"))
        a = Area(name)
        if sum(d.get(k) is not None for k in ("edge", "rect", "line")) != 1:
            raise ProjectError(f"{w}: state exactly one of edge + width, rect, line + distance")
        if (d.get("edge") is None) != (d.get("width") is None) or (d.get("line") is None) != (d.get("distance") is None):
            raise ProjectError(f"{w}: edge goes with width, line goes with distance")
        if d.get("edge") is not None:
            a.edge, a.width = choice(d["edge"], f"{w}: edge", EDGES), length(d["width"], f"{w}: width", minimum=1e-6)
        elif d.get("rect") is not None:
            a.rect = lengths(d["rect"], f"{w}: rect", 4)
            if a.rect[0] == a.rect[2] or a.rect[1] == a.rect[3]:
                raise ProjectError(f"{w}: rect has no area")
        else:
            a.line, a.distance = lengths(d["line"], f"{w}: line", 4), length(d["distance"], f"{w}: distance", minimum=1e-6)
        if d.get("items") is not None:
            a.items = tuple(texts(d["items"], f"{w}: items", ("bodies", "pads", "drills")))
        if d.get("allow") is not None:
            a.allow = tuple(texts(d["allow"], f"{w}: allow"))
        out[name] = a
    return out


def parse_frame(v, where: str):
    from .placement import parse_origin
    if v is None:
        return None
    d = keys(v, where, ("origin", "y_axis", "source"), ("origin", "y_axis"))
    return parse_origin(d["origin"], f"{where}: origin"), choice(d["y_axis"], f"{where}: y_axis", ("up", "down"))


KEEPOUT_KEYS = ("areas", "others")


def check_keepout(c: Check, params: dict, keepouts: dict, frame, bodies: dict, geo: BoardGeometry) -> None:
    others = params.get("others")
    names = texts(params["areas"], "areas") if params.get("areas") is not None else list(keepouts)
    areas = []
    for n in names:
        if n in keepouts:
            areas.append(keepouts[n])
        else:
            c.need(f"the keep-out area {n} is not stated (manufacturing.keepouts)", n)
    if not areas:
        c.need("no keep-out areas are stated (manufacturing.keepouts)")
        return
    if not _outline_ok(c, geo):
        return
    items = _keepout_items(c, areas, bodies, others, geo)
    if not items:
        return
    x1, y1, x2, y2 = geo.outline.box
    far = 1000.0
    for a in areas:
        if a.edge is not None:
            rect = {"left": (x1 - far, y1 - far, x1 + a.width, y2 + far), "right": (x2 - a.width, y1 - far, x2 + far, y2 + far),
                    "top": (x1 - far, y1 - far, x2 + far, y1 + a.width), "bottom": (x1 - far, y2 - a.width, x2 + far, y2 + far)}[a.edge]
            shape, radius = rect_points(*rect), 0.0
        else:
            if frame is None:
                c.need(f"keep-out {a.name} is given in coordinates, and their origin and y axis are not stated (manufacturing.board_frame)", a.name)
                continue
            try:
                o = geo.origin(frame[0])
            except LoadError as e:
                c.need(f"keep-out {a.name}: the stated origin cannot be used: {e}", a.name)
                continue
            f = -1.0 if frame[1] == "up" else 1.0
            v = a.rect or a.line
            p, q = (o[0] + v[0], o[1] + f * v[1]), (o[0] + v[2], o[1] + f * v[3])
            shape, radius = (rect_points(*p, *q), 0.0) if a.rect else ([p, q], a.distance)
        for ref, kind, name, pts, r, exact in items:
            if kind not in a.items or (ref and ref in a.allow):
                continue
            c.compared += 1
            gap = shape_distance(pts, shape) - r - radius
            if gap < -EPS:
                if exact:
                    c.fail("keepout", f"{name} enters the keep-out area {a.name} by {-gap:.4f} mm", ref or "via", a.name, kind)
                else:
                    c.unsure("keepout.shape", f"{name} may enter the keep-out area {a.name}; its pad shape is not interpreted", ref, a.name)
        if a.allow:
            c.caveat(f"{a.name}: {', '.join(a.allow)} may enter it, as stated")
    c.scope.update(areas=[a.name for a in areas], bodies=sorted(bodies), others=others)
    c.config["keepout"] = {"areas": [vars(a) for a in areas], "frame": frame, "others": others}
    c.caveat(SUPPORT + "; tracks, filled areas, via copper, drawings and silkscreen are not checked against keep-out areas")
    left = sorted(r for r in geo.footprints if r not in bodies)
    if any("bodies" in a.items for a in areas) and others is None and left:
        c.caveat(f"no body is stated or derived for {', '.join(left)}: bodies of these parts were not checked")
    if geo.rule_areas:
        c.caveat(f"the board's own {geo.rule_areas} rule area(s) (KiCad keep-outs) are not checked here")


def _keepout_items(c: Check, areas, bodies, others, geo: BoardGeometry) -> list:
    wanted = {k for a in areas for k in a.items}
    items = []
    if "bodies" in wanted:
        if not bodies and others is None:
            c.need("a keep-out area concerns component bodies, and none are stated (manufacturing.bodies, or others: fab | courtyard)")
        for ref, b, pts in _bodies(c, geo, bodies, others):
            items.append((ref, "bodies", f"{ref} {b.name}" if b.name != "body" else f"the body of {ref}", pts, 0.0, True))
    for fp in geo.footprints.values():
        for p in fp.pads:
            if "pads" in wanted:
                pts, r = p.core()
                items.append((p.ref, "pads", f"pad {p.name}", pts, r, p.regular))
            if "drills" in wanted and p.drill is not None:
                pts, d = p.hole()
                items.append((p.ref, "drills", f"the hole of {p.name}", pts, d / 2, True))
    if "drills" in wanted:
        for v in geo.vias:
            items.append(("", "drills", f"a via at board file ({v.x:g}, {v.y:g}), net {v.net}", [(v.x, v.y)], v.drill / 2, True))
    return items


def validate_params(kind: str, params: dict, where: str) -> None:
    if kind == "mfg.board_size":
        keys(params, where, SIZE_KEYS, ("width", "height", "tolerance"))
        for k in ("width", "height", "tolerance"):
            length(params[k], f"{where}: {k}", minimum=0)
        if params.get("rectangular") is not None:
            flag(params["rectangular"], f"{where}: rectangular")
        if params.get("orientation") is not None:
            choice(params["orientation"], f"{where}: orientation", ORIENTATIONS)
        return
    keys(params, where, {"mfg.orientation": ("parts",), "mfg.edge": EDGE_KEYS, "mfg.keepout": KEEPOUT_KEYS}[kind])
    for k in ("parts", "areas"):
        if params.get(k) is not None:
            texts(params[k], f"{where}: {k}")
    if params.get("others") is not None:
        choice(params["others"], f"{where}: others", tuple(FROM))
    if params.get("clearance") is not None:
        length(params["clearance"], f"{where}: clearance", minimum=0)
