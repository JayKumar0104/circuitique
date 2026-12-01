"""Everything plotted on a copper, mask or paste layer against the board: pad shapes, tracks, fills, drawings, openings."""
from __future__ import annotations

import math

from .common import EPS
from .geometry import bbox, edges, inside, shape_distance
from .gerber import Draw, Flash, Region
from .shapes import SLIP, Lines, Piece, box, covers, differs, expected, outline_gap, stroke

MAX_LISTED = 20       # findings of one kind per layer; the rest are counted
CURVE = 0.006         # mm: chords of the curves in custom pads


def flash_differs(f, g, o, pad, kind: str) -> str | None:
    """How a flash (or region) differs in shape from the pad; "" if it does not, None if that cannot be compared."""
    if o is None or (isinstance(o, Flash) and g.shapes[o.ap] is None):
        return None
    cache = f.__dict__.setdefault("shape_cache", {})
    key = None
    if isinstance(o, Flash):
        custom = None if pad.primitives is None else tuple((tuple(p), c, d, r) for p, c, d, r in pad.primitives)
        key = (id(g), o.ap, kind, pad.shape, pad.w, pad.h, pad.angle, pad.rratio, pad.corner, pad.stack, pad.margin.get(kind), custom)
        if key in cache:
            return cache[key]
    low, high = expected(pad, kind)
    if low is None and high is None:
        return None
    if not low and not high:
        out = "the board gives it nothing here"
    else:
        c = f.pos(pad.cx, pad.cy)
        actual = g.shapes[o.ap] if key else [Piece(tuple((x - c[0], y - c[1]) for x, y in p.points), p.radius, p.dark) for p in g.drawn(o)]
        tol = max(f.cfg.tolerance, SLIP) + EPS
        out = differs(actual, low, high, max(tol, CURVE) if pad.shape == "custom" or pad.corner or not key else tol)
    if pad.corner or low is None:
        f.c.caveat(f"compared only within bounds (chamfer, taper, or a margin that shrinks a custom pad) on {kind}: pads of shape "
                   f"{'chamfered' if pad.corner and pad.shape != 'trapezoid' else pad.shape}")
    if key:
        cache[key] = out
    return out


def erased(g, flash) -> bool:
    """Does something drawn later in clear polarity cover the centre of the flash, with nothing dark over it again?"""
    if not g.clear:
        return False
    later = sorted((o for o in [*g.flashes, *g.lines, *g.areas] if o.seq > flash.seq), key=lambda o: o.seq)
    dark = True
    for o in later:
        if o.dark != dark:
            s = g.drawn(o)
            if s and covers(s, (flash.x, flash.y)):
                dark = o.dark
    return not dark


def _report(c, rows: list, what: str, layer: str) -> None:
    for kind, msg, *items in rows[:MAX_LISTED]:
        c.fail(kind, msg, *items)
    if len(rows) > MAX_LISTED:
        c.fail(rows[MAX_LISTED][0], f"{layer}: {len(rows) - MAX_LISTED} further {what} differ", layer)


