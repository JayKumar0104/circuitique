"""Plane shapes as unions of polygons and discs, the shapes of Gerber apertures, and how two shapes are compared.

A shape is a list of pieces drawn in order; a piece is (points, radius, dark): a point, a polyline of two points, or a filled
polygon, grown by the radius."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from .geometry import bbox, circle_points, edges, inside, rect_points, rotate, seg_point

DIRECTIONS = tuple((math.cos(math.pi * k / 36), math.sin(math.pi * k / 36)) for k in range(72))
GRID = 21             # samples across the wider side of a shape
SLIP = 0.002          # mm: rounding and chords of arcs


@dataclass(frozen=True)
class Piece:
    points: tuple
    radius: float = 0.0
    dark: bool = True

    def covers(self, p, grow: float = 0.0) -> bool:
        r = self.radius + grow
        pts = self.points
        if len(pts) > 2 and inside(p, pts):
            if r >= 0:
                return True
            return all(_dist(p, a, b) >= -r for a, b in edges(pts))
        if r < 0:
            return False
        if len(pts) == 1:
            return math.hypot(p[0] - pts[0][0], p[1] - pts[0][1]) <= r
        return any(_dist(p, a, b) <= r for a, b in (edges(pts) if len(pts) > 2 else [pts]))

    def box(self) -> tuple:
        x1, y1, x2, y2 = bbox(self.points)
        return x1 - self.radius, y1 - self.radius, x2 + self.radius, y2 + self.radius


def _dist(p, a, b) -> float:
    q = seg_point(p, a, b)
    return math.hypot(p[0] - q[0], p[1] - q[1])


def stroke(points, radius: float, closed: bool = False) -> list:
    pairs = edges(points) if closed and len(points) > 2 else list(zip(points, points[1:])) or [(points[0], points[0])]
    return [Piece((tuple(a), tuple(b)), radius) for a, b in pairs]


def box(shape) -> tuple:
    b = [p.box() for p in shape if p.dark]
    return min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)


def covers(shape, p, grow: float = 0.0) -> bool:
    """Is the point dark in the end? ``grow`` enlarges (or shrinks) the dark pieces and does the opposite to the clear ones."""
    out = False
    for s in shape:
        if s.dark:
            out = out or s.covers(p, grow)
        elif out and s.covers(p, -grow):
            out = False
    return out


def support(shape, d) -> float:
    return max(max(x * d[0] + y * d[1] for x, y in s.points) + s.radius for s in shape if s.dark)


def differs(actual, low, high, tol: float) -> str:
    """How a shape departs from 'at least low, at most high'; empty if it does not. The hull is compared in 72 directions, the
    inside at sample points, so that holes, gaps and bulges count."""
    if not any(p.dark for p in actual):
        return "it draws nothing"
    if low:
        worst = max((support(low, d) - support(actual, d) for d in DIRECTIONS))
        if worst > tol:
            return f"it is up to {worst:.4f} mm smaller"
    if high:
        worst = max((support(actual, d) - support(high, d) for d in DIRECTIONS))
        if worst > tol:
            return f"it is up to {worst:.4f} mm larger"
    x1, y1, x2, y2 = box(list(actual) + list(high or low or []))
    step = max((x2 - x1) / GRID, (y2 - y1) / GRID, 1e-6)
    pts = [(x1 + step * (i + 0.5), y1 + step * (k + 0.5)) for i in range(math.ceil((x2 - x1) / step)) for k in range(math.ceil((y2 - y1) / step))]
    pts += [(x * 0.97, y * 0.97) for s in low or () for x, y in s.points] + [(0.0, 0.0)]
    for p in pts:
        if low and covers(low, p, -tol) and not covers(actual, p, tol):
            return f"it has a gap at ({p[0]:+.3f}, {p[1]:+.3f}) from its centre"
        if high and covers(actual, p, -tol) and not covers(high, p, tol):
            return f"it covers a place at ({p[0]:+.3f}, {p[1]:+.3f}) from its centre that it should not"
    return ""


# ---- apertures

def standard(kind: str, v: list) -> list | None:
    """Shape of a standard aperture (parameters in mm, the angle of a polygon in degrees); None if it is malformed."""
    need = {"C": 1, "R": 2, "O": 2, "P": 2}[kind]
    if len(v) < need:
        return None
    if kind == "C":
        out, hole = [Piece(((0.0, 0.0),), v[0] / 2)], v[1:]
    elif kind == "R":
        out, hole = [Piece(tuple(rect_points(-v[0] / 2, -v[1] / 2, v[0] / 2, v[1] / 2)))], v[2:]
    elif kind == "O":
        r = min(v[0], v[1]) / 2
        a = (v[0] / 2 - r, v[1] / 2 - r)
        out, hole = [Piece(((-a[0], -a[1]), a) if max(a) > 0 else ((0.0, 0.0),), r)], v[2:]
    else:
        if v[1] != int(v[1]) or not 3 <= v[1] <= 12:
            return None
        t = math.radians(v[2]) if len(v) > 2 else 0.0
        out = [Piece(tuple((v[0] / 2 * math.cos(t + 2 * math.pi * k / v[1]), v[0] / 2 * math.sin(t + 2 * math.pi * k / v[1])) for k in range(int(v[1]))))]
        hole = v[3:]
    if len(hole) > 1 or any(x <= 0 for x in v[:1]):
        return None
    return out + [Piece(((0.0, 0.0),), x / 2, False) for x in hole]


_TOKEN = re.compile(r"\s*(\$[0-9]+|[0-9]*\.?[0-9]+|[-+xX/()])")


def _value(expr: str, env: dict) -> float:
    """A macro expression: + - x / and parentheses over numbers and $n. Raises ValueError."""
    toks, pos = [], 0
    expr = expr.strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if m is None:
            raise ValueError(expr)
        toks.append(m.group(1))
        pos = m.end()

    def factor() -> float:
        t = toks.pop(0) if toks else ")"
        if t in "+-":
            return factor() * (-1 if t == "-" else 1)
        if t == "(":
            v = total()
            if not toks or toks.pop(0) != ")":
                raise ValueError(expr)
            return v
        if t[0] == "$":
            return env.get(int(t[1:]), 0.0)
        return float(t)

    def term() -> float:
        v = factor()
        while toks and toks[0] in "xX/":
            op, w = toks.pop(0), factor()
            if op == "/" and w == 0:
                raise ValueError(expr)
            v = v / w if op == "/" else v * w
        return v

    def total() -> float:
        v = term()
        while toks and toks[0] in "+-":
            v = v + term() if toks.pop(0) == "+" else v - term()
        return v

    out = total()
    if toks or not math.isfinite(out):
        raise ValueError(expr)
    return out


def macro(body: list, params: list, unit: float) -> list | None:
    """Shape of a macro aperture. ``body`` is its list of primitives as text. None for primitives that are not interpreted
    (thermals, moires); ValueError if it is malformed."""
    env = {i: v for i, v in enumerate(params, 1)}
    out: list = []
    for prim in body:
        if prim[:1] == "0" and (len(prim) == 1 or not prim[1].isdigit() and prim[1] != ","):
            continue
        m = re.match(r"\$([0-9]+)=(.*)\Z", prim, re.S)
        if m:
            env[int(m.group(1))] = _value(m.group(2), env)
            continue
        code, *rest = prim.split(",")
        code = code.strip()
        if code not in ("1", "20", "2", "21", "4", "5", "22"):
            return None
        a = [_value(x, env) for x in rest]
        if not a or a[0] not in (0.0, 1.0):
            raise ValueError(prim)
        dark = a[0] == 1.0
        need = {"1": (4, 5), "20": (7,), "2": (7,), "21": (6,), "22": (6,), "5": (6,)}.get(code)
        if need and len(a) not in need:
            raise ValueError(prim)
        if code == "1":
            pts, r, ang = [(a[2], a[3])], a[1] / 2, a[4] if len(a) == 5 else 0.0
        elif code in ("20", "2"):
            w, (x1, y1), (x2, y2), ang, r = a[1], a[2:4], a[4:6], a[6], 0.0
            n = math.hypot(x2 - x1, y2 - y1)
            if n == 0:                      # a line of no length draws nothing
                continue
            dx, dy = -(y2 - y1) / n * w / 2, (x2 - x1) / n * w / 2
            pts = [(x1 + dx, y1 + dy), (x2 + dx, y2 + dy), (x2 - dx, y2 - dy), (x1 - dx, y1 - dy)]
        elif code in ("21", "22"):
            w, h, (x, y), ang, r = a[1], a[2], a[3:5], a[5], 0.0
            o = (x, y) if code == "21" else (x + w / 2, y + h / 2)
            pts = rect_points(o[0] - w / 2, o[1] - h / 2, o[0] + w / 2, o[1] + h / 2)
        elif code == "4":
            n = a[1]
            if n != int(n) or not 1 <= n <= 20000 or len(a) != 2 * int(n) + 5:
                raise ValueError("an outline primitive has another number of points than it says")
            xy = a[2:-1]
            pts, ang, r = list(zip(xy[::2], xy[1::2]))[:-1], a[-1], 0.0
        else:
            if a[1] != int(a[1]) or not 3 <= a[1] <= 12:
                raise ValueError(prim)
            pts = [(a[2] + a[4] / 2 * math.cos(2 * math.pi * k / a[1]), a[3] + a[4] / 2 * math.sin(2 * math.pi * k / a[1])) for k in range(int(a[1]))]
            r, ang = 0.0, a[5]
        if r < 0:
            raise ValueError(prim)
        turned = [rotate(x, y, -ang) for x, y in pts]      # ``rotate`` is for y down
        out.append(Piece(tuple((x * unit, y * unit) for x, y in turned), r * unit, dark))
    return out


# ---- what a pad of the board should look like (Gerber axes, relative to the centre of the pad's copper)

def expected(pad, kind: str) -> tuple:
    """(low, high) shapes of a pad on a Cu, Mask or Paste layer. Both None if it should draw nothing; one of them None if that
    bound is not known. They differ where plotters may round a corner one way or another."""
    mx, my = pad.margin.get(kind, (0.0, 0.0))
    if pad.stack:
        return None, None
    if pad.shape == "custom":
        if pad.primitives is None:
            return None, None
        out = []
        m = min(mx, my)
        for pts, closed, filled, r in pad.primitives:
            q = tuple(_turn(pad, x, y) for x, y in pts)
            if filled:
                out.append(Piece(q, max(0.0, r + m)))
            else:
                out += stroke(q, max(0.0, r + m), closed)
        return (None if m < 0 or mx != my else out), out
    w, h = pad.w + 2 * mx, pad.h + 2 * my
    if w <= 1e-6 or h <= 1e-6:
        return [], []
    grow = max(mx, my, 0.0)
    if pad.shape == "circle":
        s = [Piece(((0.0, 0.0),), w / 2)]
        return s, s
    if pad.shape == "oval":
        s = _block(pad, w, h, min(w, h) / 2)
        return s, s
    if pad.corner:
        c = 0.0 if pad.shape in ("trapezoid",) else pad.rratio * min(pad.w, pad.h)
        if pad.shape == "trapezoid":
            k = pad.corner + 2 * max(abs(mx), abs(my))         # the slanted sides move by more than the margin
            low = _block(pad, w - k, h - k, 0.0) if min(w, h) > k else None
            return low, _block(pad, w + pad.corner, h + pad.corner, 0.0)
        k = max(pad.corner, c) + grow
        x, y = w / 2, h / 2
        pts = [(-x + k, -y), (x - k, -y), (x, -y + k), (x, y - k), (x - k, y), (-x + k, y), (-x, y - k), (-x, -y + k)]
        return [Piece(tuple(_turn(pad, *p) for p in pts))], _block(pad, w, h, 0.0)
    r = pad.rratio * min(pad.w, pad.h) if pad.shape == "roundrect" else 0.0
    radii = (max(0.0, r + grow), max(0.0, r + min(mx, my)), pad.rratio * min(w, h) if pad.shape == "roundrect" else 0.0) if kind != "Cu" else (r,)
    return _block(pad, w, h, min(max(radii), min(w, h) / 2)), _block(pad, w, h, min(*radii, min(w, h) / 2) if len(radii) > 1 else r)


def _turn(pad, x: float, y: float) -> tuple:
    a, b = rotate(x, y, pad.angle)
    return a, -b


def _block(pad, w: float, h: float, r: float) -> list:
    a, b = w / 2 - r, h / 2 - r
    if a <= 1e-9 and b <= 1e-9:
        return [Piece(((0.0, 0.0),), r)]
    pts = [(-a, 0.0), (a, 0.0)] if b <= 1e-9 else [(0.0, -b), (0.0, b)] if a <= 1e-9 else rect_points(-a, -b, a, b)
    return [Piece(tuple(_turn(pad, *p) for p in pts), r)]


# ---- polylines near each other

class Lines:
    """Segments in a grid, to ask whether a point is within a distance of one of them."""

    def __init__(self, segments, cell: float = 0.5):
        self.cell, self.grid, self.large = cell, {}, []
        for a, b in segments:
            x1, y1, x2, y2 = bbox([a, b])
            i1, k1, i2, k2 = (math.floor(v / cell) for v in (x1, y1, x2, y2))
            if (i2 - i1 + 1) * (k2 - k1 + 1) > 400:
                self.large.append((a, b))
                continue
            for i in range(i1, i2 + 1):
                for k in range(k1, k2 + 1):
                    self.grid.setdefault((i, k), []).append((a, b))

    def near(self, p, tol: float) -> bool:
        i1, k1, i2, k2 = (math.floor(v / self.cell) for v in (p[0] - tol, p[1] - tol, p[0] + tol, p[1] + tol))
        for i in range(i1, i2 + 1):
            for k in range(k1, k2 + 1):
                if any(_dist(p, a, b) <= tol for a, b in self.grid.get((i, k), ())):
                    return True
        return any(_dist(p, a, b) <= tol for a, b in self.large)


def outline_gap(a: list, b: list, tol: float) -> tuple | None:
    """A point of one set of closed contours that is not within ``tol`` of the other set; None if they agree."""
    for x, y in ((a, b), (b, a)):
        index = Lines([e for c in y for e in edges(c)])
        for c in x:
            for p, q in edges(c):
                for s in (p, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)):
                    if not index.near(s, tol):
                        return s
    return None


__all__ = ["Lines", "Piece", "SLIP", "box", "circle_points", "covers", "differs", "expected", "macro", "outline_gap", "standard", "stroke", "support"]
