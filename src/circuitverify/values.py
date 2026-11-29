"""Tolerant comparison of component value strings (e.g. 4k7 == 4.7k, 100nF == 0.1uF).

Deliberately small: exact text (after trimming) always matches; otherwise both sides must
parse as a number with an optional SI prefix and optional unit and be equal to 9 significant digits.
Anything that does not parse is compared as text. No unit conversion beyond the SI prefix. Units stated on both
sides (ohm, F, H) must agree; a unit stated on one side only is accepted. Non-finite or absurd magnitudes are text.
"""
from __future__ import annotations

import math
import re

_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0,
           "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "R": 1.0}
# 4.7k, 100nF, 10 k, 0.1uF, 10kΩ
_PLAIN = re.compile(r"^([0-9]*\.?[0-9]+)\s*([pnuµμmkKMG]?)\s*(ohm|Ohm|OHM|Ω|F|f|H|h|R)?$")
# RKM code: 4k7, 2R2, 1u5
_RKM = re.compile(r"^([0-9]+)([pnuµμmkKMGR])([0-9]+)$")


_UNIT = {"ohm": "ohm", "Ohm": "ohm", "OHM": "ohm", "Ω": "ohm", "R": "ohm", "F": "F", "f": "F", "H": "H", "h": "H"}
_LIMITS = (1e-15, 1e15)   # magnitudes outside this range are not component values; such strings are compared as text


def parse_quantity(s: str):
    """Return (number, unit) for values that look like numbers with an SI prefix and an optional unit, else None.

    ``unit`` is "ohm", "F" or "H" when the text states one, else None (``4.7k`` states none; ``4k7`` and ``2R2`` state ohms).
    Non-finite or absurdly large / small numbers are not quantities (they compare as text).
    """
    s = s.strip()
    m = _RKM.match(s)
    if m:
        # an R / k / K / M / G code (2R2, 4k7, 1M5) is a resistance code and states ohms; n / p / u / m codes state no unit
        v = float(f"{m.group(1)}.{m.group(3)}") * _PREFIX[m.group(2)]
        unit = "ohm" if m.group(2) in "RkKMG" else None
    else:
        m = _PLAIN.match(s)
        if not m:
            return None
        v, unit = float(m.group(1)) * _PREFIX[m.group(2)], _UNIT.get(m.group(3))
    if not math.isfinite(v) or (v != 0 and not _LIMITS[0] <= abs(v) <= _LIMITS[1]):
        return None
    return v, unit


def parse_value(s: str):
    """The numeric part of ``parse_quantity``, or None."""
    q = parse_quantity(s)
    return None if q is None else q[0]


def values_equal(a: str, b: str) -> bool:
    """Equal text, or equal numbers whose explicitly stated units agree (a unit stated on only one side is allowed)."""
    if a.strip() == b.strip():
        return True
    qa, qb = parse_quantity(a), parse_quantity(b)
    if qa is None or qb is None:
        return False
    if qa[1] is not None and qb[1] is not None and qa[1] != qb[1]:
        return False
    return abs(qa[0] - qb[0]) <= 1e-9 * max(abs(qa[0]), abs(qb[0]))