def _mid(pts) -> tuple:
    if len(pts) == 2:
        return (pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2
    return pts[len(pts) // 2]


def _true_mid(pts) -> tuple:
    """Middle of an arc by length, so that differently divided arcs compare."""
    total = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
    run = 0.0
    for a, b in zip(pts, pts[1:]):
        d = math.dist(a, b)
        if run + d >= total / 2 and d > 0:
            t = (total / 2 - run) / d
            return a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
        run += d
    return pts[0]


def _tracks(f, layer: str, name: str, g) -> set:
    """Match draws with tracks. Returns the ids of the draws that a track explains."""
    c, tol = f.c, f.cfg.tolerance + EPS
    grid: dict = {}
    cell = max(0.5, 4 * tol)
    for d in g.lines:
        if d.dark:
            m = _true_mid(d.points) if d.arc else _mid(d.points)
            grid.setdefault((math.floor(m[0] / cell), math.floor(m[1] / cell)), []).append((d, m))
    known: set = set()
    bad = []
    for t in (t for t in f.geo.tracks if t.layer == layer):
        pts = [f.pos(*p) for p in t.points]
        if math.dist(pts[0], pts[-1]) < 1e-6 and not t.arc:
            continue
        c.compared += 1
        m = _true_mid(pts) if t.arc else _mid(pts)
        slack = tol + (SLIP if t.arc else 0)
        i, k = math.floor(m[0] / cell), math.floor(m[1] / cell)
        same, near = False, None
        for d, dm in [x for a in (-1, 0, 1) for b in (-1, 0, 1) for x in grid.get((i + a, k + b), ())]:
            if d.arc != t.arc or math.dist(m, dm) > slack:
                continue
            ends = (d.points[0], d.points[-1])
            if min(max(math.dist(pts[0], ends[0]), math.dist(pts[-1], ends[1])), max(math.dist(pts[0], ends[1]), math.dist(pts[-1], ends[0]))) > slack:
                continue
            w = g.width(d)
            net = None if d.net in ("", "N/C") else d.net
            if w is None or abs(w - t.width) > max(f.cfg.tolerance, SLIP) + EPS:
                near = f"it is {'not round' if w is None else f'{w:.4f} mm wide'} in {name}, {t.width:g} mm on the board"
            elif d.net is not None and net != t.net:
                near = f"it is on net {net!r} in {name}, {t.net!r} on the board"
            else:
                same = True
            known.add(id(d))
        if not same:
            where = f"({pts[0][0]:.4f}, {pts[0][1]:.4f}) to ({pts[-1][0]:.4f}, {pts[-1][1]:.4f})"
            bad.append(("fab.track" if near else "fab.track_missing", f"{layer}: the track from {where}, net {t.net}: {near or f'it is not in {name}'}",
                        layer, "track", t.net or ""))
    _report(c, bad, "tracks", layer)
    return known


def _fills(f, layer: str, name: str, g) -> set:
    c = f.c
    tol = max(f.cfg.tolerance, SLIP) + EPS
    known: set = set()
    bad = []
    boxes = [(r, bbox(r.contours[0])) for r in g.areas if r.dark and len(r.contours) == 1]
    for z in (z for z in f.geo.fills if z.layer == layer):
        pts = [f.pos(*p) for p in z.points]
        zb = bbox(pts)
        c.compared += 1
        hits = [r for r, b in boxes if max(abs(p - q) for p, q in zip(b, zb)) <= tol and r.p is None]
        fit = [r for r in hits if outline_gap([pts], [r.contours[0]], tol) is None]
        for r in fit:
            known.add(id(r))
        if fit and any(r.net is None or (r.net if r.net not in ("", "N/C") else None) == z.net for r in fit):
            continue
        what = (f"is on net {fit[0].net!r} in {name}" if fit else f"has another shape in {name}" if hits else f"is not in {name}")
        for r in hits:
            known.add(id(r))
        bad.append(("fab.fill" if hits else "fab.fill_missing", f"{layer}: the filled area with net {z.net} around ({zb[0]:.3f}, {zb[1]:.3f}) to "
                    f"({zb[2]:.3f}, {zb[3]:.3f}) {what}", layer, "fill", z.net or ""))
    _report(c, bad, "filled areas", layer)
    return known


class _Drawings:
    """Drawings of the board on one layer: what they explain in the file, and whether the file has them."""

    def __init__(self, f, layer: str):
        self.f, self.layer = f, layer
        self.tol = max(f.cfg.tolerance, SLIP) + EPS
        mine = [x for x in f.geo.graphics if x.layer == layer]
        self.opaque = [x.where for x in mine if x.points is None] + (["a zone without a stored fill"] if layer in f.geo.unfilled else [])
        self.known = []
        for x in mine:
            if x.points is not None:
                pts = [f.pos(*p) for p in x.points]
                segs = edges(pts) if x.closed else list(zip(pts, pts[1:]))
                self.known.append((x, pts, segs, Lines(segs)))

    def explain(self, g, o) -> bool:
        for x, pts, _segs, index in self.known:
            if isinstance(o, Draw):
                w = g.width(o)
                if x.filled and w is not None and all(inside(q, pts) or index.near(q, self.tol + x.width / 2) for q in _rim(g.drawn(o))):
                    return True             # a filled shape drawn by its line alone
                if w is None or w > x.width + self.tol:
                    continue
                probe = o.points if len(o.points) > 2 else [o.points[0], _mid(o.points), o.points[1]]
                if all(index.near(p, self.tol + SLIP) for p in probe):
                    return True
            elif isinstance(o, Region):
                if x.filled and x.closed and all(index.near(p, self.tol + SLIP + x.width / 2) for c in o.contours for p in c) and len(o.contours) == 1:
                    return True
                if not x.filled and all(index.near(p, self.tol + SLIP + x.width / 2) for c in o.contours for p in c):
                    return True
            elif x.filled and g.drawn(o) and all(inside(q, pts) or index.near(q, self.tol + x.width / 2) for q in _rim(g.drawn(o))):
                return True
        return False

    def check(self, name: str, g) -> None:
        """Every drawing the board has is dark in the file, along its line and inside its fill."""
        if not self.known:
            return
        shapes = [s for o in [*g.lines, *g.areas, *g.flashes] if o.dark for s in [g.drawn(o)] if s]
        area = bbox(p for _, pts, _, _ in self.known for p in pts)
        step = max(1.0, (area[2] - area[0]) / 200, (area[3] - area[1]) / 200)
        grid: dict = {}
        for s in shapes:
            b = box(s)
            lo = [max(math.floor((b[k] - self.tol - area[k]) / step), -1) for k in (0, 1)]
            hi = [min(math.floor((b[k + 2] + self.tol - area[k]) / step), math.floor((area[k + 2] - area[k]) / step) + 1) for k in (0, 1)]
            for i in range(lo[0], hi[0] + 1):
                for k in range(lo[1], hi[1] + 1):
                    grid.setdefault((i, k), []).append((b, s))

        def dark(p) -> bool:
            near = grid.get((math.floor((p[0] - area[0]) / step), math.floor((p[1] - area[1]) / step)), ())
            return any(b[0] - self.tol <= p[0] <= b[2] + self.tol and b[1] - self.tol <= p[1] <= b[3] + self.tol and covers(s, p, self.tol) for b, s in near)

        for x, pts, segs, _ in self.known:
            self.f.c.compared += 1
            probes = []
            for a, b in segs:
                n = min(200, math.ceil(math.dist(a, b) / max(x.width, 0.2)) or 1)
                probes += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1)]
            if x.filled and x.closed and len(pts) > 2:
                x1, y1, x2, y2 = bbox(pts)
                probes += [q for q in ((x1 + (x2 - x1) * (i + 0.5) / 7, y1 + (y2 - y1) * (k + 0.5) / 7) for i in range(7) for k in range(7)) if inside(q, pts)]
            if not all(dark(p) for p in probes):
                self.f.c.fail("fab.drawing", f"{self.layer}: a drawing of the board ({x.where}) is not, or not completely, in {name}", self.layer, "drawing")


