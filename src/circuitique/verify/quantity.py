"""Numbers with SI prefixes and units, as written in requirement files (``10k``, ``2.5 V``, ``1ms``, ``-3 dB``)."""
from __future__ import annotations

import math
import re

from ..model import LoadError, short_repr

_PREFIX = {"": 1.0, "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3,
           "M": 1e6, "G": 1e9}
_UNITS = ("ohm", "Ohm", "Ω", "Hz", "dB", "deg", "degC", "mm", "V", "A", "W", "s", "F", "H", "C", "%")
_RX = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?) ?(mm|deg|degC|dB|%|"
                 r"([fpnuµμmkKMG]?)(ohm|Ohm|Ω|Hz|V|A|W|s|F|H|C)?)\Z")
_DIM = {"ohm": "ohm", "Ohm": "ohm", "Ω": "ohm"}


class QuantityError(LoadError):
    pass


def parse(v, where: str, unit: str | None = None) -> float:
    """The value of ``v`` as a float in base units. ``unit`` is the expected unit: text carrying a different unit is an
    error, so ``max: 5 mA`` on a voltage requirement cannot be read as 5e-3 V."""
    if isinstance(v, bool) or v is None:
        raise QuantityError(f"{where}: expected a number, found {short_repr(v)}")
    if isinstance(v, (int, float)):
        out, found = float(v), None
    else:
        m = _RX.match(v) if isinstance(v, str) else None
        if not m:
            raise QuantityError(f"{where}: {short_repr(v)} is not a number with an optional SI prefix and unit")
        out = float(m.group(1))
        tail = m.group(2)
        if tail in ("mm", "deg", "degC", "dB", "%"):
            found = tail
        else:
            out *= _PREFIX[m.group(3) or ""]
            found = _DIM.get(m.group(4), m.group(4))
    if found is not None and unit is not None and found != unit:
        raise QuantityError(f"{where}: {short_repr(v)} is in {found}, expected {unit}")
    if not math.isfinite(out):
        raise QuantityError(f"{where}: {short_repr(v)} is not finite")
    return out


_SCALE = ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"))


def show(v: float | None, unit: str = "", digits: int = 5) -> str:
    """Compact engineering notation for reports."""
    if v is None:
        return "n/a"
    if not math.isfinite(v):
        return repr(v)
    if unit in ("%", "dB", "deg", "degC", "mm", "C", "V/V", ""):
        return f"{v:.{digits}g}" + (f" {unit}" if unit else "")
    if v == 0:
        return f"0 {unit}"
    for scale, prefix in _SCALE:
        if abs(v) >= scale * 0.9999999:
            return f"{v / scale:.{digits}g} {prefix}{unit}"
    return f"{v:.{digits}g} {unit}"
