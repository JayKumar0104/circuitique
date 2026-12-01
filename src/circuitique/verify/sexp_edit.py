"""Span-preserving editor for KiCad s-expression files (.kicad_sch, .kicad_pcb, .net).

``Doc`` parses a file with the position of every atom and list and collects replacements, insertions and deletions.
``Doc.text()`` applies them; every character outside an edited span is unchanged. Tokens, quoting and escapes follow
``circuitique.sexp`` (the same token pattern), so whatever the structural reader accepts has the same meaning here.
"""
from __future__ import annotations

import re

from ..sexp import MAX_DEPTH, ParseError, _line, _SURROGATE, _tok, _ws_end, is_quoted, uq

_BARE = re.compile(r'[^\s()"]+\Z')


class Atom:
    """One token. ``text`` is its meaning (unquoted), ``raw`` what the file says."""

    __slots__ = ("start", "end", "raw", "parent")

    def __init__(self, start: int, end: int, raw: str, parent):
        self.start, self.end, self.raw, self.parent = start, end, raw, parent

    @property
    def text(self) -> str:
        return uq(self.raw)

    def __repr__(self) -> str:
        return f"Atom({self.raw})"


class Node:
    """One parenthesised list: ``file text[start:end]`` is exactly ``(...)``."""

    __slots__ = ("start", "end", "items", "parent")

    def __init__(self, start: int, parent):
        self.start, self.end, self.items, self.parent = start, -1, [], parent

    @property
    def head(self) -> str:
        first = self.items[0] if self.items else None
        return first.raw if isinstance(first, Atom) else ""

    def atom(self, i: int) -> Atom | None:
        return self.items[i] if i < len(self.items) and isinstance(self.items[i], Atom) else None

    def value(self, i: int = 1) -> str | None:
        """Meaning of the i-th element when it is an atom."""
        a = self.atom(i)
        return None if a is None else a.text

    def children(self, head: str | None = None) -> list:
        return [x for x in self.items if isinstance(x, Node) and (head is None or x.head == head)]

    def child(self, head: str) -> "Node | None":
        return next(iter(self.children(head)), None)

    def walk(self):
        """This node and every list below it, in file order."""
        stack = [self]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(x for x in reversed(n.items) if isinstance(x, Node))

    def plain(self):
        """Nested lists of raw atoms: what ``circuitique.sexp.parse`` returns for the same text."""
        return [x.plain() if isinstance(x, Node) else x.raw for x in self.items]

    def __repr__(self) -> str:
        return f"Node({self.head} {self.start}:{self.end})"


def parse_spans(text: str) -> Node:
    """Parse one top-level expression, keeping positions. Same grammar and errors as ``sexp.parse``."""
    if not isinstance(text, str):
        raise ParseError("input must be text")
    bad = _SURROGATE.search(text)
    if bad is not None:
        raise ParseError(f"line {_line(text, bad.start())}: invalid UTF-16 surrogate code point in input")
    stack: list = []
    top, pos, n = None, 0, len(text)
    while True:
        m = _tok.match(text, pos)
        if m is None:
            if _ws_end.match(text, pos):
                break
            raise ParseError(f"line {_line(text, pos)}: unexpected character or unterminated string")
        pos, t, at = m.end(), m.group(1), m.start(1)
        if top is not None:
            raise ParseError(f"line {_line(text, at)}: content after the top-level expression")
        if t == "(":
            if len(stack) >= MAX_DEPTH:
                raise ParseError(f"line {_line(text, at)}: nesting depth exceeds {MAX_DEPTH}")
            node = Node(at, stack[-1] if stack else None)
            if stack:
                stack[-1].items.append(node)
            stack.append(node)
        elif t == ")":
            if not stack:
                raise ParseError(f"line {_line(text, at)}: unmatched ')'")
            node = stack.pop()
            node.end = pos
            if not stack:
                top = node
        else:
            if not stack:
                raise ParseError(f"line {_line(text, at)}: atom outside any expression")
            if is_quoted(t):
                if pos < n and text[pos] not in " \t\r\n()":
                    raise ParseError(f"line {_line(text, pos)}: unexpected character after quoted string")
                try:
                    uq(t)
                except ParseError as e:
                    raise ParseError(f"line {_line(text, at)}: {e}") from e
            elif pos < n and text[pos] == '"':
                raise ParseError(f"line {_line(text, pos)}: unexpected '\"' adjacent to atom")
            stack[-1].items.append(Atom(at, pos, t, stack[-1]))
    if stack:
        raise ParseError(f"unbalanced: {len(stack)} unclosed '(' at end of input")
    if top is None:
        raise ParseError("empty input")
    return top