def _rim(shape) -> list:
    out = []
    for s in shape:
        for x, y in s.points:
            out += [(x + s.radius * a, y + s.radius * b) for a, b in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1), (.7, .7), (-.7, .7), (.7, -.7), (-.7, -.7))]
    return out


def _near_edges(piece, b, r: float) -> list:
    """Edges of the piece that come near a box."""
    pts = piece.points
    if len(pts) <= 2:
        return [pts]
    return [(p, q) for p, q in edges(pts) if min(p[0], q[0]) <= b[2] + r and max(p[0], q[0]) >= b[0] - r
            and min(p[1], q[1]) <= b[3] + r and max(p[1], q[1]) >= b[1] - r]


def _touches(shape, other) -> bool:
    for a in shape:
        ab = a.box()
        for b in other:
            bb = b.box()
            if ab[0] > bb[2] or bb[0] > ab[2] or ab[1] > bb[3] or bb[1] > ab[3]:
                continue
            for p in (a.points, b.points):
                q = b.points if p is a.points else a.points
                if len(p) > 2 and any(inside(v, p) for v in q):
                    return True
            r = a.radius + b.radius + EPS
            mine, theirs = (_near_edges(x, y.box(), r) for x, y in ((a, b), (b, a)))
            for s in mine:
                for t in theirs:
                    if shape_distance(list(s), list(t)) <= r:
                        return True
    return False


