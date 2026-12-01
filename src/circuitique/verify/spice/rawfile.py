"""Reader for ngspice raw files. It trusts nothing: every count is checked, and only one complete plot is accepted."""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
import re
import sys

from ...model import LoadError

LIMIT = 1e30          # ngspice clamps overflow to 1e99 instead of reporting it
MAX_VARS = 5000


class RawError(LoadError):
    """The raw file is truncated, malformed or contains values that are not finite numbers."""


@dataclass
class Plot:
    name: str
    complex: bool
    scale: list            # time, frequency or swept value; empty for an operating point
    data: dict             # vector name (lower case, 'v(...)' / 'i(...)' removed from device values) -> list


def _key(name: str) -> str:
    n = name.lower()
    m = re.match(r"[vi]\((@.+\])\)\Z", n)
    return m.group(1) if m else n


def _int(v: str, what: str) -> int:
    if not re.match(r"[0-9]{1,9}\Z", v):
        raise RawError(f"{what} is {v!r}, not a count")
    return int(v)


def _bad(col: list, cplx: bool) -> bool:
    if cplx:
        return any(not math.isfinite(abs(x)) or abs(x) > LIMIT for x in col)
    # a NaN or an infinity (or values so large that they overflow) make the sum not finite; only then min and max mean something
    return not math.isfinite(sum(col)) or max(col) > LIMIT or min(col) < -LIMIT


def read_raw(data: bytes) -> Plot:
    mark = data.find(b"\nBinary:\n")
    if mark < 0:
        raise RawError("no 'Binary:' section (empty, truncated or not a raw file)")
    if mark > 1_000_000:
        raise RawError("header too large")
    lines = data[:mark].decode("latin-1").split("\n")
    head: dict = {}
    i = 0
    while i < len(lines) and lines[i].strip() != "Variables:":
        key, sep, v = lines[i].partition(":")
        if not sep or key in head:
            raise RawError(f"malformed header line {lines[i][:60]!r}")
        head[key] = v.strip()
        i += 1
    for k in ("Plotname", "Flags", "No. Variables", "No. Points"):
        if k not in head:
            raise RawError(f"header without {k!r}")
    nv, np = _int(head["No. Variables"], "No. Variables"), _int(head["No. Points"], "No. Points")
    if not 1 <= nv <= MAX_VARS or np < 1:
        raise RawError(f"{nv} variables and {np} points declared")
    if head["Flags"] not in ("real", "complex"):
        raise RawError(f"flags {head['Flags']!r}")
    rows = [ln.split() for ln in lines[i + 1:] if ln.strip()]
    if len(rows) != nv or any(len(r) < 3 or r[0] != str(k) for k, r in enumerate(rows)):
        raise RawError("the variable list does not match the declared number of variables")
    names = [_key(r[1]) for r in rows]
    if len(set(names)) != nv:
        raise RawError("a vector occurs twice")
    cplx = head["Flags"] == "complex"
    width = nv * (2 if cplx else 1)
    body = data[mark + len(b"\nBinary:\n"):]
    if len(body) != width * np * 8:
        raise RawError(f"{len(body)} data bytes, {width * np * 8} expected for {np} points of {nv} variables (truncated, or more than one plot)")
    values = array("d")
    values.frombytes(body)
    if sys.byteorder == "big":
        values.byteswap()
    op = head["Plotname"] == "Operating Point"
    out: dict = {}
    scale: list = []
    for k, n in enumerate(names):
        if cplx:
            re_, im = values[2 * k::width], values[2 * k + 1::width]
            # the imaginary part of the frequency column is uninitialised memory
            col = list(re_) if k == 0 and n == "frequency" else [complex(a, b) for a, b in zip(re_, im)]
        else:
            col = list(values[k::width])
        if _bad(col, cplx and not (k == 0 and n == "frequency")):
            raise RawError(f"vector {n} contains a value that is not finite or is out of range")
        if k == 0 and not op:
            scale = col
        else:
            out[n] = col
    return Plot(head["Plotname"], cplx, scale, out)