def quote(s: str) -> str:
    """``s`` as a quoted atom, with the escapes KiCad's writer uses. ``uq(quote(s)) == s``."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def like(atom: Atom, new: str) -> str:
    """``new`` written the way ``atom`` is: quoted if it was quoted, or if it cannot be written bare."""
    return quote(new) if is_quoted(atom.raw) or not _BARE.match(new) else new


class Doc:
    """A file being edited. Edits refer to positions in the ORIGINAL text, so their order does not matter; two edits
    that touch the same span are refused."""

    def __init__(self, data: bytes | str):
        self.original = data.decode("utf-8") if isinstance(data, bytes) else data
        self.root = parse_spans(self.original)
        self._edits: list = []     # (start, end, replacement)

    def span(self, item) -> str:
        return self.original[item.start:item.end]

    def _add(self, start: int, end: int, new: str) -> None:
        for s, e, _ in self._edits:
            if start < e and s < end or (start, end) == (s, e) or s < start == end < e or start < s == e < end:
                raise ValueError(f"edits overlap at {start}:{end} and {s}:{e}")
        self._edits.append((start, end, new))

    def replace(self, item, new: str) -> None:
        """Replace an atom or a whole list with ``new`` (file syntax)."""
        self._add(item.start, item.end, new)

    def set_text(self, atom: Atom, meaning: str) -> None:
        """Give an atom another meaning, keeping its quoting style."""
        self._add(atom.start, atom.end, like(atom, meaning))

    def insert_after(self, item, new: str) -> None:
        self._add(item.end, item.end, new)

    def insert_before(self, item, new: str) -> None:
        self._add(item.start, item.start, new)

    def append_child(self, node: Node, new: str) -> None:
        """Insert before the closing parenthesis of ``node``."""
        self._add(node.end - 1, node.end - 1, new)

    def delete(self, item) -> None:
        """Remove an atom or list together with the whitespace before it."""
        start = item.start
        while start > 0 and self.original[start - 1] in " \t\r\n":
            start -= 1
        # two tokens must not run together when the one between them goes
        before, after = self.original[start - 1:start], self.original[item.end:item.end + 1]
        glue = " " if before not in ("", "(", ")") and after not in ("", "(", ")", " ", "\t", "\r", "\n") else ""
        self._add(start, item.end, glue)

    @property
    def edited(self) -> bool:
        return bool(self._edits)

    def text(self) -> str:
        out, pos = [], 0
        for start, end, new in sorted(self._edits):
            out += [self.original[pos:start], new]
            pos = end
        return "".join(out) + self.original[pos:]

    def data(self) -> bytes:
        """The edited file, checked to still be one well-formed expression."""
        t = self.text()
        parse_spans(t)
        return t.encode("utf-8")


# ---- the few shapes KiCad files have in common

def prop(node: Node, name: str) -> Atom | None:
    """Value atom of ``(property "NAME" "VALUE" ...)`` (KiCad 6 and newer), or of ``(fp_text name "VALUE")``."""
    for p in node.children("property"):
        if p.value(1) == name:
            return p.atom(2)
    for p in node.children("fp_text"):
        if (p.value(1) or "").lower() == name.lower():
            return p.atom(2)
    return None


def numbers(node: Node | None) -> list:
    """Numeric atoms of ``(at x y [rot])``, ``(start x y)`` ... as floats; [] if the node is absent."""
    out: list = []
    for a in (node.items[1:] if node else []):
        try:
            out.append(float(a.raw) if isinstance(a, Atom) else None)
        except ValueError:
            break
    return [x for x in out if x is not None]


def number(v: float) -> str:
    """Shortest fixed-point text of a coordinate at KiCad's 1 nm resolution."""
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def set_at(doc: Doc, at: Node, *, x=None, y=None, rot=None) -> None:
    """Change fields of an ``(at x y [rot])`` node; a missing rotation atom is added when needed."""
    for i, v in ((1, x), (2, y), (3, rot)):
        if v is None:
            continue
        a = at.atom(i)
        if a is not None and re.match(r"[+-]?[0-9.]", a.raw):
            doc.replace(a, number(v))
        elif i == 3:
            doc.insert_after(at.atom(2), " " + number(v))
