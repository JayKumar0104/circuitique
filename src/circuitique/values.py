"""Unified component-value parser, unit normaliser and tolerant comparator.

Explicit unit semantics:
- Infix RKM codes: R / k / K / M / G infix (e.g. ``2R2``, ``4k7``, ``1M5``, ``2G2``) imply ``ohm``;
  p / n / u / µ / μ infix (e.g. ``2p2``, ``4n7``, ``1u5``) imply ``F`` (capacitors);
  ``m`` infix (e.g. ``4m7``) has no implied unit unless an explicit unit suffix is given.
- Plain numbers with optional SI prefix and explicit unit suffix (``ohm``, ``Ω``, ``Ω``, ``R``, ``F``, ``H``)
  carry that explicit unit; bare numbers or bare SI prefixes (``10``, ``10k``, ``100n``) carry ``unit=None``.
- Whitespace rule (deliberate): a quantity is written with no surrounding whitespace, and at most ONE ASCII space
  (U+0020) may separate the number from the SI prefix and the prefix (or number) from the unit (``10 k``, ``100 nF``,
  ``100n F``). Any other whitespace (leading / trailing, tabs, newlines, non-breaking or other Unicode spaces, runs of
  spaces) makes the string a non-quantity, which is then compared as exact text.
- Text rule: a value that does not parse as a quantity is compared byte-for-byte (after the documented input decoding:
  UTF-8, KiCad string escapes, YAML scalar rules) with no stripping, case-folding or Unicode normalisation.
- Non-finite, oversized (>64 chars) or absurdly large / small magnitudes (outside ``1e-15 .. 1e15``,
  except exact zero) are rejected as non-quantities and compared only as exact text.
- Equality never equates different explicit units. One-sided units (one side explicit, the other None) match
  when their normalised Decimal magnitudes are equal.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, InvalidOperation, localcontext
import re

# Explicit Decimal context wide enough that any input up to _MAX_TEXT_LEN (64 chars)
# can be scaled, normalised and mutated without rounding, regardless of caller context.
DEC_CTX = Context(prec=100)

_PREFIX_DEC: dict[str, Decimal] = {
    "p": Decimal("1e-12"),
    "n": Decimal("1e-9"),
    "u": Decimal("1e-6"),
    "µ": Decimal("1e-6"),
    "μ": Decimal("1e-6"),
    "m": Decimal("1e-3"),
    "": Decimal("1"),
    "k": Decimal("1e3"),
    "K": Decimal("1e3"),
    "M": Decimal("1e6"),
    "G": Decimal("1e9"),
    "R": Decimal("1"),
}

# Plain notation: 4.7k, 100nF, 10 k, 0.1uF, 10kΩ, 0R, 100mR (multi-digit leading zeros like 010 or 007 are text)
_PLAIN = re.compile(r"^(0(?:\.[0-9]+)?|[1-9][0-9]*(?:\.[0-9]+)?|\.[0-9]+)(?: ?([pnuµμmkKMG]))?(?: ?(ohm|Ohm|OHM|Ω|Ω|F|f|H|h|R))?\Z")
# Scientific notation (no SI prefix): 4.7e+3, 1.0e-6, 1e-9F
_SCI = re.compile(r"^(0(?:\.[0-9]+)?|[1-9][0-9]*(?:\.[0-9]+)?|\.[0-9]+)[eE]([+-]?[0-9]+)(?: ?(ohm|Ohm|OHM|Ω|Ω|F|f|H|h|R))?\Z")
# Infix RKM notation: 4k7, 2R2, 1u5, 4n7, 2p2, optionally with compatible trailing unit suffix
_RKM = re.compile(r"^(0|[1-9][0-9]*)([pnuµμmkKMGR])([0-9]+)(ohm|Ohm|OHM|Ω|Ω|F|f|H|h|R)?\Z")

_UNIT_MAP: dict[str, str] = {
    "ohm": "ohm",
    "Ohm": "ohm",
    "OHM": "ohm",
    "Ω": "ohm",
    "Ω": "ohm",
    "R": "ohm",
    "F": "F",
    "f": "F",
    "H": "H",
    "h": "H",
}

_DEFAULT_UNIT_SUFFIX: dict[str, str] = {
    "ohm": "Ω",
    "F": "F",
    "H": "H",
}

_MIN_VAL = Decimal("1e-15")
_MAX_VAL = Decimal("1e15")
_MAX_TEXT_LEN = 64


@dataclass(frozen=True)
class Quantity:
    """Normalised component quantity with exact Decimal magnitude in base units."""

    value: Decimal       # magnitude in base unit (ohm, F, H, or dimensionless)
    unit: str | None     # "ohm", "F", "H", or None
    prefix: str          # original SI prefix token ("" for R or bare)
    unit_text: str       # original explicit unit suffix (or "" if none/infix-implied)
    is_infix: bool       # True if parsed from infix RKM notation


def format_decimal(d: Decimal) -> str:
    """Plain fixed-point decimal string with no exponent and no unnecessary trailing zeros."""
    with localcontext(DEC_CTX):
        if d == 0:
            return "0"
        s = format(d.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def normalise_quantity(s: str) -> Quantity | None:
    """Parse ``s`` into a normalised ``Quantity``, or return ``None`` if it is text / non-finite / absurd."""
    if not isinstance(s, str):
        return None
    t = s   # no stripping: see the whitespace rule in the module docstring
    if not t or len(t) > _MAX_TEXT_LEN:
        return None

    m = _RKM.match(t)
    if m:
        whole, code, frac, trailing = m.groups()
        # Determine implied unit from infix letter
        if code in "RkKMG":
            implied = "ohm"
        elif code in "pnuµμ":
            implied = "F"
        else:
            implied = None   # 'm' infix is ambiguous across mΩ / mH / mF

        explicit = _UNIT_MAP.get(trailing) if trailing else None
        # Reject contradictory combinations (e.g. 2R2F, 4k7F, 4k7H, 4n7Ω)
        if explicit is not None:
            if code in "RkKMG" and explicit != "ohm":
                return None
            if code in "pnuµμ" and explicit not in ("F", "H"):
                return None
            unit = explicit
        else:
            unit = implied

        try:
            with localcontext(DEC_CTX):
                mantissa = Decimal(f"{whole}.{frac}")
                val = mantissa * _PREFIX_DEC[code]
        except InvalidOperation:
            return None
        prefix = "" if code == "R" else code
        unit_text = trailing or ("R" if code == "R" else "")
        is_infix = True
    else:
        m = _PLAIN.match(t)
        if m:
            digits, prefix, trailing = m.groups()
            prefix = prefix or ""
            try:
                with localcontext(DEC_CTX):
                    val = Decimal(digits) * _PREFIX_DEC[prefix]
            except InvalidOperation:
                return None
            unit = _UNIT_MAP.get(trailing) if trailing else None
            unit_text = trailing or ""
            is_infix = False
        else:
            m = _SCI.match(t)
            if not m:
                return None
            mant, exp_str, trailing = m.groups()
            if len(exp_str.lstrip("+-")) > 6 or abs(int(exp_str)) > 30:
                return None
            try:
                with localcontext(DEC_CTX):
                    val = Decimal(f"{mant}e{exp_str}")
            except InvalidOperation:
                return None
            prefix = ""
            unit = _UNIT_MAP.get(trailing) if trailing else None
            unit_text = trailing or ""
            is_infix = False

    if not val.is_finite():
        return None
    if val != 0 and not (_MIN_VAL <= abs(val) <= _MAX_VAL):
        return None
    return Quantity(value=val, unit=unit, prefix=prefix, unit_text=unit_text, is_infix=is_infix)


def format_quantity(value: Decimal, unit: str | None, *, prefix: str = "", unit_text: str = "") -> str:
    """Format a ``(value, unit)`` pair into plain decimal notation that re-parses to the exact same ``(value, unit)``."""
    with localcontext(DEC_CTX):
        scaled = value / _PREFIX_DEC[prefix]
    suffix = unit_text
    if unit is not None and not suffix:
        suffix = _DEFAULT_UNIT_SUFFIX[unit]
    return f"{format_decimal(scaled)}{prefix}{suffix}"


def _valid_quantity_mutation(cand: str, q_old: Quantity, orig: str) -> bool:
    if len(cand) > _MAX_TEXT_LEN:
        return False
    q_new = normalise_quantity(cand)
    return (
        q_new is not None
        and q_new.unit == q_old.unit
        and q_new.value != q_old.value
        and not values_equal(cand, orig)
    )


def _fit_formatted_quantity(value: Decimal, unit: str | None, *, prefix: str, unit_text: str) -> str | None:
    """Format ``(value, unit)`` within ``_MAX_TEXT_LEN`` characters, trimming excess fractional precision if needed."""
    cand = format_quantity(value, unit, prefix=prefix, unit_text=unit_text)
    if len(cand) <= _MAX_TEXT_LEN:
        return cand
    suffix = unit_text or (_DEFAULT_UNIT_SUFFIX[unit] if unit is not None else "")
    tail = f"{prefix}{suffix}"
    max_digits = _MAX_TEXT_LEN - len(tail)
    if max_digits < 1:
        return None
    with localcontext(DEC_CTX):
        scaled = value / _PREFIX_DEC[prefix]
    digits = format_decimal(scaled)
    if "." not in digits:
        return None
    head, _, frac = digits.partition(".")
    if len(head) > max_digits:
        return None
    if len(head) + 1 >= max_digits:
        trimmed = head
    else:
        trimmed = f"{head}.{frac[:max_digits - len(head) - 1]}".rstrip("0").rstrip(".")
    return f"{trimmed}{tail}" if trimmed else None


def mutate_quantity(s: str) -> str | None:
    """If ``s`` parses as a quantity, return a mutated string within normaliser length and magnitude limits
    that re-parses with the same explicit unit and a different magnitude (x10, /10 if x10 would exceed 1e15,
    or 10 in the original prefix when zero; trimming excess fractional digits or choosing another valid magnitude
    when the primary format would exceed ``_MAX_TEXT_LEN``). Returns ``None`` if ``s`` is not a numeric quantity
    or no valid mutation within limits exists."""
    q = normalise_quantity(s)
    if q is None:
        return None
    with localcontext(DEC_CTX):
        scale = _PREFIX_DEC[q.prefix]
        targets: list[Decimal] = []
        if q.value == 0:
            targets.append(Decimal("10") * scale)
        elif q.value * 10 <= _MAX_VAL:
            targets.append(q.value * 10)
            targets.append(q.value / 10)
        else:
            targets.append(q.value / 10)
        for mult in (Decimal("10"), Decimal("2"), Decimal("1"), Decimal("100"), Decimal("0.1")):
            targets.append(mult * scale)
        targets.extend((Decimal("10"), Decimal("1")))

    styles = [(q.prefix, q.unit_text)]
    if q.unit_text:
        styles.append((q.prefix, ""))
    if q.prefix:
        styles.append(("", ""))

    for tv in targets:
        if not tv.is_finite() or tv == 0 or not (_MIN_VAL <= abs(tv) <= _MAX_VAL):
            continue
        for pfx, ut in styles:
            cand = _fit_formatted_quantity(tv, q.unit, prefix=pfx, unit_text=ut)
            if cand is not None and _valid_quantity_mutation(cand, q, s):
                return cand
    return None


def parse_quantity(s: str) -> tuple[float, str | None] | None:
    """Return ``(float_value, unit)`` for values that parse as a valid quantity, else ``None``.

    ``unit`` is ``"ohm"``, ``"F"`` or ``"H"`` when stated or implied by infix notation, else ``None``.
    """
    q = normalise_quantity(s)
    return None if q is None else (float(q.value), q.unit)


def parse_value(s: str) -> float | None:
    """The numeric part of ``parse_quantity``, or ``None``."""
    q = normalise_quantity(s)
    return None if q is None else float(q.value)


def values_equal(a: str, b: str) -> bool:
    """Exactly equal text, or equal normalised quantities whose explicitly stated units agree.

    Text is compared exactly (no stripping, case-folding or Unicode normalisation). Two strings are compared as
    quantities only when BOTH parse as quantities under the whitespace rule above. A unit stated on only one side is
    accepted; differing explicit units are never equal.
    """
    if a == b:
        return True
    qa, qb = normalise_quantity(a), normalise_quantity(b)
    if qa is None or qb is None:
        return False
    if qa.unit is not None and qb.unit is not None and qa.unit != qb.unit:
        return False
    return qa.value == qb.value