def _copper_of_nets(f, layer: str) -> list:
    out = []
    for fp in f.geo.footprints.values():
        for p in fp.pads:
            if p.on(layer):
                low, high = expected(p, "Cu")
                c = f.pos(p.cx, p.cy)
                r = math.hypot(p.w, p.h) / 2
                out.append([Piece(tuple((x + c[0], y + c[1]) for x, y in s.points), s.radius) for s in high or low or [Piece(((0.0, 0.0),), r)]])
    out += [[Piece((f.pos(v.x, v.y),), v.size / 2)] for v in f.geo.vias]
    out += [stroke([f.pos(*p) for p in t.points], t.width / 2) for t in f.geo.tracks if t.layer == layer]
    out += [[Piece(tuple(f.pos(*p) for p in z.points))] for z in f.geo.fills if z.layer == layer]
    return out


def check_copper(f, layer: str, name: str, g) -> None:
    """Tracks, filled areas and drawings. Copper in the file that nothing on the board explains is a failure; where the board has
    text or the like on the layer, it is undecided if it touches other copper, and named in a caveat if not."""
    c = f.c
    known = _tracks(f, layer, name, g) | _fills(f, layer, name, g)
    drawings = _Drawings(f, layer)
    drawings.check(name, g)
    outer = layer in ("F.Cu", "B.Cu") and any(fl.p for fl in g.flashes)
    rest = [o for o in g.lines if id(o) not in known] + [o for o in g.areas if id(o) not in known and o.p is None]
    if outer or not any(fl.p for fl in g.flashes) and not any(p.on(layer) for fp in f.geo.footprints.values() for p in fp.pads):
        rest += [fl for fl in g.flashes if fl.p is None and not fl.function.startswith("ViaPad")]
    rest = [o for o in rest if o.dark and not drawings.explain(g, o)]
    bad, loose = [], 0
    nets = None
    for o in rest:
        at = bbox(o.contours[0])[:2] if isinstance(o, Region) else _mid(o.points) if isinstance(o, Draw) else (o.x, o.y)
        what = {Draw: "a track", Region: "a filled area", Flash: "a pad"}[type(o)]
        text = f"{name} has {what} near ({at[0]:.4f}, {at[1]:.4f}), net {o.net or None!r}, that the board does not have on {layer}"
        if not drawings.opaque or o.net not in (None, "", "N/C") and layer not in f.geo.unfilled:
            bad.append(("fab.copper_extra", text, layer, what.split()[-1]))
            continue
        nets = _copper_of_nets(f, layer) if nets is None else nets
        s = g.drawn(o)
        if layer in f.geo.unfilled or s is None or any(_touches(s, n) for n in nets):
            c.unsure("fab.copper_unclear", f"{text}; the board has {drawings.opaque[0]} there, which is not interpreted", layer)
        else:
            loose += 1
    _report(c, bad, "objects", layer)
    if loose:
        c.caveat(f"{layer}: {loose} object(s) that touch no pad, via, track or filled area were taken for {', '.join(sorted(set(drawings.opaque))[:3])} and not compared")
    elif drawings.opaque and not rest:
        c.caveat(f"{layer}: not compared: {', '.join(sorted(set(drawings.opaque))[:3])}")


