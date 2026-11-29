"""Minimal S-expression parser for KiCad files.

Adapted from a small parser used in an earlier private project (first version
imported unchanged apart from this docstring; fixes follow as separate commits).
Atoms are kept as raw strings (quoted strings keep their quotes).
"""
import re
_tok = re.compile(r'\s*(\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+)', re.S)

def parse(text):
    stack, cur = [], []
    for m in _tok.finditer(text):
        t = m.group(1)
        if t == "(":
            stack.append(cur); cur = []
        elif t == ")":
            done = cur; cur = stack.pop(); cur.append(done)
        else:
            cur.append(t)
    assert not stack, "unbalanced"
    return cur[0]

def uq(s):
    return s[1:-1].replace('\\"', '"').replace("\\\\", "\\") if s.startswith('"') else s

def find(node, head):
    return [x for x in node if isinstance(x, list) and x and x[0] == head]

def find1(node, head):
    r = find(node, head)
    return r[0] if r else None
