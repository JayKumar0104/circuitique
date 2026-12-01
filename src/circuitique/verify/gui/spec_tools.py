"""Textual editing of the intent and specification files, vocabulary import, and reusable specification snippets.

Entries are replaced or inserted as text, so the rest of the file, comments included, stays byte for byte as it was. Every
edit is checked by loading the result: it must equal the intended data. Where that cannot be done the file is written anew,
and the caller is told which comments that loses.

Importing the vocabulary gives the writer of a specification the names of things (references, pin numbers, pin names). It
must not give them connectivity, values or net names: a specification that takes those from the design verifies nothing.
"""
from __future__ import annotations

import re

import yaml

from ...model import Design, LoadError
from ...spec import SpecError, _check_depth, _StrictLoader, parse_spec
from ..project import need_id

FLOW_SECTIONS = frozenset({"nets", "parts"})     # entries written on one line


class _Dumper(yaml.SafeDumper):
    yaml_implicit_resolvers: dict = {}

    def ignore_aliases(self, data):
        return True


for _first, _rules in _StrictLoader.yaml_implicit_resolvers.items():
    for _tag, _rx in _rules:       # quote exactly what the strict loader would not read back as the same text
        _Dumper.add_implicit_resolver(_tag, _rx, [_first])


def load(text: str, what: str = "file"):
    try:
        obj = yaml.load(text, Loader=_StrictLoader)
    except (yaml.YAMLError, ValueError, RecursionError) as e:
        raise LoadError(f"{what}: invalid YAML: {e}") from e
    _check_depth(obj)
    return obj


def dump(obj, flow: bool = False) -> str:
    text = yaml.dump(obj, Dumper=_Dumper, default_flow_style=flow or None, width=1000000, sort_keys=False, allow_unicode=True)
    return text.removesuffix("...\n").rstrip("\n")


def _comments(text: str) -> list:
    """(position, text) of every comment, found with the YAML scanner's own idea of where scalars are."""
    spans = []
    try:
        for t in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(t, yaml.ScalarToken):
                spans.append((t.start_mark.index, t.end_mark.index))
    except yaml.YAMLError:
        return []
    out, pos, i = [], 0, 0
    while (pos := text.find("#", pos)) >= 0:
        while i < len(spans) and spans[i][1] <= pos:
            i += 1
        if i < len(spans) and spans[i][0] <= pos:
            pos = spans[i][1]
            continue
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end
        if pos == 0 or text[pos - 1] in " \t\n":
            out.append((pos, text[pos:end].strip()))
        pos = end
    return out


