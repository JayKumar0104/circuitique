"""A strict reader for the Gerber X2 subset that PCB tools plot, and for IPC-D-356 records.

It reads what the checks need (attributes, flashes, draws, regions and the shapes of apertures) and refuses what it does not interpret, instead of
skipping it. A file without a format, without units or without its end is incomplete, never "empty"."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re

from .common import Incomplete, Unreadable, Unsupported
from .geometry import arc_points
from .shapes import Piece, box, macro, standard, stroke

_EXT = re.compile(r"%([^%]*)%", re.S)
_FS = re.compile(r"FSLAX([1-6])([1-6])Y([1-6])([1-6])\Z")
_AD = re.compile(r"ADD([1-9][0-9]{1,8})([A-Za-z_.$][A-Za-z0-9_.$]*)(?:,(.*))?\Z")
_WORD = re.compile(r"(?:X([-+]?[0-9]{1,12}))?(?:Y([-+]?[0-9]{1,12}))?(?:I([-+]?[0-9]{1,12}))?(?:J([-+]?[0-9]{1,12}))?D0?([123])\Z")
_ATTR = re.compile(r"T([FAOD])([.A-Za-z_$][.A-Za-z0-9_$]*)?(?:,(.*))?\Z", re.S)
_UNI = re.compile(r"\\u([0-9A-Fa-f]{4})")
_NEUTRAL = ("LMN", "LR0", "LR0.0", "LS1", "LS1.0", "IPPOS", "OFA0B0", "SFA1.0B1.0", "ASAXBY", "MIA0B0", "IR0", "SFA1B1")
MAX_BYTES = 64 * 1024 * 1024


@dataclass
class Flash:
    x: float
    y: float
    ap: int
    p: tuple | None           # (reference, pad) from TO.P
    net: str | None           # TO.N
    comp: str | None          # TO.C
    dark: bool
    function: str             # aperture function
    seq: int = 0              # place in the order of drawing


@dataclass
class Draw:
    points: list              # two ends, or the points of an arc
    ap: int
    net: str | None
    dark: bool
    seq: int
    arc: bool = False


@dataclass
class Region:
    contours: list
    p: tuple | None
    net: str | None
    dark: bool
    seq: int


@dataclass
class Gerber:
    attrs: dict = field(default_factory=dict)         # file attributes, name -> text
    apertures: dict = field(default_factory=dict)     # code -> (template, [numbers], function)
    flashes: list = field(default_factory=list)
    lines: list = field(default_factory=list)         # draws
    areas: list = field(default_factory=list)         # regions
    shapes: dict = field(default_factory=dict)        # code -> shape, or None if the aperture is not interpreted
    clear: int = 0                                    # objects drawn in clear polarity: they erase what is below

    @property
    def function(self) -> str:
        return self.attrs.get("FileFunction", "")

    @property
    def objects(self) -> int:
        return len(self.flashes) + len(self.lines) + len(self.areas)

    @property
    def draws(self) -> int:
        return len(self.lines)

    @property
    def regions(self) -> int:
        return len(self.areas)

    @property
    def segments(self) -> list:
        return [d.points for d in self.lines]

    def drawn(self, o) -> list | None:
        """Absolute shape of a flash, draw or region; None if its aperture is not interpreted. A draw with another aperture than
        a circle is given the larger round stroke that encloses it."""
        if isinstance(o, Flash):
            s = self.shapes[o.ap]
            return None if s is None else [Piece(tuple((x + o.x, y + o.y) for x, y in p.points), p.radius, p.dark) for p in s]
        if isinstance(o, Draw):
            s = self.shapes[o.ap]
            r = None if s is None or not any(p.dark for p in s) else max(math.hypot(x, y) + p.radius for p in s for x, y in p.points)
            return None if r is None else stroke(o.points, r)
        return [Piece(tuple(c)) for c in o.contours]

    def width(self, d: Draw) -> float | None:
        """Width of a draw made with a round aperture."""
        kind, v, _ = self.apertures[d.ap]
        return v[0] if kind == "C" and len(v) == 1 else None

    def size(self, code: int) -> tuple | None:
        """Extent (w, h) of a flash, or None if the aperture is not interpreted or has a hole."""
        s = self.shapes.get(code)
        if not s or not all(p.dark for p in s):
            return None
        x1, y1, x2, y2 = box(s)
        return x2 - x1, y2 - y1


def unescape(s: str) -> str:
    return _UNI.sub(lambda m: chr(int(m.group(1), 16)), s)


def read_gerber(data: bytes, name: str) -> Gerber:
    if len(data) > MAX_BYTES:
        raise Unsupported(f"{name}: larger than {MAX_BYTES} bytes")
    if not data.strip():
        raise Incomplete(f"{name}: the file is empty")
    try:
        body = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Incomplete(f"{name}: not text ({e})") from e
    if not body.rstrip().endswith("M02*"):
        raise Incomplete(f"{name}: does not end with M02*, so it is cut off or damaged")
    return _Reader(name).read(body)


class _Reader:
    def __init__(self, name: str):
        self.name = name
        self.g = Gerber()
        self.scale = None         # (x, y) units per count
        self.mm = None
        self.x = self.y = 0.0
        self.ap = None
        self.mode = 1
        self.quadrant = None
        self.dark = True
        self.region = False
        self.ta: dict = {}
        self.to: dict = {}
        self.macros: dict = {}
        self.contours: list = []
        self.seq = 0
        self.ended = False

    def bad(self, what: str):
        return Incomplete(f"{self.name}: {what}")

    def no(self, what: str):
        return Unsupported(f"{self.name}: {what} is not interpreted")

    def read(self, body: str) -> Gerber:
        pos, n = 0, len(body)
        while pos < n:
            ch = body[pos]
            if ch in " \t\r\n":
                pos += 1
            elif ch == "%":
                m = _EXT.match(body, pos)
                if m is None:
                    raise self.bad("an extended command has no end")
                pos = m.end()
                self.extended(m.group(1))
            else:
                end = body.find("*", pos)
                if end < 0:
                    raise self.bad("the last command has no '*'")
                word = body[pos:end]
                pos = end + 1
                if "%" in word:
                    raise self.bad(f"a command is damaged: {word[:40]!r}")
                self.word(word.replace("\n", "").replace("\r", "").strip())
        if not self.ended:
            raise self.bad("no M02*")
        if self.region:
            raise self.bad("a region is not closed")
        if self.scale is None or self.mm is None:
            raise self.bad("no coordinate format or no unit")
        return self.g

    def extended(self, block: str) -> None:
        if self.ended:
            raise self.bad("content after M02*")
        block = block.strip()
        if not block.endswith("*"):
            raise self.bad(f"an extended command has no '*': {block[:40]!r}")
        if block.startswith("AM"):
            name, *body = (x.strip() for x in block[2:-1].split("*"))
            if name in self.macros or not re.match(r"[A-Za-z_.$][A-Za-z0-9_.$]*\Z", name):
                raise self.bad(f"the aperture macro {name[:40]!r} is defined twice or has no proper name")
            self.macros[name] = [" ".join(x.split()) for x in body if x]
            return
        for cmd in block[:-1].split("*"):
            self.command(cmd.strip())

    def command(self, cmd: str) -> None:
        if cmd.startswith("FS"):
            m = _FS.match(cmd)
            if m is None:
                raise self.no(f"the coordinate format {cmd!r}")
            if self.scale is not None:
                raise self.bad("the coordinate format is given twice")
            self.scale = (10.0 ** -int(m.group(2)), 10.0 ** -int(m.group(4)))
        elif cmd in ("MOMM", "MOIN"):
            if self.mm is not None:
                raise self.bad("the unit is given twice")
            self.mm = 1.0 if cmd == "MOMM" else 25.4
        elif cmd in ("LPD", "LPC"):
            self.dark = cmd == "LPD"
        elif cmd in _NEUTRAL or cmd.startswith("LN"):
            pass                                 # no effect on the image
        elif cmd.startswith("AD"):
            m = _AD.match(cmd)
            if m is None:
                raise self.bad(f"an aperture definition is damaged: {cmd[:40]!r}")
            if self.mm is None:
                raise self.bad("an aperture is defined before the unit")
            code = int(m.group(1))
            if code in self.g.apertures:
                raise self.bad(f"aperture D{code} is defined twice")
            try:
                v = [float(t) for t in m.group(3).split("X")] if m.group(3) else []
            except ValueError as e:
                raise self.bad(f"an aperture parameter is not a number: {cmd[:40]!r}") from e
            kind = m.group(2)
            if not all(math.isfinite(t) for t in v):
                raise self.bad(f"an aperture parameter is not a number: {cmd[:40]!r}")
            if kind not in self.macros and kind not in ("C", "R", "O", "P"):
                raise self.bad(f"aperture D{code} uses the macro {kind!r}, which is not defined before it")
            try:
                if kind in self.macros:
                    self.g.shapes[code] = macro(self.macros[kind], v, self.mm)
                else:
                    v = v[:1] + v[1:3] + [t * self.mm for t in v[3:]] if kind == "P" else [t * self.mm for t in v]
                    if kind == "P" and v:
                        v[0] *= self.mm
                    self.g.shapes[code] = standard(kind, v)
            except (ValueError, IndexError) as e:
                raise self.bad(f"aperture D{code}: the macro {kind!r} is malformed") from e
            self.g.apertures[code] = (kind, v, self.ta.get("AperFunction", ""))
        elif cmd[:1] == "T":
            self.attribute(cmd)
        else:
            raise self.no(f"the command {cmd[:20]!r}")

    def attribute(self, cmd: str) -> None:
        m = _ATTR.match(cmd)
        if m is None or (m.group(2) is None and m.group(1) != "D"):
            raise self.bad(f"an attribute is damaged: {cmd[:40]!r}")
        kind, name, val = m.group(1), (m.group(2) or "").lstrip("."), m.group(3) or ""
        if kind == "F":
            if name in self.g.attrs:
                raise self.bad(f"the file attribute {name} is given twice")
            self.g.attrs[name] = val
        elif kind == "A":
            self.ta[name] = val
        elif kind == "O":
            self.to[name] = val
        elif name:
            self.ta.pop(name, None)
            self.to.pop(name, None)
        else:
            self.ta.clear()
            self.to.clear()

    def word(self, w: str) -> None:
        if self.ended:
            raise self.bad("content after M02*")
        if w.startswith("G04"):
            m = re.match(r"G04 ?#@! (T[FAOD].*)\Z", w)
            if m:
                self.attribute(m.group(1).strip())
            return
        m = re.match(r"G0?([123])(?=[XYIJD])", w)
        if m:
            self.mode, w = int(m.group(1)), w[m.end():]
        if w in ("G01", "G1", "G02", "G2", "G03", "G3"):
            self.mode = int(w[1:])
        elif w == "G75":
            self.quadrant = "multi"
        elif w == "G36":
            if self.region:
                raise self.bad("a region inside a region")
            self.region, self.contours = True, []
        elif w == "G37":
            if not self.region:
                raise self.bad("G37 without G36")
            self.region = False
            self.contours = [c for c in self.contours if len(c) > 1]
            if any(math.dist(c[0], c[-1]) > 1e-6 for c in self.contours):
                raise self.no("a region contour that is not closed")
            if self.contours:
                self.seq += 1
                self.g.clear += not self.dark
                self.g.areas.append(Region([c[:-1] for c in self.contours], self.pad() if "P" in self.to else None, self.net(), self.dark, self.seq))
        elif w == "M02":
            self.ended = True
        elif w in ("G90", "") or (w == "G71" and self.mm == 1.0) or (w == "G70" and self.mm == 25.4):
            pass
        elif re.match(r"(?:G54)?D[1-9][0-9]+\Z", w):
            self.ap = int(w[w.index("D") + 1:])
            if self.ap not in self.g.apertures:
                raise self.bad(f"aperture D{self.ap} is not defined")
        else:
            self.operation(w)

    def pad(self) -> tuple:
        ref, _, rest = self.to["P"].partition(",")
        return unescape(ref), unescape(rest.split(",")[0])

    def net(self) -> str | None:
        return unescape(self.to["N"]) if "N" in self.to else None

    def operation(self, w: str) -> None:
        m = _WORD.match(w)
        if m is None:
            if re.match(r"[XYIJD0-9.+-]*\Z", w):
                raise self.bad(f"a coordinate is damaged: {w[:40]!r}")
            raise self.no(f"the command {w[:20]!r}")
        if self.scale is None or self.mm is None:
            raise self.bad("a coordinate comes before the format or the unit")
        x = self.x if m.group(1) is None else int(m.group(1)) * self.scale[0] * self.mm
        y = self.y if m.group(2) is None else int(m.group(2)) * self.scale[1] * self.mm
        op = int(m.group(5))
        if op != 2 and not self.region and self.ap is None:
            raise self.bad("a draw or flash without an aperture")
        if op == 3:
            if self.region:
                raise self.bad("a flash inside a region")
            self.seq += 1
            self.g.flashes.append(Flash(x, y, self.ap, self.pad() if "P" in self.to else None, self.net(),
                                        unescape(self.to["C"]) if "C" in self.to else None, self.dark, self.g.apertures[self.ap][2], self.seq))
        elif op == 2 and self.region:
            self.contours.append([(x, y)])
        elif op == 1:
            pts = self.segment(x, y, m)
            if self.region:
                if not self.contours:
                    self.contours.append([(self.x, self.y)])
                self.contours[-1] += pts[1:]
            else:
                self.seq += 1
                self.g.lines.append(Draw(pts, self.ap, self.net(), self.dark, self.seq, self.mode != 1))
        if op != 2 and not self.dark and not self.region:
            self.g.clear += 1
        self.x, self.y = x, y

    def segment(self, x, y, m) -> list:
        if self.mode == 1:
            return [(self.x, self.y), (x, y)]
        if self.quadrant != "multi":
            raise self.no("an arc without G75")
        cx = self.x + int(m.group(3) or 0) * self.scale[0] * self.mm
        cy = self.y + int(m.group(4) or 0) * self.scale[1] * self.mm
        t0, t1 = math.atan2(self.y - cy, self.x - cx), math.atan2(y - cy, x - cx)
        if math.hypot(x - self.x, y - self.y) < 1e-9:
            sweep = 2 * math.pi
        else:
            sweep = (t1 - t0) % (2 * math.pi) if self.mode == 3 else (t0 - t1) % (2 * math.pi)
        return arc_points((self.x, self.y), (x, y), (cx, cy), sweep if self.mode == 3 else -sweep)


# ---- IPC-D-356

@dataclass
class Record:
    net: str
    ref: str
    pin: str
    x: float = 0.0             # mm, in the file's own frame
    y: float = 0.0
    hole: float | None = None  # mm
    side: str = ""             # 00 both, 01 top, 02 bottom
    plated: bool | None = None
    line: int = 0


class Records(list):
    """Pad records; the via records, the resolution of positions in mm and names that were too long are beside them."""

    def __init__(self, items, vias, step, upper):
        super().__init__(items)
        self.vias, self.step, self.upper = vias, step, upper


_POS = re.compile(r"X([-+][0-9]{6})Y([-+][0-9]{6})")
_UNITS = {"CUST 0": 0.00254, "CUST": 0.00254, "CUST 1": 0.001, "SI": 0.001}


def read_ipc356(data: bytes, name: str) -> Records:
    """Pad records (317, 327, 367) of an IPC-D-356(A) file, with the names behind its NNAME aliases. Vias are kept apart."""
    if not data.strip():
        raise Incomplete(f"{name}: the file is empty")
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError as e:
        raise Incomplete(f"{name}: not text ({e})") from e
    while lines and not lines[-1].strip():
        lines.pop()
    if lines[-1].strip() != "999":
        raise Incomplete(f"{name}: does not end with 999, so it is cut off")
    alias: dict = {}
    step = None
    for i, ln in enumerate(lines, 1):
        m = re.match(r"P  NNAME(\S+)\s+(\S.*?)\s*\Z", ln)
        if m:
            for key in (m.group(1), "NNAME" + m.group(1)):      # the records give the alias with or without its prefix
                if alias.setdefault(key, m.group(2)) != m.group(2):
                    raise Unreadable(f"{name}: line {i}: the alias {key} stands for two net names")
        elif ln.startswith("P  UNITS"):
            unit = " ".join(ln[8:].split())
            if unit not in _UNITS:
                raise Unsupported(f"{name}: line {i}: the unit {unit!r} is not interpreted")
            if step not in (None, _UNITS[unit]):
                raise Unreadable(f"{name}: the unit is given twice")
            step = _UNITS[unit]
    out, vias = [], []
    for i, ln in enumerate(lines[:-1], 1):
        code = ln[:3]
        if code[:1] in ("P", "C") or not ln.strip():
            continue
        elif code in ("317", "327", "367"):
            if len(ln) < 42 or ln[26] not in " -" or not re.match(r"[ 0-9A-Za-z]", ln[31]):
                raise Incomplete(f"{name}: line {i} is damaged")
            net, ref, pin = ln[3:17].strip(), ln[20:26].strip(), ln[27:31].strip()
            at = _POS.search(ln)
            if not at:
                raise Incomplete(f"{name}: line {i} has no position")
            k = step or _UNITS["CUST 0"]
            h = re.match(r"D([0-9]{4})([PU ])", ln[32:38])
            side = re.match(r"A([0-9]{2})", ln[38:41])
            r = Record(alias.get(net, net), ref, pin, int(at.group(1)) * k, int(at.group(2)) * k, int(h.group(1)) * k if h else None,
                       side.group(1) if side else "", {"P": True, "U": False}.get(h.group(2)) if h else None, i)
            if ref == "VIA":
                vias.append(r)
            elif pin:
                out.append(r)
        elif code in ("017", "027", "067", "378", "379", "078", "079", "389", "390", "099"):
            continue
        else:
            raise Unsupported(f"{name}: line {i}: record {code!r} is not interpreted")
    return Records(out, vias, step, set(alias))
