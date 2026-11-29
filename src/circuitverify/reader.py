"""Strict accessors for parsed KiCad s-expressions: every malformed or repeated record is a ``LoadError``."""
from __future__ import annotations

from .model import LoadError
from .sexp import find, uq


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
