"""Minimal s-expression reader/writer for KiCad files (independent helper for the known-answer set)."""


def tokens(s):
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r\n":
            i += 1
        elif c in "()":
            yield c
            i += 1
        elif c == '"':
            j = i + 1
            while s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            yield s[i:j + 1]
            i = j + 1
        else:
            j = i
            while j < n and s[j] not in " \t\r\n()":
                j += 1
            yield s[i:j]
            i = j


def parse(s):
    stack = [[]]
    for t in tokens(s):
        if t == "(":
            stack.append([])
        elif t == ")":
            x = stack.pop()
            stack[-1].append(x)
        else:
            stack[-1].append(t)
    assert len(stack) == 1 and len(stack[0]) == 1, "unbalanced"
    return stack[0][0]


def uq(a):
    if isinstance(a, str) and len(a) >= 2 and a[0] == '"' and a[-1] == '"':
        return a[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return a


def q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def find(node, key):
    return [x for x in node if isinstance(x, list) and x and x[0] == key]


def find1(node, key):
    r = find(node, key)
    return r[0] if r else None


def dump(n, ind=0):
    if not isinstance(n, list):
        return n
    if all(not isinstance(x, list) for x in n):
        return "(" + " ".join(n) + ")"
    s = "(" + n[0]
    i = 1
    while i < len(n) and not isinstance(n[i], list):
        s += " " + n[i]
        i += 1
    for x in n[i:]:
        s += "\n" + "\t" * (ind + 1) + dump(x, ind + 1)
    return s + "\n" + "\t" * ind + ")"
