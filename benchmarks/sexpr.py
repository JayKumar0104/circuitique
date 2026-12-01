"""S-expression reader for the benchmark, with text positions so that a file can be edited without rewriting the rest.

Written for the benchmark and independent of the tool being measured. It also offers the four functions the example
scripts in examples/*/tools use (parse, find, find1, uq), so those scripts run without the measured package.
"""
import re

_TOKEN = re.compile(r'\s*(?:(\()|(\))|("(?:[^"\\]|\\.)*")|([^\s()"]+))', re.S)


class Atom(str):
    __slots__ = ("start", "end")


class Node(list):
    __slots__ = ("start", "end")


def parse(text):
    stack, pos, root = [], 0, None
    while True:
        m = _TOKEN.match(text, pos)
        if not m:
            if text[pos:].strip() or stack:
                raise ValueError("malformed or truncated s-expression")
            return root
        pos = m.end()
        if m.group(1):
            n = Node()
            n.start = m.start(1)
            if stack:
                stack[-1].append(n)
            elif root is not None:
                raise ValueError("more than one top-level expression")
            stack.append(n)
        elif m.group(2):
            n = stack.pop()
            n.end = m.end()
            if not stack:
                root = n
        else:
            a = Atom(m.group(3) or m.group(4))
            a.start, a.end = (m.span(3) if m.group(3) else m.span(4))
            stack[-1].append(a)


def uq(s):
    return re.sub(r"\\(.)", r"\1", s[1:-1]) if len(s) > 1 and s[0] == '"' else str(s)


def q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def find(node, key):
    return [x for x in node if isinstance(x, list) and x and x[0] == key]


def find1(node, key):
    f = find(node, key)
    return f[0] if f else None


def text(node, key, default=""):
    n = find1(node, key)
    return uq(n[1]) if n is not None and len(n) > 1 else default


def walk(node):
    """Every list node below (and including) node."""
    yield node
    for x in node:
        if isinstance(x, list):
            yield from walk(x)


class Doc:
    """One file: edits are collected against the parsed positions and applied together by save()."""

    def __init__(self, path):
        self.path = path
        with open(path, encoding="utf-8", newline="") as f:
            self.text = f.read()
        self.root, self.edits = parse(self.text), []

    def replace(self, item, new):
        self.edits.append((item.start, item.end, new))

    def delete(self, item):
        self.edits.append((item.start, item.end, ""))

    def insert(self, pos, new):
        self.edits.append((pos, pos, new))

    def append(self, new):
        """Insert before the closing parenthesis of the file's root."""
        self.insert(self.root.end - 1, new + "\n")

    def save(self):
        t, last = self.text, None
        for s, e, new in sorted(self.edits, key=lambda x: (x[0], x[1]), reverse=True):
            if last is not None and e > last:
                raise ValueError("overlapping edits")
            t, last = t[:s] + new + t[e:], s
        parse(t)
        with open(self.path, "w", encoding="utf-8", newline="") as f:
            f.write(t)

    # schematic symbols and board footprints, by reference

    def by_ref(self, ref):
        kind = "footprint" if self.root[0] == "kicad_pcb" else "symbol"
        hits = [n for n in find(self.root, kind) if any(uq(p[1]) == "Reference" and uq(p[2]) == ref for p in find(n, "property"))]
        if len(hits) != 1:
            raise KeyError(f"{ref}: {len(hits)} found in {self.path}")
        return hits[0]

    def prop(self, node, key):
        for p in find(node, "property"):
            if uq(p[1]) == key:
                return p
        raise KeyError(key)

    def set_prop(self, ref, key, value):
        self.replace(self.prop(self.by_ref(ref), key)[2], q(value))