def check_openings(f, kind: str) -> None:
    """Openings of the mask or the paste layers: every pad's, with its size, every open via's and drawing's, and no others."""
    c = f.c
    for side in ("F", "B"):
        layer = f"{side}.{kind}"
        pads = [p for fp in f.geo.footprints.values() for p in fp.pads if p.on(layer) and expected(p, kind) != ([], [])]
        got = f.files.layers().get(layer, [])
        if not pads and not got:
            continue
        if len(got) != 1:
            c.unsure("fab.layer_unavailable", f"{layer} is not in exactly one readable file, so it was not compared with the board", layer)
            continue
        name, g = got[0], f.files.gerbers[got[0]]
        if g.clear:
            c.unsure("fab.clear_polarity", f"{name} draws {g.clear} object(s) in clear polarity, which may erase openings; that is not evaluated", layer)
        known = _pad_openings(f, kind, layer, name, g, pads)
        if kind == "Mask":
            _via_openings(f, side, layer, name, g, known)
        known |= _fills(f, layer, name, g)
        drawings = _Drawings(f, layer)
        drawings.check(name, g)
        bad = []
        unclear = 0
        nears = None
        for o in [*g.flashes, *g.lines, *g.areas]:
            if not o.dark or id(o) in known or drawings.explain(g, o):
                continue
            at = bbox(o.contours[0])[:2] if isinstance(o, Region) else _mid(o.points) if isinstance(o, Draw) else (o.x, o.y)
            if isinstance(o, Region) and kind == "Mask" and f.geo.mask_min_width > 0:     # KiCad fills webs that are too narrow
                nears = _opening_shapes(f, kind, pads) if nears is None else nears
                probes = [q for r in o.contours for a, b in edges(r) for q in (a, _mid([a, b]))]
                if all(any(covers(s, p, f.geo.mask_min_width + CURVE) for s in nears) for p in probes):
                    continue
            if drawings.opaque:
                unclear += 1
                continue
            bad.append(("fab.opening_extra", f"{name}: an opening near ({at[0]:.4f}, {at[1]:.4f}) belongs to nothing on the board's {layer}", layer))
        if unclear:
            c.unsure("fab.opening_unclear", f"{name}: {unclear} opening(s) belong to no pad, and the board has {drawings.opaque[0]} on {layer}, which is not interpreted", layer)
        _report(c, bad, "openings", layer)


def _opening_shapes(f, kind: str, pads) -> list:
    out = []
    for p in pads:
        low, high = expected(p, kind)
        c = f.pos(p.cx, p.cy)
        out.append([Piece(tuple((x + c[0], y + c[1]) for x, y in s.points), s.radius) for s in high or low or [Piece(((0.0, 0.0),), math.hypot(p.w, p.h) / 2)]])
    return out


def _pad_openings(f, kind: str, layer: str, name: str, g, pads) -> set:
    """Pair pads with flashes or regions at their place, preferring those of the right shape."""
    c, tol = f.c, f.cfg.tolerance + EPS
    cell = max(0.5, 4 * tol)
    grid: dict = {}
    for fl in g.flashes:
        if fl.dark:
            grid.setdefault((math.floor(fl.x / cell), math.floor(fl.y / cell)), []).append(fl)
    known: set = set()
    bad = []
    used: set = set()
    boxes = [(r, bbox(q for k in r.contours for q in k)) for r in g.areas if r.dark]
    for p in pads:
        x, y = f.pos(p.cx, p.cy)
        i, k = math.floor(x / cell), math.floor(y / cell)
        near = [fl for a in (-1, 0, 1) for b in (-1, 0, 1) for fl in grid.get((i + a, k + b), ()) if math.hypot(fl.x - x, fl.y - y) <= tol]
        near += [r for r, b in boxes if b[0] - tol <= x <= b[2] + tol and b[1] - tol <= y <= b[3] + tol and flash_differs(f, g, r, p, kind) == ""]
        c.compared += 1
        if not near and kind == "Mask" and f.geo.mask_min_width > 0 and _covered(f, p, kind, [(g.drawn(r), b) for r, b in boxes]):
            c.caveat(f"{layer}: the board has a minimum web, so openings are merged; those of {p.ref} were compared at points, not as shapes")
            continue
        if not near:
            if expected(p, kind) == (None, None):
                c.unsure("fab.opening_unclear", f"{p.name}: no flash on {layer} at its position; its shape is not interpreted", p.name, layer)
            else:
                bad.append(("fab.opening_missing", f"{p.name} has no {kind.lower()} opening on {layer} in {name}", p.name, layer))
            continue
        why, o = min(((flash_differs(f, g, o, p, kind), o) for o in near), key=lambda t: (t[0] not in ("",), id(t[1]) in used, t[0] is None, t[1].seq))
        used.add(id(o))
        known.add(id(o))
        if why is None:
            c.caveat(f"the {kind.lower()} opening of {p.name} on {layer} was compared by position, not by shape")
        elif why:
            bad.append(("fab.opening_size", f"the {kind.lower()} opening of {p.name} on {layer} in {name}: {why}", p.name, layer))
        if isinstance(o, Flash) and erased(g, o):
            bad.append(("fab.erased", f"the {kind.lower()} opening of {p.name} on {layer} is erased by clear polarity in {name}", p.name, layer))
    _report(c, bad, "openings", layer)
    return known


