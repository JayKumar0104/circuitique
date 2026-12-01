"""Small plane geometry in millimetres: convex shapes with a radius, polygons, arcs. Board file frame (x right, y down)."""
from __future__ import annotations

import math

SAGITTA = 0.0005      # mm: largest error when an arc is replaced by chords


def rotate(x: float, y: float, deg: float) -> tuple:
    """Rotate counter-clockwise as seen on screen (y down), with exact results at multiples of 90 degrees."""
    q = deg % 360
    exact = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}.get(q)
    c, s = exact or (math.cos(math.radians(q)), math.sin(math.radians(q)))
    return x * c + y * s, -x * s + y * c


def bbox(points) -> tuple | None:
    pts = list(points)
    if not pts:
        return None
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def rect_points(x1, y1, x2, y2) -> list:
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def seg_point(p, a, b) -> tuple:
    """Nearest point to ``p`` on the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    return a[0] + t * dx, a[1] + t * dy


def edges(poly) -> list:
    return [(poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly))]


def nearest(p, poly) -> tuple:
    """(distance, nearest boundary point) of ``p`` to the polygon's boundary."""
    best = None
    for a, b in edges(poly):
        q = seg_point(p, a, b)
        d = math.hypot(p[0] - q[0], p[1] - q[1])
        if best is None or d < best[0]:
            best = (d, q)
    return best


def inside(p, poly) -> bool:
    """Even-odd rule; points on the boundary are decided by the caller through ``nearest``."""
    hit = False
    for (x1, y1), (x2, y2) in edges(poly):
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def crosses(a, b, c, d, eps: float = 1e-9) -> bool:
    """Proper crossing of two segments (touching does not count)."""
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    return ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and ((d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps))


def area(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges(poly))) / 2


def circle_through(a, m, b) -> tuple | None:
    """(centre, radius) of the circle through three points; None if they are on one line."""
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if abs(d) < 1e-12:
        return None
    sa, sm, sb = (p[0] ** 2 + p[1] ** 2 for p in (a, m, b))
    x = (sa * (m[1] - b[1]) + sm * (b[1] - a[1]) + sb * (a[1] - m[1])) / d
    y = (sa * (b[0] - m[0]) + sm * (a[0] - b[0]) + sb * (m[0] - a[0])) / d
    return (x, y), math.hypot(a[0] - x, a[1] - y)


def arc_points(a, b, centre, sweep: float) -> list:
    """Points from ``a`` to ``b`` around ``centre``; ``sweep`` (radians, signed) is the turn in x/y axes. The axis extremes
    are always included, so that bounding boxes are exact."""
    r = math.hypot(a[0] - centre[0], a[1] - centre[1])
    t0 = math.atan2(a[1] - centre[1], a[0] - centre[0])
    step = 2 * math.acos(max(-1.0, 1 - SAGITTA / r)) if r > SAGITTA else math.pi / 4
    n = max(2, min(2000, math.ceil(abs(sweep) / step)))
    angles = {i / n for i in range(1, n)}
    for k in range(-8, 9):
        f = (k * math.pi / 2 - t0) / sweep if sweep else 0
        if 1e-9 < f < 1 - 1e-9:
            angles.add(f)
    return [a] + [(centre[0] + r * math.cos(t0 + f * sweep), centre[1] + r * math.sin(t0 + f * sweep)) for f in sorted(angles)] + [b]


def arc3(a, m, b) -> list | None:
    """Points of the arc from a through m to b; None if it is degenerate."""
    c = circle_through(a, m, b)
    if c is None:
        return None
    (x, y), _ = c
    t = [math.atan2(p[1] - y, p[0] - x) for p in (a, m, b)]
    full = (t[2] - t[0]) % (2 * math.pi)
    if (t[1] - t[0]) % (2 * math.pi) > full:
        full -= 2 * math.pi
    return arc_points(a, b, (x, y), full)


def circle_points(centre, r: float) -> list:
    p = (centre[0] + r, centre[1])
    return arc_points(p, p, centre, 2 * math.pi)[:-1]


def shape_distance(p: list, q: list) -> float:
    """Signed separation of two convex point sets (1 point, 2 points or a convex polygon): the distance between them, or
    minus the penetration depth."""
    depth = math.inf
    for poly in (p, q):
        n = len(poly)
        pairs = [(poly[0], poly[1]), ] if n == 2 else [(poly[i], poly[(i + 1) % n]) for i in range(n)] if n > 2 else []
        for a, b in pairs:
            dx, dy = b[0] - a[0], b[1] - a[1]
            d = math.hypot(dx, dy)
            if d == 0:
                continue
            axes = [(-dy / d, dx / d)] + ([(dx / d, dy / d)] if n == 2 else [])
            for ax in axes:
                lo1, hi1 = _project(p, ax)
                lo2, hi2 = _project(q, ax)
                depth = min(depth, hi1 - lo2, hi2 - lo1)
    if len(p) == 1 and len(q) == 1:
        return math.hypot(p[0][0] - q[0][0], p[0][1] - q[0][1])
    if depth > 0 and depth != math.inf:
        return -depth
    best = math.inf
    for x, y in ((p, q), (q, p)):
        ed = [(y[0], y[0])] if len(y) == 1 else [(y[0], y[1])] if len(y) == 2 else edges(y)
        for v in x:
            for a, b in ed:
                s = seg_point(v, a, b)
                best = min(best, math.hypot(v[0] - s[0], v[1] - s[1]))
    return best


def _project(poly, ax) -> tuple:
    d = [x * ax[0] + y * ax[1] for x, y in poly]
    return min(d), max(d)
