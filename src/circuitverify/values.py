"""Tolerant comparison of component value strings (e.g. 4k7 == 4.7k, 100nF == 0.1uF).

Deliberately small: exact text (after trimming) always matches; otherwise both sides must
parse as a number with an optional SI prefix and optional unit and be equal to 9 significant digits.
Anything that does not parse is compared as text. No unit conversion beyond the SI prefix.
"""
from __future__ import annotations

import re

_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0,
           "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "R": 1.0}
# 4.7k, 100nF, 10 k, 0.1uF, 10kΩ
_PLAIN = re.compile(r"^([0-9]*\.?[0-9]+)\s*([pnuµμmkKMG]?)\s*(ohm|Ohm|OHM|Ω|F|f|H|h|R)?$")
# RKM code: 4k7, 2R2, 1u5
_RKM = re.compile(r"^([0-9]+)([pnuµμmkKMGR])([0-9]+)$")


def parse_value(s: str):
    """Return a float for values that look like numbers with an SI prefix, else None."""
    s = s.strip()
    m = _RKM.match(s)
    if m:
        return float(f"{m.group(1)}.{m.group(3)}") * _PREFIX[m.group(2)]
    m = _PLAIN.match(s)
    if m:
        pre = m.group(2)
        # "10R" parses as unit R with no prefix; "m" alone with unit F/H is milli, with ohm too
        return float(m.group(1)) * _PREFIX[pre]
    return None


def values_equal(a: str, b: str) -> bool:
    if a.strip() == b.strip():
        return True
    fa, fb = parse_value(a), parse_value(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= 1e-9 * max(abs(fa), abs(fb))