def _covered(f, pad, kind: str, areas) -> bool:
    """Is the opening this pad needs open at its centre and along its rim, whatever shape the file gives it?"""
    low, _ = expected(pad, kind)
    if not low:
        return False
    x, y = f.pos(pad.cx, pad.cy)
    inset = CURVE + f.cfg.tolerance
    rim = [(0.0, 0.0)] + [q for q in _rim(low) if covers(low, q, EPS)]
    for q in rim:
        n = math.hypot(*q)
        k = max(0.0, 1 - 1.5 * inset / n) if n else 0.0
        p = (x + q[0] * k, y + q[1] * k)
        if not any(b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3] and covers(s, p) for s, b in areas):
            return False
    return True


def _via_openings(f, side: str, layer: str, name: str, g, known: set) -> None:
    c, tol = f.c, f.cfg.tolerance + EPS
    size = {}
    for fl in g.flashes:
        if fl.dark and id(fl) not in known:
            size.setdefault((round(fl.x, 2), round(fl.y, 2)), []).append(fl)
    bad = []
    unclear = 0
    for v in f.geo.vias:
        x, y = f.pos(v.x, v.y)
        want = v.size + 2 * f.geo.mask_margin
        k = (round(x, 2), round(y, 2))
        here = [fl for a in (-.01, 0, .01) for b in (-.01, 0, .01) for fl in size.get((round(k[0] + a, 2), round(k[1] + b, 2)), ())
                if math.hypot(fl.x - x, fl.y - y) <= tol]
        state = v.open.get(side)
        fit = [fl for fl in here if (g.size(fl.ap) or (0, 0))[0] - want <= max(f.cfg.tolerance, SLIP) + EPS and len(g.shapes[fl.ap] or ()) == 1]
        exact = [fl for fl in fit if g.size(fl.ap)[0] - want >= -max(f.cfg.tolerance, SLIP) - EPS]
        c.compared += 1
        if state is None:
            unclear += 1
            known.update(id(fl) for fl in exact)
        elif state and not exact:
            bad.append(("fab.via_opening", f"the via at ({x:.4f}, {y:.4f}), net {v.net}, is open in the mask on the board and has no such opening on {layer} in {name}", layer, "via"))
            known.update(id(fl) for fl in here)
        elif state:
            known.update(id(fl) for fl in exact)
        elif here:
            bad.append(("fab.via_opening", f"the via at ({x:.4f}, {y:.4f}), net {v.net}, is covered on the board and open on {layer} in {name}", layer, "via"))
            known.update(id(fl) for fl in here)
    if unclear:
        c.caveat(f"{layer}: the board file does not say in a way that is interpreted whether {unclear} via(s) are covered by the mask; both were accepted")
    _report(c, bad, "vias", layer)


__all__ = ["check_copper", "check_openings", "erased", "flash_differs"]
