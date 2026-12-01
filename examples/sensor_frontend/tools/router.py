"""Small two-layer grid router for the example board (A*, 8 directions). Not a general tool, not needed to USE Circuitique.

Coordinates are integer grid steps of G mm in a frame with the origin at the upper-left board corner, y down.
Obstacles are rectangles in mm; a cell is blocked when a track or via centred there would be closer than the clearance.
"""
import heapq
import math

G = 0.1
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
LEN = [1, math.sqrt(2)] * 4
VIA_COST, TURN_COST, BACK_COST = 40, 4, 1.6


class Router:
    def __init__(self, w, h, clearance, edge, via_dia, pads, keepouts):
        """pads: (net, x0, y0, x1, y1, layers); keepouts: (x0, y0, x1, y1), all nets, both layers."""
        self.w, self.h, self.clr, self.edge, self.via = w, h, clearance, edge, via_dia
        self.nx, self.ny = round(w / G) + 1, round(h / G) + 1
        self.obst = [(n, a, b, c, d, ls) for n, a, b, c, d, ls in pads] + [(None, a, b, c, d, (0, 1)) for a, b, c, d in keepouts]
        self.holes = []                     # via centres, for hole-to-hole spacing

    def blocked(self, net, half):
        """Per-layer bytearray of cells where copper of half-width `half` on `net` may not be centred."""
        maps = [bytearray(self.nx * self.ny) for _ in range(2)]
        e = math.ceil((self.edge + half) / G - 1e-9)       # cells from each edge
        for m in maps:
            for j in range(self.ny):
                if j < e or j > self.ny - 1 - e:
                    m[j * self.nx:(j + 1) * self.nx] = b"\1" * self.nx
                else:
                    m[j * self.nx:j * self.nx + e] = m[(j + 1) * self.nx - e:(j + 1) * self.nx] = b"\1" * e
        r = self.clr + half - 1e-6
        for n, x0, y0, x1, y1, ls in self.obst:
            if n == net:
                continue
            i0, i1 = max(0, math.ceil((x0 - r) / G)), min(self.nx - 1, math.floor((x1 + r) / G))
            j0, j1 = max(0, math.ceil((y0 - r) / G)), min(self.ny - 1, math.floor((y1 + r) / G))
            for j in range(j0, j1 + 1):
                dy = max(y0 - j * G, 0, j * G - y1)
                for i in range(i0, i1 + 1):
                    dx = max(x0 - i * G, 0, i * G - x1)
                    if dx * dx + dy * dy < r * r:
                        for la in ls:
                            maps[la][j * self.nx + i] = 1
        return maps

    def via_map(self, net):
        m = self.blocked(net, self.via / 2)
        out = bytearray(a | b for a, b in zip(*m))
        for n, x0, y0, x1, y1, ls in self.obst:            # no via in any pad, own net included
            if n != net or (x1 - x0) < 0.05:
                continue
            r = self.via / 2 + 0.1
            for j in range(max(0, int((y0 - r) / G)), min(self.ny - 1, int((y1 + r) / G) + 1) + 1):
                for i in range(max(0, int((x0 - r) / G)), min(self.nx - 1, int((x1 + r) / G) + 1) + 1):
                    if x0 - r < i * G < x1 + r and y0 - r < j * G < y1 + r:
                        out[j * self.nx + i] = 1
        for hx, hy in self.holes:
            r = self.via + 0.2
            for j in range(max(0, int((hy - r) / G)), min(self.ny - 1, int((hy + r) / G) + 1) + 1):
                for i in range(max(0, int((hx - r) / G)), min(self.nx - 1, int((hx + r) / G) + 1) + 1):
                    if (i * G - hx) ** 2 + (j * G - hy) ** 2 < r * r:
                        out[j * self.nx + i] = 1
        return out

    def search(self, net, width, starts, goals):
        """A* from any start state to any goal; states are (layer, i, j). goals None: stop where a via may be placed."""
        maps, vias = self.blocked(net, width / 2), self.via_map(net)
        nx, want = self.nx, goals
        if want:
            gi0, gi1 = min(g[1] for g in want), max(g[1] for g in want)
            gj0, gj1 = min(g[2] for g in want), max(g[2] for g in want)

        def est(s):
            if not want:
                return 0
            dx, dy = max(gi0 - s[1], 0, s[1] - gi1), max(gj0 - s[2], 0, s[2] - gj1)
            return max(dx, dy) + 0.414 * min(dx, dy)
        best, prev, heap, n = {}, {}, [], 0
        for s in sorted(starts):
            best[(s, -1)] = 0
            heap.append((est(s), n, 0, s, -1))
            n += 1
        heapq.heapify(heap)
        done = set()
        while heap:
            _, _, g, s, d = heapq.heappop(heap)
            if (s, d) in done:
                continue
            done.add((s, d))
            la, i, j = s
            if (want and s in want) or (not want and la == 0 and not vias[j * nx + i]):
                path, key = [], (s, d)
                while key:
                    path.append(key[0])
                    key = prev.get(key)
                return path[::-1]
            steps = []
            for k, (dx, dy) in enumerate(DIRS):
                if d >= 0 and min((k - d) % 8, (d - k) % 8) > 1:      # at most 45 degrees at a bend
                    continue
                a, b = i + dx, j + dy
                if 0 <= a < nx and 0 <= b < self.ny and not maps[la][b * nx + a]:
                    steps.append(((la, a, b), k, LEN[k] * (BACK_COST if la else 1) + (TURN_COST if d not in (-1, k) else 0)))
            if want and not vias[j * nx + i]:
                steps.append(((1 - la, i, j), -1, VIA_COST))
            for t, k, c in steps:
                if g + c < best.get((t, k), 1e18):
                    best[(t, k)] = g + c
                    prev[(t, k)] = (s, d)
                    n += 1
                    heapq.heappush(heap, (g + c + est(t), n, g + c, t, k))
        return None

    def commit(self, net, width, path):
        """Turn a path into (segments, vias) in mm and add them as obstacles for other nets."""
        segs, vias, k = [], [], 0
        while k < len(path) - 1:
            if path[k][0] != path[k + 1][0]:
                vias.append((path[k][1] * G, path[k][2] * G))
                k += 1
                continue
            step, m = tuple(b - a for a, b in zip(path[k], path[k + 1])), k + 1
            while m + 1 < len(path) and tuple(b - a for a, b in zip(path[m], path[m + 1])) == step:
                m += 1
            segs.append((path[k][0], path[k][1] * G, path[k][2] * G, path[m][1] * G, path[m][2] * G))
            k = m
        h = width / 2 - 0.06                # a square slightly inside the round track end
        for la, i, j in path:
            x, y = i * G, j * G
            self.obst.append((net, x - h, y - h, x + h, y + h, (la,)))
        for v in vias:
            self.add_via(net, *v)
        return segs, vias

    def add_via(self, net, x, y):
        r = self.via / 2
        self.obst.append((net, x - r, y - r, x + r, y + r, (0, 1)))
        self.holes.append((x, y))