def _end(node) -> int:
    """End of the node's own text. PyYAML ends a block collection at the next token, after blank lines and comments."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        return _end(last[1] if isinstance(last, tuple) else last)
    return node.end_mark.index


def _indent(text: str, by: int) -> str:
    return text.replace("\n", "\n" + " " * by)


def edit(text: str, section: str, key, value, rename=None) -> tuple:
    """Set (``value``), add, or delete (``value`` None) one entry of a section and return (new text, comments lost).

    For the requirement list ``key`` is the id; elsewhere it is the mapping key. ``rename`` is the entry's new key.
    ``value`` is the whole entry. Other entries and all text outside this entry are untouched when possible."""
    obj = load(text) or {}
    if not isinstance(obj, dict):
        raise LoadError("the file is not a mapping")
    listed = section == "requirements"
    cur = obj.get(section)
    if cur is not None and not isinstance(cur, list if listed else dict):
        raise LoadError(f"{section} is not a {'list' if listed else 'mapping'}")
    want, new = dict(obj), rename or key
    items = list(cur or []) if listed else list((cur or {}).items())
    at = next((i for i, r in enumerate(items) if (r.get("id") if listed and isinstance(r, dict) else None if listed else r[0]) == key), None)
    if value is None and at is None:
        raise LoadError(f"{section} has no entry {key!r}")
    if not listed and new != key and new in (cur or {}):
        raise LoadError(f"{section} already has an entry {new!r}")
    if value is not None and at is not None and new == key and value == (items[at] if listed else items[at][1]):
        return text, []
    one = [] if value is None else [value] if listed else [(new, value)]
    items = items + one if at is None else items[:at] + one + items[at + 1:]
    want[section] = items if listed else dict(items)
    try:
        out, lost = _splice(text, section, at, new, value, listed)
        if load(out) == want and (listed or list(load(out)[section] or {}) == list(want[section])):
            return out, lost
    except (LoadError, yaml.YAMLError, ValueError):
        pass
    return dump(want) + "\n", [c for _, c in _comments(text)]


def _entry(section, key, value, listed, indent, flow) -> str:
    if listed:
        return "- " + (dump(value, True) if flow else _indent(dump(value), indent + 2))
    k = dump(key)
    if flow or section in FLOW_SECTIONS or not isinstance(value, (dict, list)) or not value:
        return f"{k}: {dump(value, True)}"
    return f"{k}:\n" + " " * (indent + 2) + _indent(dump(value), indent + 2)


def _splice(text, section, at, key, value, listed) -> tuple:
    root = yaml.compose(text, Loader=_StrictLoader)
    pair = None if root is None else next(((k, v) for k, v in root.value if k.value == section), None)
    if pair is None or not pair[1].value:
        body = f"{section}:\n  " + _entry(section, key, value, listed, 2, False) + "\n"
        if pair is None:
            if root is not None and root.flow_style:
                raise LoadError("flow style")
            return (text if not text or text.endswith("\n") else text + "\n") + ("\n" if text.strip() else "") + body, []
        a, b = pair[0].start_mark.index, max(_end(pair[1]), pair[0].end_mark.index + 1)
        return text[:a] + body.rstrip("\n") + text[b:], []
    node = pair[1]
    if node.flow_style:
        raise LoadError("flow style")
    items = node.value
    start = lambda i: (items[i] if listed else items[i][0]).start_mark  # noqa: E731
    last = lambda i: _end(items[i] if listed else items[i][1])  # noqa: E731
    col = node.start_mark.column
    if at is None:
        pos = max(last(len(items) - 1), items[-1][0].end_mark.index + 1 if not listed else 0)
        nl = text.find("\n", pos)
        line_end = len(text) if nl < 0 else nl
        flow = listed and isinstance(items[-1], yaml.MappingNode) and bool(items[-1].flow_style)
        return text[:line_end] + "\n" + " " * col + _entry(section, key, value, listed, col, flow) + text[line_end:], []
    a, b = (text.rfind("-", 0, start(at).index) if listed else start(at).index), last(at)
    if not listed:
        b = max(b, items[at][0].end_mark.index + 1)
    if value is None:
        if len(items) == 1:
            lost = [c for p, c in _comments(text) if pair[0].end_mark.index <= p < b]
            return text[:pair[0].start_mark.index] + f"{section}: " + ("[]" if listed else "{}") + text[b:], lost
        nl = text.find("\n", b)
        b2 = len(text) if nl < 0 else nl + 1
        a2 = text.rfind("\n", 0, a) + 1
        return text[:a2] + text[b2:], [c for p, c in _comments(text) if a2 <= p < b2]
    old = items[at] if listed else items[at][1]
    flow = isinstance(old, yaml.CollectionNode) and bool(old.flow_style)
    return text[:a] + _entry(section, key, value, listed, col, flow) + text[b:], [c for p, c in _comments(text) if a <= p < b]


# ---- vocabulary

HEADER = "# Vocabulary imported"


def natural(s: str) -> list:
    return [(0, int(x), "") if x.isdecimal() else (1, 0, x) for x in re.split(r"([0-9]+)", s) if x]


def vocabulary(design: Design) -> list:
    """References with their pin numbers and pin names, and nothing else, in an order that says nothing about the design."""
    pins: dict = {ref: {} for ref in design.parts}
    for ref, p in design.parts.items():
        lp = design.libparts.get((p.lib, p.libpart))
        for x in lp.pins if lp else ():
            pins[ref][x.num] = "" if x.name == "~" else x.name
    for ref, num in design.pins:
        meta = design.pin_meta.get((ref, num)) or (("", ""),)
        d = pins.setdefault(ref, {})
        d[num] = d.get(num) or (meta[0][0] if meta[0][0] != num else "")
    return [{"ref": r, "pins": [{"num": n, "name": pins[r][n]} for n in sorted(pins[r], key=natural)]} for r in sorted(pins, key=natural)]


def mark_vocabulary(text: str, filename: str, sha256: str, date: str) -> str:
    """Record in the file's header that its vocabulary was imported. A previous record is replaced."""
    line = (f"{HEADER} from {re.sub(r'[^ -~]', '?', filename)} (sha256 {sha256[:16]}) on {date}: references, pin numbers and pin names only. "
            "Connectivity, values and net names were not imported.")
    rest = [x for x in text.split("\n") if not x.startswith(HEADER)]
    return "\n".join([line, *rest])


def independence_notes(text: str, design: Design | None) -> list:
    """Signs that a specification was produced from the design instead of written independently of it."""
    try:
        nets = (load(text) or {}).get("nets")
    except (LoadError, AttributeError):
        nets = None
    nets = nets if isinstance(nets, dict) else {}
    notes = []
    auto = [n for n in nets if isinstance(n, str) and re.match(r"/?(Net-\(|unconnected-\()", n)]
    if auto:
        notes.append(f"{len(auto)} net name(s) are ones KiCad generates (for example {auto[0]}). A name like that can only come from the design, "
                     "so treat this specification as generated, not as independent.")
    # comments that wrap over several lines are read as one text, then sentence by sentence
    prose = re.sub(r"\s*\n\s*#?\s*", " ", "\n".join(c.lstrip("# ") for _, c in _comments(text) if not c.startswith(HEADER)))
    for c in re.split(r"(?<=[.;])\s", prose):
        if re.search(r"\b(generated|exported|extracted|created) (from|by)\b", c, re.I) and not re.search(r"\bnot\b", c, re.I):
            notes.append(f"A comment says the text was generated: {c[:120]}")
    if design is not None and nets:
        actual: dict = {}
        for (ref, num), net in design.connected_pins().items():
            actual.setdefault(net, []).append(f"{ref}.{num}")
        if len(actual) >= 4 and [(str(k).lstrip("/"), v) for k, v in nets.items()] == list(actual.items()):
            notes.append("Nets, names and the order of pins are exactly the netlist's, entry by entry. Treat this specification as generated.")
    return notes


