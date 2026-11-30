"""Strict accessors for parsed KiCad s-expressions: every malformed or repeated record is a ``LoadError``."""
from __future__ import annotations

import re

from .model import LoadError, short_repr, strip_net
from .sexp import find, is_quoted, uq

# At most 18 digits: guards against Python's int-string digit limit (4300) and absurd codes/net IDs.
_NONNEG_INT = re.compile(r"[0-9]{1,18}\Z")


def one(node, head, where, required=False):
    """The single child list ``(head ...)`` of ``node``; None if absent (an error if ``required``); a repeat is an error."""
    found = find(node, head)
    if len(found) > 1:
        raise LoadError(f"{where}: ({head} ...) appears more than once")
    if not found:
        if required:
            raise LoadError(f"{where}: no ({head} ...)")
        return None
    return found[0]


def text(node, head, where, required=False):
    """The unquoted text of a field ``(head "text")``: exactly one atom, at most one such field."""
    f = one(node, head, where, required)
    if f is None:
        return None
    if len(f) != 2 or not isinstance(f[1], str):
        raise LoadError(f"{where}: malformed ({head} ...): expected exactly one text value")
    return uq(f[1])


def atom(x, where):
    """``x`` must be an atom (not a nested list); returns the raw token."""
    if not isinstance(x, str):
        raise LoadError(f"{where}: expected a text token, found a nested expression")
    return x


def check_records(node, where: str, allowed_heads, *, start: int = 1, allowed_bare=frozenset()) -> None:
    """Validate every child item of ``node[start:]`` so no record can silently disappear.

    Every list child must be non-empty with an unquoted keyword head in ``allowed_heads`` (exact, case-sensitive);
    any bare atom must be unquoted and in ``allowed_bare``.
    """
    for item in node[start:]:
        if isinstance(item, list):
            if not item:
                raise LoadError(f"{where}: empty expression () is not allowed")
            head = item[0]
            if not isinstance(head, str) or is_quoted(head):
                raise LoadError(f"{where}: record keyword {short_repr(head)} must be an unquoted identifier")
            if head not in allowed_heads:
                raise LoadError(f"{where}: unrecognised record ({head} ...)")
        else:
            if is_quoted(item) or item not in allowed_bare:
                raise LoadError(f"{where}: unexpected token {short_repr(item)}")


def parse_nonneg_int(token, where: str, *, allow_quoted: bool = False) -> int:
    """Parse a non-negative integer token of at most 18 digits, or raise ``LoadError``."""
    if not isinstance(token, str):
        raise LoadError(f"{where}: expected an integer token, found a nested expression")
    if not allow_quoted and is_quoted(token):
        raise LoadError(f"{where}: integer token {token} must not be quoted")
    raw = uq(token) if allow_quoted else token
    if not _NONNEG_INT.match(raw):
        raise LoadError(f"{where}: {token!r} is not a non-negative integer of at most 18 digits")
    return int(raw)


class NetRegistry:
    """Track net declarations and usages for one file, rejecting duplicates and normalisation collisions."""

    def __init__(self, kind: str):
        self.kind = kind
        self.raw_declared: set[str] = set()
        self.display: dict[str, str] = {}   # norm_net(raw) -> raw

    def declare(self, raw: str, *, allow_empty: bool = False) -> None:
        if raw == "":
            if not allow_empty:
                raise LoadError(f"{self.kind}: empty net name")
            return
        if raw.lstrip("/") == "":
            raise LoadError(f"{self.kind}: net name {raw!r} has no name after leading '/'")
        if raw in self.raw_declared:
            raise LoadError(f"{self.kind}: net name {raw!r} is used by more than one net record")
        self.raw_declared.add(raw)
        self.observe(raw)

    def observe(self, raw: str | None) -> None:
        if raw is None or raw == "":
            return
        if raw.lstrip("/") == "":
            raise LoadError(f"{self.kind}: net name {raw!r} has no name after leading '/'")
        shown = strip_net(raw)
        if shown is not None:
            existing = self.display.get(shown)
            if existing is not None and existing != raw:
                raise LoadError(
                    f"ambiguous {self.kind} net names {existing!r} and {raw!r}: two different nets would be called "
                    f"{shown!r} once leading '/' is removed, so they cannot be compared by name"
                )
            self.display[shown] = raw
