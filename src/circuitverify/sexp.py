"""Minimal S-expression parser for KiCad files.

Adapted from a small parser used in an earlier private project. Atoms are kept
as raw strings (quoted strings keep their quotes; use ``uq`` to unquote).
Malformed input raises ``ParseError`` with a line number.
"""
import re


class ParseError(ValueError):
    """Raised for malformed S-expression text."""


_tok = re.compile(r'\s*(\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+)', re.S)
_ws_end = re.compile(r"\s*\Z")


def _line(text, pos):
    return text.count("\n", 0, pos) + 1


def parse(text):
    """Parse one top-level S-expression and return it as nested lists of str."""
    stack, cur = [], []
    pos = 0
    top = None
    while True:
        m = _tok.match(text, pos)
        if m is None:
            if _ws_end.match(text, pos):
                break
            raise ParseError(f"line {_line(text, pos)}: unexpected character or unterminated string near {text[pos:pos + 20]!r}")
        pos = m.end()
        t = m.group(1)
        if top is not None:
            raise ParseError(f"line {_line(text, m.start(1))}: content after the top-level expression")
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            if not stack:
                raise ParseError(f"line {_line(text, m.start(1))}: unmatched ')'")
            done = cur
            cur = stack.pop()
            cur.append(done)
            if not stack:
                top = done
        else:
            if not stack:
                raise ParseError(f"line {_line(text, m.start(1))}: atom outside any expression")
            cur.append(t)
    if stack:
        raise ParseError(f"unbalanced: {len(stack)} unclosed '(' at end of input")
    if top is None:
        raise ParseError("empty input")
    return top


def uq(s):
    """Unquote an atom produced by ``parse``."""
    if len(s) >= 2 and s.startswith('"') and s.endswith('"'):
        return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), s[1:-1], flags=re.S)
    return s


def find(node, head):
    """All direct child lists whose first element is ``head``."""
    return [x for x in node if isinstance(x, list) and x and x[0] == head]


def find1(node, head):
    r = find(node, head)
    return r[0] if r else None
