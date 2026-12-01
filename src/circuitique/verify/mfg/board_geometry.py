"""Positions, pads, body outlines and the board outline read from a .kicad_pcb.

``circuitique.pcb`` keeps connectivity only; this reads the geometry it drops. KiCad stores a footprint's items in the
footprint's own frame, after flipping for bottom-side parts (local y is negated there); the stored rotation applies to both
sides. A board item is therefore at ``position + rotate(local, rotation)`` whichever side it is on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re

from ...model import LoadError, decode_input, short_repr
from ...pcb import parse_pcb
from ...reader import one
from ...sexp import ParseError, find, is_quoted, parse, uq
from .geometry import arc3, area, bbox, circle_points, crosses, edges, inside, nearest, rect_points, rotate

_NUM = re.compile(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]{1,2})?\Z")
JOIN = 0.002          # mm: outline ends closer than this are joined
MAX_OUTLINE = 4000    # points
OUTLINED = 20260000    # board files before this may store zone fills that are drawn with a line around them
PLOTTED = ("Cu", "Mask", "Paste")      # layers whose drawings and fills are read


def _f(tok, where: str) -> float:
    if not isinstance(tok, str) or not _NUM.match(tok):
        raise LoadError(f"{where}: {short_repr(tok)} is not a number")
    v = float(tok)
    if abs(v) > 1e5:
        raise LoadError(f"{where}: coordinate {tok} is out of range")
    return v


def _xy(node, head: str, where: str) -> tuple:
    n = one(node, head, where, required=True)
    if len(n) < 3:
        raise LoadError(f"{where}: malformed ({head} ...)")
    return _f(n[1], where), _f(n[2], where)


def _layer(node) -> str | None:
    n = find(node, "layer")
    return uq(n[0][1]) if n and len(n[0]) > 1 and isinstance(n[0][1], str) else None


@dataclass
class Pad:
    ref: str
    num: str
    type: str
    shape: str
    x: float                   # hole / pad position on the board
    y: float
    cx: float                  # centre of the copper shape (differs from x, y if the drill is offset)
    cy: float
    angle: float               # absolute
    w: float
    h: float
    layers: tuple
    net: str | None
    drill: tuple | None = None     # (w, h)
    rratio: float = 0.0
    regular: bool = True           # False: the outline is more than shape and size (custom, chamfers, padstack ...)
    partial: bool = False          # unused copper layers removed
    margin: dict = field(default_factory=dict)     # Mask -> (mm, mm), Paste -> (mm, mm): growth of the opening per side, in x and y
    corner: float = 0.0            # chamfer, or the taper of a trapezoid (mm); the outline lies between two known shapes
    primitives: list | None = None     # custom pad: [(points, closed, filled, radius)] in the pad's own frame
    heatsink: bool = False         # thermal via of a footprint
    stack: bool = False            # a padstack: other shapes on other layers

    @property
    def name(self) -> str:
        return f"{self.ref}.{self.num}"

    def on(self, layer: str) -> bool:
        side, _, kind = layer.partition(".")
        return any(x == layer or x == f"*.{kind}" or (x == f"F&B.{kind}" and side in "FB") for x in self.layers)

    def core(self) -> tuple:
        """(convex points, radius): the copper shape. Exact for circle, oval, rect and roundrect."""
        hw, hh, r = self.w / 2, self.h / 2, 0.0
        if self.shape == "circle":
            return [(self.cx, self.cy)], hw
        if self.shape == "oval":
            r = min(hw, hh)
            pts = [(-hw + r, 0), (hw - r, 0)] if hw > hh else [(0, -hh + r), (0, hh - r)] if hh > hw else [(0, 0)]
        else:
            if self.shape == "roundrect":
                r = self.rratio * min(self.w, self.h)
            hw, hh = max(hw - r, 1e-9), max(hh - r, 1e-9)
            pts = rect_points(-hw, -hh, hw, hh)
        return [(self.cx + a, self.cy + b) for a, b in (rotate(x, y, self.angle) for x, y in pts)], r

    def extent(self) -> tuple:
        pts, r = self.core()
        x1, y1, x2, y2 = bbox(pts)
        return x1 - r, y1 - r, x2 + r, y2 + r

    def hole(self) -> tuple:
        """(list of one or two end points, diameter) of the drilled hole or slot."""
        w, h = self.drill
        d, half = min(w, h), abs(w - h) / 2
        if half < 1e-9:
            return [(self.x, self.y)], d
        ends = [(-half, 0), (half, 0)] if w > h else [(0, -half), (0, half)]
        return [(self.x + a, self.y + b) for a, b in (rotate(x, y, self.angle) for x, y in ends)], d


@dataclass
class Via:
    x: float
    y: float
    size: float
    drill: float
    net: str | None
    through: bool
    layers: tuple = ()
    partial: bool = False
    open: dict = field(default_factory=dict)       # side (F, B) -> opening in the mask: True, False, or None (not understood)


@dataclass
class Track:
    layer: str
    points: list                   # two ends, or an arc
    width: float
    net: str | None
    arc: bool = False


@dataclass
class Fill:
    layer: str
    points: list
    net: str | None


@dataclass
class Graphic:
    """A drawing on a copper, mask or paste layer. ``points`` is None for text and for what is not interpreted."""

    layer: str
    points: list | None
    closed: bool = False
    filled: bool = False
    width: float = 0.0
    where: str = ""


@dataclass
class Footprint:
    ref: str
    name: str
    value: str
    x: float
    y: float
    rot: float
    side: str                  # top | bottom
    attrs: frozenset
    pads: list = field(default_factory=list)
    drawn: dict = field(default_factory=dict)      # layer -> list of local points of its outline graphics
    odd: dict = field(default_factory=dict)        # layer -> graphics that could not be interpreted
    variants: bool = False

    def at(self, x: float, y: float) -> tuple:
        dx, dy = rotate(x, y, self.rot)
        return self.x + dx, self.y + dy

    def stated(self, x: float, y: float) -> tuple:
        """A point stated in the unrotated library footprint frame (top side, y down)."""
        return self.at(x, -y if self.side == "bottom" else y)

    def layer(self, kind: str) -> str:
        return ("F." if self.side == "top" else "B.") + kind

    def local_box(self, kind: str) -> tuple | None:
        """Box around the outline graphics of ``Fab`` or ``CrtYd`` on the part's own side, in the stored local frame."""
        name = self.layer(kind)
        return None if self.odd.get(name) else bbox(self.drawn.get(name, ()))

    def box_points(self, kind: str) -> list | None:
        b = self.local_box(kind)
        return None if b is None else [self.at(x, y) for x, y in rect_points(*b)]

    def box_centre(self, kind: str) -> tuple | None:
        b = self.local_box(kind)
        return None if b is None else self.at((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

    def pad_centre(self) -> tuple | None:
        """Centre of the box, aligned with the footprint, around its numbered copper pads."""
        pts = []
        for p in self.pads:
            if p.type == "np_thru_hole" or p.num == "":
                continue
            core, r = p.core()
            for x, y in core:
                lx, ly = rotate(x - self.x, y - self.y, -self.rot)
                pts += [(lx - r, ly - r), (lx + r, ly + r)]
        b = bbox(pts)
        return None if b is None else self.at((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

    @property
    def mounting(self) -> str:
        return "through_hole" if "through_hole" in self.attrs else "smd" if "smd" in self.attrs else "unspecified"

    @property
    def dnp(self) -> bool:
        return "dnp" in self.attrs


@dataclass
class Outline:
    outer: list = field(default_factory=list)
    holes: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    curved: bool = False

    @property
    def box(self) -> tuple | None:
        return bbox(self.outer)


@dataclass
class BoardGeometry:
    footprints: dict
    vias: list
    outline: Outline
    drill_origin: tuple | None
    copper: list                       # copper layer names in stack order
    variants: bool = False
    tracks: list = field(default_factory=list)
    fills: list = field(default_factory=list)
    graphics: list = field(default_factory=list)
    unfilled: list = field(default_factory=list)   # layers of zones that store no fill
    rule_areas: int = 0
    version: int = 0
    thickness: float | None = None
    mask_margin: float = 0.0
    mask_min_width: float = 0.0
    edge_width: float = 0.0        # widest stroke of the outline

    def origin(self, spec) -> tuple:
        """Board-file coordinates of a stated origin: ``page``, ``drill_origin``, ``lower_left`` or (x, y)."""
        if spec == "page":
            return 0.0, 0.0
        if spec == "drill_origin":
            if self.drill_origin is None:
                raise LoadError("the board sets no drill/place origin")
            return self.drill_origin
        if spec == "lower_left":
            if self.outline.problems:
                raise LoadError(f"the board outline cannot be used as an origin: {self.outline.problems[0]}")
            b = self.outline.box
            return b[0], b[3]
        return spec


def load_geometry(data: bytes, path: str) -> BoardGeometry:
    body = decode_input(data, path, "board")
    try:
        parse_pcb(body)                # the strict record checks
        root = parse(body)
    except ParseError as e:
        raise LoadError(f"board {path}: {e}") from e
    setup = one(root, "setup", "board")
    aux = one(setup, "aux_axis_origin", "board setup") if setup is not None else None
    stack = one(root, "layers", "board")
    copper = [uq(x[1]) for x in stack[1:] if isinstance(x, list) and len(x) > 1 and uq(x[1]).endswith(".Cu")] if stack else []
    copper.sort(key=lambda n: 0 if n == "F.Cu" else 10 ** 6 if n == "B.Cu" else int(re.sub(r"\D", "", n) or 10 ** 5))
    b = BoardGeometry({}, [], Outline(), None if aux is None else _xy(setup, "aux_axis_origin", "board setup"), copper,
                      bool(find(root, "variants")))
    ver = one(root, "version", "board")
    b.version = int(ver[1]) if ver is not None and len(ver) > 1 and re.match(r"[0-9]{8}\Z", str(ver[1])) else 0
    general = one(root, "general", "board")
    if general is not None:
        b.thickness = _number(general, "thickness", "board", None)
    margins = {"Mask": 0.0, "Paste": 0.0, "Ratio": 0.0}
    if setup is not None:
        margins = {"Mask": _number(setup, "pad_to_mask_clearance", "board setup", 0.0),
                   "Paste": _number(setup, "pad_to_paste_clearance", "board setup", 0.0),
                   "Ratio": _number(setup, "pad_to_paste_clearance_ratio", "board setup", 0.0)}
        b.mask_min_width = _number(setup, "solder_mask_min_width", "board setup", 0.0)
    b.mask_margin = margins["Mask"]
    pieces: list = []
    problems: list = []
    for item in root[1:]:
        if isinstance(item, list) and _layer(item) == "Edge.Cuts":
            _outline_item(item, lambda x, y: (x, y), pieces, problems, "board")
        _plotted_item(item, lambda x, y: (x, y), b, "the board")
    for node in find(root, "footprint"):
        fp = _footprint(node, pieces, problems, margins, b)
        b.footprints[fp.ref] = fp
        b.variants |= fp.variants
    codes = {n[1]: uq(n[2]) for n in find(root, "net") if len(n) == 3 and isinstance(n[1], str) and isinstance(n[2], str)}
    tent = _tenting(setup, {"F": None, "B": None})
    for v in find(root, "via"):
        x, y = _xy(v, "at", "via")
        kind = next((t for t in v[1:] if isinstance(t, str)), None)
        lay = one(v, "layers", "via")
        b.vias.append(Via(x, y, _f(one(v, "size", "via", required=True)[1], "via size"),
                          _f(one(v, "drill", "via", required=True)[1], "via drill"),
                          _net(v, "via", codes), kind is None,
                          tuple(uq(t) for t in lay[1:]) if lay else (),
                          any(find(v, k) for k in ("remove_unused_layers", "padstack", "backdrill")), _tenting(v, tent)))
    for node, kind in [(n, "segment") for n in find(root, "segment")] + [(n, "arc") for n in find(root, "arc")]:
        ends = (_xy(node, "start", kind), _xy(node, "end", kind))
        pts = list(ends) if kind == "segment" else arc3(ends[0], _xy(node, "mid", kind), ends[1]) or list(ends)
        b.tracks.append(Track(_layer(node) or "", pts, _number(node, "width", kind, 0.0), _net(node, kind, codes), len(pts) > 2))
    for z in find(root, "zone"):
        _zone(z, b)
    for g in find(root, "gr_line") + find(root, "gr_arc") + find(root, "gr_circle") + find(root, "gr_rect") + find(root, "gr_poly"):
        if _layer(g) == "Edge.Cuts":
            b.edge_width = max(b.edge_width, _stroke(g))
    b.outline = build_outline(pieces, problems)
    return b


def _number(node, head: str, where: str, default):
    n = one(node, head, where)
    return default if n is None or len(n) < 2 or not isinstance(n[1], str) else _f(uq(n[1]), f"{where} {head}")


def _net(node, where: str, codes: dict) -> str | None:
    """Net name of a track or via: by name (KiCad 10), or by the number of the board's net table."""
    n = one(node, "net", where)
    if n is None or len(n) < 2:
        return None
    return (uq(n[-1]) if is_quoted(n[-1]) else codes.get(n[-1], "")) or None


def _stroke(g) -> float:
    s = find(g, "stroke")
    return _number(s[0] if s else g, "width", "stroke", 0.0)


def _tenting(node, default: dict) -> dict:
    """side -> is the via open in the solder mask? ``(tenting (front yes) (back no))``, or ``(tenting front back)`` / ``none``."""
    n = find(node, "tenting") if node is not None else []
    if not n:
        return dict(default)
    out = dict(default)
    subs = [x for x in n[0][1:] if isinstance(x, list)]
    words = [x for x in n[0][1:] if isinstance(x, str)]
    for x in subs:
        side = {"front": "F", "back": "B"}.get(x[0])
        state = {"yes": False, "no": True, "none": default[side] if side else None}.get(x[1] if len(x) > 1 else "")
        if side:
            out[side] = state
    if words:
        out = {"F": "front" not in words, "B": "back" not in words} if set(words) <= {"front", "back", "none"} else {"F": None, "B": None}
    return out


def _zone(z, b) -> None:
    if find(z, "keepout"):
        b.rule_areas += 1
        return
    net = find(z, "net_name") or find(z, "net")
    name = (uq(net[0][1]) or None) if net and len(net[0]) > 1 and is_quoted(net[0][1]) else None
    filled = set()
    stored = find(z, "filled_polygon")
    if b.version < OUTLINED and not any(x[1:] == ["no"] for x in find(z, "filled_areas_thickness")):
        stored = []                # the fill of such a file is drawn with a line around it, and converted when it is loaded
    for f in stored:
        layer = _layer(f) or ""
        pts = _points(["gr_poly", *[x for x in f[1:] if isinstance(x, list) and x[0] == "pts"]], "zone fill")
        if pts:
            filled.add(layer)
            b.fills.append(Fill(layer, pts, name))
    lay = find(z, "layers") or find(z, "layer")
    for t in lay[0][1:] if lay else ():
        for layer in [x for x in b.copper if uq(t) in (x, "*.Cu") or (uq(t) == "F&B.Cu" and x in ("F.Cu", "B.Cu"))] or [uq(t)]:
            if layer not in filled and layer not in b.unfilled:
                b.unfilled.append(layer)


def _plotted_item(g, to_board, b, where: str) -> None:
    """Keep a drawing or text if it is on a copper, mask or paste layer."""
    if not isinstance(g, list) or not g or not isinstance(g[0], str) or g[0] in ("segment", "arc", "via", "zone", "pad", "footprint", "setup", "layers"):
        return
    names = [_layer(g)] if _layer(g) else [uq(t) for n in find(g, "layers") for t in n[1:] if isinstance(t, str)]
    names = [n for n in names if n and n.split(".")[-1] in PLOTTED]
    if not names:
        return
    if any(x[1:] == ["yes"] or x[1:] == [] for x in find(g, "hide")) or "hide" in g:
        return
    names = [x for n in names for x in ([n] if n[0] in "FBI" and not n.startswith("F&B") else [f"{s}.{n.split('.')[-1]}" for s in "FB"])]
    kind = g[0].split("_", 1)[-1]
    for layer in names:
        pts = _points(g, where) if kind in ("line", "rect", "circle", "arc", "poly") and not find(g, "radius") else None
        if pts is None:
            b.graphics.append(Graphic(layer, None, where=f"{where}: {g[0]}"))
            continue
        fill = find(g, "fill")
        filled = bool(fill) and len(fill[0]) > 1 and fill[0][1] not in ("no", "none")
        style = [x for s in find(g, "stroke") for x in find(s, "type")]
        plain = not style or style[0][1:] in (["solid"], ["default"])
        pts = [to_board(*p) for p in pts]
        plain = plain and not (layer.endswith(".Mask") and find(g, "solder_mask_margin"))      # the opening is larger than the drawing
        b.graphics.append(Graphic(layer, pts if plain else None, kind in ("rect", "circle", "poly"), filled, _stroke(g), f"{where}: {g[0]}"))


def _footprint(node, pieces, problems, margins, board) -> Footprint:
    props = {uq(p[1]): uq(p[2]) for p in find(node, "property")}
    for t in find(node, "fp_text"):
        props.setdefault({"reference": "Reference", "value": "Value"}.get(uq(t[1]), ""), uq(t[2]))
    ref = props.get("Reference", "")
    where = f"footprint {ref}"
    at = one(node, "at", where, required=True)
    x, y = _xy(node, "at", where)
    rot = _f(at[3], where) if len(at) > 3 else 0.0
    layer = _layer(node)
    if layer not in ("F.Cu", "B.Cu"):
        raise LoadError(f"{where}: is on layer {short_repr(layer)}")
    attr = one(node, "attr", where)
    fp = Footprint(ref, uq(node[1]), props.get("Value", ""), x, y, rot, "top" if layer == "F.Cu" else "bottom",
                   frozenset(t for t in attr[1:] if isinstance(t, str)) if attr else frozenset(), variants=bool(find(node, "variant")))
    for p in find(node, "pad"):
        fp.pads.append(_pad(p, fp))
        _margins(fp.pads[-1], p, node, margins)
    for g in node[2:]:
        if not isinstance(g, list):
            continue
        lay = _layer(g)
        _plotted_item(g, fp.at, board, where)
        if g[0] == "zone":
            _zone(g, board)
        if lay == "Edge.Cuts":
            _outline_item(g, fp.at, pieces, problems, where)
            board.edge_width = max(board.edge_width, _stroke(g))
        elif lay is not None and lay.split(".")[-1] in ("Fab", "CrtYd") and g[0] not in ("fp_text", "property", "fp_text_box"):
            pts = _points(g, where)
            if pts is None:
                fp.odd.setdefault(lay, []).append(g[0])
            else:
                fp.drawn.setdefault(lay, []).extend(pts)
    return fp


def _margins(pad: Pad, p, node, board: dict) -> None:
    """Growth of the pad's mask and paste openings: stated by the pad, else the footprint, else the board."""
    def stated(heads, default):
        for n in (p, node):
            for h in heads:
                v = _number(n, h, f"pad {pad.name}", None)
                if v is not None:
                    return v
        return default

    m = stated(("solder_mask_margin",), board["Mask"])
    a, r = stated(("solder_paste_margin",), board["Paste"]), stated(("solder_paste_margin_ratio", "solder_paste_ratio"), board["Ratio"])
    if not any(t.endswith(".Cu") for t in pad.layers):
        m = a = r = 0.0            # an opening of its own, not derived from copper
    pad.margin = {"Mask": (m, m), "Paste": (a + r * pad.w, a + r * pad.h), "Cu": (0.0, 0.0)}


def _primitives(p, where: str) -> list | None:
    """The drawings of a custom pad and its anchor, in the pad's frame; None if one of them is not interpreted."""
    w, h = _xy(p, "size", where)
    opt = one(p, "options", where)
    anchor = find(opt, "anchor") if opt is not None else []
    rect = bool(anchor) and anchor[0][1:] == ["rect"]
    out = [(rect_points(-w / 2, -h / 2, w / 2, h / 2), True, True, 0.0) if rect else ([(0.0, 0.0)], True, True, w / 2)]
    prim = one(p, "primitives", where)
    for g in prim[1:] if prim is not None else ():
        if not isinstance(g, list):
            return None
        pts = _points(g, where) if g[0].split("_", 1)[-1] in ("line", "rect", "circle", "arc", "poly") and not find(g, "radius") else None
        if pts is None:
            return None
        closed = g[0] in ("gr_rect", "gr_circle", "gr_poly")
        fill = find(g, "fill")
        filled = closed and (g[0] == "gr_poly" if not fill else fill[0][1:] not in (["no"], ["none"]))
        out.append((pts, closed, filled, _number(g, "width", where, 0.0) / 2))
    return out


def _pad(p, fp: Footprint) -> Pad:
    num = uq(p[1])
    where = f"pad {fp.ref}.{num}"
    at = one(p, "at", where, required=True)
    lx, ly = _xy(p, "at", where)
    ang = _f(at[3], where) if len(at) > 3 else 0.0
    w, h = _xy(p, "size", where)
    x, y = fp.at(lx, ly)
    drill, off = None, (0.0, 0.0)
    d = one(p, "drill", where)
    if d is not None:
        nums = [_f(t, where) for t in d[1:] if isinstance(t, str) and t != "oval"]
        if nums:
            drill = (nums[0], nums[1] if len(nums) > 1 else nums[0])
        if one(d, "offset", where) is not None:
            off = _xy(d, "offset", where)
    dx, dy = rotate(*off, ang)
    net = one(p, "net", where)
    lay = one(p, "layers", where)
    rr = one(p, "roundrect_rratio", where)
    regular = p[3] in ("circle", "rect", "oval", "roundrect") and not any(find(p, k) for k in ("chamfer", "padstack", "rect_delta"))
    removed = one(p, "remove_unused_layers", where)
    out = Pad(fp.ref, num, p[2], p[3], x, y, x + dx, y + dy, ang, w, h, tuple(uq(t) for t in lay[1:]) if lay else (),
              uq(net[-1]) if net is not None and is_quoted(net[-1]) and uq(net[-1]) else None, drill,
              _f(rr[1], where) if rr else 0.0, regular, removed is not None and removed[1:] != ["no"], stack=bool(find(p, "padstack")))
    out.heatsink = any("pad_prop_heatsink" in n for n in find(p, "property"))
    if find(p, "chamfer"):
        out.corner = _number(p, "chamfer_ratio", where, 0.0) * min(w, h)
    if find(p, "rect_delta"):
        out.corner = max(abs(t) for t in _xy(p, "rect_delta", where))
    if p[3] == "custom":
        out.primitives = _primitives(p, where)
    return out


def _points(g, where: str) -> list | None:
    """Points spanning an outline graphic (its centre line), or None if it is not interpreted."""
    kind = g[0].split("_", 1)[-1]
    if kind in ("line", "rect"):
        (a, b), (c, d) = _xy(g, "start", where), _xy(g, "end", where)
        return [(a, b), (c, d)] if kind == "line" else rect_points(a, b, c, d)
    if kind == "circle":
        c, e = _xy(g, "center", where), _xy(g, "end", where)
        return circle_points(c, math.hypot(e[0] - c[0], e[1] - c[1]))
    if kind == "arc" and find(g, "mid"):
        return arc3(_xy(g, "start", where), _xy(g, "mid", where), _xy(g, "end", where))
    if kind == "poly":
        pts = one(g, "pts", where, required=True)
        out: list = []
        for q in pts[1:]:
            if isinstance(q, list) and q and q[0] == "xy" and len(q) == 3:
                out.append((_f(q[1], where), _f(q[2], where)))
            elif isinstance(q, list) and q and q[0] == "arc":
                arc = arc3(_xy(q, "start", where), _xy(q, "mid", where), _xy(q, "end", where))
                if arc is None:
                    return None
                out += arc
            else:
                return None
        return out
    return None


def _outline_item(g, to_board, pieces, problems, where: str) -> None:
    kind = g[0].split("_", 1)[-1]
    if g[0] in ("property", "zone"):
        return
    pts = None if kind not in ("line", "rect", "circle", "arc", "poly") else _points(g, f"{where} outline")
    if pts is None or len(pts) < 2 or (kind == "rect" and find(g, "radius")):
        problems.append(f"{where}: an Edge.Cuts item ({g[0]}) is not interpreted")
        return
    closed = kind in ("rect", "circle", "poly")
    pieces.append(([to_board(*p) for p in pts], closed, kind in ("arc", "circle")))


def build_outline(pieces, problems=()) -> Outline:
    """Chain open pieces into closed contours. Anything that is not a clean set of closed, separate contours with exactly one
    outer contour is reported as a problem, and nothing may be concluded from it."""
    out = Outline(problems=list(problems), curved=any(p[2] for p in pieces))
    contours = [p[0] for p in pieces if p[1]]
    open_ = [p[0] for p in pieces if not p[1]]
    nodes: list = []

    def node(p) -> int:
        for i, q in enumerate(nodes):
            if math.hypot(p[0] - q[0], p[1] - q[1]) <= JOIN:
                return i
        nodes.append(p)
        return len(nodes) - 1

    if sum(len(c) for c in contours + open_) > MAX_OUTLINE or len(open_) > MAX_OUTLINE:
        out.problems.append("the outline has too many points")
        return out
    if not contours and not open_:
        out.problems.append("the board has no outline on Edge.Cuts")
        return out
    ends = [(node(c[0]), node(c[-1])) for c in open_]
    degree: dict = {}
    for a, b in ends:
        for n in (a, b):
            degree[n] = degree.get(n, 0) + 1
    if any(a == b for a, b in ends):
        out.problems.append("the outline contains a piece of no length")
    if any(d != 2 for d in degree.values()):
        out.problems.append("the outline is not closed, or branches")
    if out.problems:
        return out
    left = set(range(len(open_)))
    while left:
        i = min(left)
        left.discard(i)
        pts, (start, cur) = list(open_[i]), ends[i]
        while cur != start:
            j = next(k for k in sorted(left) if cur in ends[k])
            left.discard(j)
            piece = open_[j] if ends[j][0] == cur else open_[j][::-1]
            pts += piece[1:]
            cur = ends[j][1] if ends[j][0] == cur else ends[j][0]
        contours.append(pts[:-1])
    contours = [c for c in contours]
    if any(len(c) < 3 or area(c) < 1e-6 for c in contours):
        out.problems.append("the outline contains a contour without an area")
        return out
    every = [(i, k, e) for i, c in enumerate(contours) for k, e in enumerate(edges(c))]
    for n, (i, k, (a, b)) in enumerate(every):
        for j, m, (c, d) in every[n + 1:]:
            if max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0]):
                continue
            if crosses(a, b, c, d):
                out.problems.append("the outline crosses itself")
                return out
    contours.sort(key=area, reverse=True)
    outer = contours[0]
    for c in contours[1:]:
        if not all(inside(p, outer) or nearest(p, outer)[0] < JOIN for p in c):
            out.problems.append("there is more than one outer contour")
            return out
    for i, c in enumerate(contours[1:]):
        if any(inside(c[0], d) for j, d in enumerate(contours[1:]) if j != i):
            out.problems.append("a cutout lies inside another cutout")
            return out
    out.outer, out.holes = outer, contours[1:]
    return out
