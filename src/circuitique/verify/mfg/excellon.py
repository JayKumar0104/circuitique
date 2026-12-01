"""A strict reader for decimal Excellon drill files (holes, G85 slots and routed slots)."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .common import Incomplete, Unsupported
from .gerber import MAX_BYTES

_N = r"[-+]?[0-9]+\.[0-9]*|[-+]?\.[0-9]+"
_TOOL = re.compile(rf"T([0-9]{{1,4}})(?:F[0-9]+)?(?:S[0-9]+)?C({_N}|[0-9]+)(?:F[0-9]+)?(?:S[0-9]+)?\Z")
_HIT = re.compile(rf"X({_N})Y({_N})\Z")
_SLOT = re.compile(rf"X({_N})Y({_N})G85X({_N})Y({_N})\Z")
_MOVE = re.compile(rf"G(00|01)X({_N})Y({_N})\Z")
_ATTR = re.compile(r"; #@! T([FAD])\.?([A-Za-z]*)(?:,(.*))?\Z")
_ANY = re.compile(r"(?:X[-+0-9.]*)?(?:Y[-+0-9.]*)?(?:G85.*)?\Z")


@dataclass
class Hole:
    points: list              # one point, or the two ends of a slot
    d: float
    tool: int
    function: str             # X2 aperture function of the tool ("" if absent)


@dataclass
class Drill:
    attrs: dict = field(default_factory=dict)
    tools: dict = field(default_factory=dict)         # number -> (diameter mm, function)
    holes: list = field(default_factory=list)
    unit: str = ""

    @property
    def plated(self) -> bool | None:
        """Whole-file plating from the X2 file function: True, False, or None (mixed or not stated)."""
        f = self.attrs.get("FileFunction", "").split(",")[0]
        return {"Plated": True, "NonPlated": False}.get(f)


def read_excellon(data: bytes, name: str) -> Drill:
    if len(data) > MAX_BYTES:
        raise Unsupported(f"{name}: larger than {MAX_BYTES} bytes")
    if not data.strip():
        raise Incomplete(f"{name}: the file is empty")
    try:
        lines = [x.strip() for x in data.decode("utf-8").splitlines()]
    except UnicodeDecodeError as e:
        raise Incomplete(f"{name}: not text ({e})") from e
    while lines and not lines[-1]:
        lines.pop()
    if lines[0] != "M48":
        raise Incomplete(f"{name}: does not begin with M48")
    if lines[-1] != "M30":
        raise Incomplete(f"{name}: does not end with M30, so it is cut off")
    d, scale, header, tool, function, rout, down = Drill(), None, True, None, "", None, False
    for i, ln in enumerate(lines[1:-1], 2):
        at = f"{name}: line {i}"
        if ln.startswith(";"):
            m = _ATTR.match(ln)
            if m and m.group(1) == "F":
                d.attrs[m.group(2)] = m.group(3) or ""
            elif m and m.group(1) == "A":
                function = m.group(3) or ""
            elif m:
                function = ""
            continue
        if not ln:
            continue
        if header:
            if ln in ("%", "M95"):
                header = False
                if scale is None:
                    raise Incomplete(f"{name}: the header states no unit")
            elif re.match(r"(METRIC|INCH)(,[LT]Z)?(,0+\.0+)?\Z", ln):
                if scale is not None:
                    raise Incomplete(f"{at}: the unit is given twice")
                d.unit = "mm" if ln.startswith("METRIC") else "inch"
                scale = 1.0 if d.unit == "mm" else 25.4
            elif ln.startswith("T"):
                m = _TOOL.match(ln)
                if m is None:
                    raise Incomplete(f"{at}: a tool definition is damaged: {ln[:40]!r}")
                if scale is None:
                    raise Incomplete(f"{at}: a tool is defined before the unit")
                n = int(m.group(1))
                if n in d.tools or n == 0:
                    raise Incomplete(f"{at}: tool T{n} is defined twice or is T0")
                if not 0 < float(m.group(2)) * scale < 100:
                    raise Incomplete(f"{at}: tool diameter {m.group(2)} {d.unit} is not plausible")
                d.tools[n] = (float(m.group(2)) * scale, function)
            elif ln not in ("FMAT,2", "ICI,OFF", "VER,1"):
                raise Unsupported(f"{at}: the header command {ln[:20]!r} is not interpreted")
            continue
        if ln in ("G90", "G05", "G5"):
            if rout is not None and ln != "G90":
                if down:
                    raise Incomplete(f"{at}: the routing tool is still down")
                rout = None
        elif re.match(r"T[0-9]{1,4}\Z", ln):
            tool = int(ln[1:]) or None
            if tool is not None and tool not in d.tools:
                raise Incomplete(f"{at}: tool T{tool} is not defined")
        elif _MOVE.match(ln):
            m = _MOVE.match(ln)
            p = (float(m.group(2)) * scale, float(m.group(3)) * scale)
            if m.group(1) == "01":
                if not down or rout is None or tool is None:
                    raise Incomplete(f"{at}: a routed cut without a tool or a start")
                d.holes.append(Hole([rout, p], d.tools[tool][0], tool, d.tools[tool][1]))
            elif down:
                raise Incomplete(f"{at}: a rapid move with the tool down")
            rout = p
        elif ln == "M15" and rout is not None and not down:
            down = True
        elif ln in ("M16", "M17") and down:
            down = False
        elif _HIT.match(ln) or _SLOT.match(ln):
            if tool is None:
                raise Incomplete(f"{at}: a hole before a tool is selected")
            if rout is not None:
                raise Unsupported(f"{at}: a hole in routing mode is not interpreted")
            v = [float(t) * scale for t in (_SLOT.match(ln) or _HIT.match(ln)).groups()]
            d.holes.append(Hole([(v[k], v[k + 1]) for k in range(0, len(v), 2)], d.tools[tool][0], tool, d.tools[tool][1]))
        elif _ANY.match(ln):
            if re.match(r"X[-+]?[0-9]+Y[-+]?[0-9]+\Z", ln):
                raise Unsupported(f"{at}: coordinates without a decimal point (zero suppression) are not interpreted")
            raise Incomplete(f"{at}: a coordinate is damaged: {ln[:40]!r}")
        else:
            raise Unsupported(f"{at}: the command {ln[:20]!r} is not interpreted")
    if header:
        raise Incomplete(f"{name}: the header does not end")
    if scale is None:
        raise Incomplete(f"{name}: no unit")
    if down:
        raise Incomplete(f"{name}: the routing tool is still down at the end")
    return d