def spec_problems(text: str) -> list:
    try:
        parse_spec(load(text, "specification"))
    except SpecError as e:
        m = re.match(r"(net|part) (\S+?):", str(e))
        return [{"message": str(e), "id": m.group(2) if m else None, "section": {"net": "nets", "part": "parts"}[m.group(1)] if m else None}]
    except LoadError as e:
        return [{"message": str(e), "id": None, "section": None}]
    return []


def connect(text: str, joins: dict, values: dict | None = None) -> tuple:
    """Add pins to nets and, where given, values to parts. A pin that the text already puts elsewhere is an error."""
    obj, lost = load(text) or {}, []
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k) or {}, dict) for k in ("nets", "parts")):
        raise LoadError("the specification's nets and parts must be mappings")
    where = {p: n for n, pins in (obj.get("nets") or {}).items() for p in pins or []}
    for net, pins in joins.items():
        for p in pins:
            if where.get(p, net) != net:
                raise LoadError(f"{p} is already on net {where[p]}; remove it there first")
            if [n for n, ps in joins.items() if p in ps] != [net]:
                raise LoadError(f"{p} would be on two nets")
    for net, pins in joins.items():
        have = list((obj.get("nets") or {}).get(net) or [])
        add = [p for p in dict.fromkeys(pins) if p not in have]
        if add:
            text, gone = edit(text, "nets", net, have + add)
            lost += gone
            obj = load(text)
    for ref, value in (values or {}).items():
        old = (obj.get("parts") or {}).get(ref) or {}
        if value and old.get("value") not in (None, value):
            raise LoadError(f"{ref} already has the value {old['value']}")
        if value and not old.get("value"):
            text, gone = edit(text, "parts", ref, {**old, "value": value})
            lost += gone
            obj = load(text)
    return text, lost


# ---- snippets: frequent constraints, spelled out as nets and values

SNIPPETS = {
    "decoupling": ("Capacitor between two nets", "Decoupling or bulk capacitor: one pin on the supply, the other on ground.",
                   ["C", "supply", "ground"]),
    "series": ("Series part between two nets", "Series resistor, ferrite bead or fuse.", ["R", "in", "out"]),
    "divider": ("Divider", "Two resistors from top to bottom with a tap between them.", ["R_top", "R_bottom", "top", "tap", "bottom"]),
    "rc_lowpass": ("RC low-pass", "Series resistor, then a capacitor to ground.", ["R", "C", "in", "out", "ground"]),
    "rc_highpass": ("RC high-pass", "Series capacitor, then a resistor to the reference.", ["C", "R", "in", "out", "reference"]),
    "pull": ("Pull-up or pull-down", "Resistor from a signal to a supply or ground.", ["R", "signal", "to"]),
}
_TWO = {"decoupling": [("C", "supply", "ground")], "series": [("R", "in", "out")], "pull": [("R", "signal", "to")],
        "divider": [("R_top", "top", "tap"), ("R_bottom", "tap", "bottom")], "rc_lowpass": [("R", "in", "out"), ("C", "out", "ground")],
        "rc_highpass": [("C", "in", "out"), ("R", "out", "reference")]}


def snippet(name: str, a: dict) -> tuple:
    """(joins, values) of a snippet. Two-terminal parts are given as {ref, a, b, value}: pin ``a`` is on the first net."""
    if name not in SNIPPETS:
        raise LoadError(f"unknown snippet {name!r}")
    for f in SNIPPETS[name][2]:
        v = a.get(f)
        if re.match(r"[RC](_|\Z)", f):
            if not isinstance(v, dict) or not all(isinstance(v.get(k), str) and v[k] for k in ("ref", "a", "b")) or v["a"] == v["b"]:
                raise LoadError(f"{f}: needs a reference and two different pins")
            need_id(v["ref"], f)
        elif not isinstance(v, str) or not v.strip():
            raise LoadError(f"{f}: needs a net name")
    joins: dict = {}
    values: dict = {}
    for part, n1, n2 in _TWO[name]:
        p, n1, n2 = a[part], a[n1].strip(), a[n2].strip()
        if n1 == n2:
            raise LoadError(f"{p['ref']}: both pins would be on net {n1}")
        joins.setdefault(n1, []).append(f"{p['ref']}.{p['a']}")
        joins.setdefault(n2, []).append(f"{p['ref']}.{p['b']}")
        if p.get("value"):
            values[p["ref"]] = str(p["value"])
    return joins, values
