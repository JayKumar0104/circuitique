"""Simulation model bindings: which model stands for which actual part, and the proof that it is that part.

A binding states what it was written for (value, footprint, symbol or fields such as MPN). If the part in the netlist
differs from that, the binding does not apply and everything that depends on it is not verified.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import functools
import hashlib
import os
import re

from ...model import LoadError, read_input
from ...values import values_equal
from ..project import ProjectError, need_keys, need_map, need_text
from ..quantity import parse
from .models import ModelError, read_model

EXPECT = ("expect_value", "expect_footprint", "expect_symbol", "expect_field")
ACTIONS = ("include", "open", "short", "primitive")
# What a pin of a subcircuit model is for, where the symbol's pin type does not say: the facts the checks of what feeds a pin
# and of the supply range rest on. biased_input: an input that the part itself biases (its data sheet says so); open_collector,
# open_emitter: an output that may be pulled beyond the supply on one side; passive: a terminal whose current the circuit sets
# (a switch contact, a gain pin); nc: not connected inside the part.
ROLES = ("input", "biased_input", "output", "open_collector", "open_emitter", "supply", "ground", "passive", "nc")
PORTS = {"D": (2,), "Q": (3, 4), "M": (3, 4), "J": (3,)}
PRIMITIVE_UNIT = {"R": "ohm", "C": "F", "L": "H"}
OPEN = "open"
_NOT_IDENTITY = ("tolerance", "voltage", "power", "current", "temperature", "datasheet", "description", "footprint", "package", "dielectric", "manufacturer")
_WHAT = {"expect_value": "value", "expect_footprint": "footprint (library:name)", "expect_symbol": "symbol (library:name)"}
_INSTANCE = {"D": ("area", "m"), "Q": ("area", "m"), "M": ("w", "l", "m", "ad", "as", "pd", "ps"), "J": ("area", "m")}


@dataclass
class Binding:
    key: str
    expect: dict
    action: str
    include: str = ""
    subckt: str = ""
    model: str = ""
    type: str = ""
    pins: list = field(default_factory=list)
    params: dict = field(default_factory=dict)
    shorts: list = field(default_factory=list)
    kind: str = ""
    value: float = 0.0
    source: str = ""
    fidelity: str = ""
    temperature: tuple | None = None
    assumes: list = field(default_factory=list)
    voltages: list = field(default_factory=list)      # (pin, pin, min, max)
    roles: dict = field(default_factory=dict)         # pin -> one of ROLES


def parse_expect(d: dict, w: str) -> dict:
    out = {}
    for k in EXPECT[:3]:
        if d.get(k) is not None:
            out[k] = need_text(d[k], f"{w}: {k}")
    if d.get("expect_field") is not None:
        f = need_map(d["expect_field"], f"{w}: expect_field")
        for n, v in f.items():
            need_text(v, f"{w}: expect_field {n}")
        if f and all(re.sub(r"[\s_\-]", "", str(n).lower()) in _NOT_IDENTITY for n in f):
            raise ProjectError(f"{w}: expect_field {', '.join(map(str, f))} does not identify a part (many parts share it); add a field that does to "
                               "expect_field, the MPN for example, or add expect_value")
        if f:
            out["expect_field"] = dict(f)
    for k in EXPECT[:3]:
        if k in out and not out[k].strip("*?[]:"):
            raise ProjectError(f"{w}: {k} {out[k]!r} matches anything; write the {_WHAT[k]} it was written for, or a pattern that names it")
    if not out:
        raise ProjectError(f"{w}: states no identity, so nothing ties it to the actual part: add expect_value (the value it was written for) or "
                           "expect_field (the MPN, for example)" + ("; a connector or test point bound open may give expect_symbol instead"
                                                                    if w.startswith("model ") else ""))
    return out


def parse_binding(key: str, raw) -> Binding:
    w = f"model {key}"
    if not isinstance(key, str) or not key or not key.strip():
        raise ProjectError(f"{w}: expected a reference or a pattern")
    d = need_keys(need_map(raw, w), w, (*EXPECT, *ACTIONS, "subckt", "model", "type", "pins", "params", "source", "fidelity",
                                        "valid_range", "assumes", "roles"))
    expect = parse_expect(d, w)
    given = [a for a in ACTIONS if d.get(a) not in (None, False)]
    if len(given) != 1:
        raise ProjectError(f"{w}: needs exactly one of include, open, short, primitive")
    b = Binding(key, expect, given[0], source=_opt(d, "source", w), fidelity=_opt(d, "fidelity", w))
    # requirements about something this model was simply given: a pass would only repeat the assumption
    b.assumes = d.get("assumes") or []
    if not isinstance(b.assumes, list) or any(not isinstance(x, str) for x in b.assumes):
        raise ProjectError(f"{w}: assumes must be a list of requirement ids")
    extra = {"include": ("subckt", "model", "type", "pins", "params", "valid_range", "roles")}.get(b.action, ())
    for k in ("subckt", "model", "type", "pins", "params", "valid_range", "roles"):
        if d.get(k) is not None and k not in extra:
            raise ProjectError(f"{w}: {k} does not go with {b.action}")
    if b.action == "open":
        if d["open"] is not True and d["open"] != "true":
            raise ProjectError(f"{w}: open must be true")
    elif b.action == "short":
        s = d["short"]
        if not isinstance(s, list) or not s or any(not isinstance(x, list) or len(x) != 2 or x[0] == x[1] for x in s):
            raise ProjectError(f"{w}: short must be a list of pin pairs")
        b.shorts = [(_pin(x, w), _pin(y, w)) for x, y in s]
    elif b.action == "primitive":
        p = d["primitive"]
        if isinstance(p, str):
            kind, _, val = p.partition(" ")
        else:
            p = need_keys(need_map(p, f"{w}: primitive"), f"{w}: primitive", ("kind", "value"), ("kind", "value"))
            kind, val = p["kind"], p["value"]
        if kind not in PRIMITIVE_UNIT:
            raise ProjectError(f"{w}: primitive must be R, C or L with a value")
        b.kind, b.value = kind, parse(val, f"{w}: primitive value", PRIMITIVE_UNIT[kind])
        if b.value < 0 or (b.value == 0 and kind != "R") or b.value > 1e18 or 0 < b.value < 1e-18:
            raise ProjectError(f"{w}: primitive value out of range")
    else:
        b.include = need_text(d["include"], f"{w}: include")
        if (d.get("subckt") is None) == (d.get("model") is None):
            raise ProjectError(f"{w}: needs either subckt or model")
        if d.get("subckt") is not None:
            b.subckt = need_text(d["subckt"], f"{w}: subckt")
            if d.get("type") is not None:
                raise ProjectError(f"{w}: type does not go with subckt")
        else:
            b.model, b.type = need_text(d["model"], f"{w}: model"), d.get("type")
            if b.type not in PORTS:
                raise ProjectError(f"{w}: type must be D, Q, M or J")
        if not isinstance(d.get("pins"), list) or not d["pins"]:
            raise ProjectError(f"{w}: pins must list the actual pin number for each model port, in port order ('{OPEN}' for an unused port)")
        b.pins = [_pin(x, w) for x in d["pins"]]
        if b.model and len(b.pins) not in PORTS[b.type]:
            raise ProjectError(f"{w}: a {b.type} model has {' or '.join(map(str, PORTS[b.type]))} terminals")
        if not any(k in expect for k in ("expect_value", "expect_field")):
            raise ProjectError(f"{w}: a model needs expect_value or expect_field, since a footprint or a symbol does not identify the part: add "
                               "expect_value (the value the model was written for) or expect_field (the MPN, for example)")
        if not b.source:
            raise ProjectError(f"{w}: source must say where the model comes from")
        for n, v in need_map(d.get("params"), f"{w}: params").items():
            if not isinstance(n, str) or not re.match(r"[A-Za-z_]\w{0,31}\Z", n):
                raise ProjectError(f"{w}: parameter name {n!r}")
            if b.type and n.lower() not in _INSTANCE[b.type]:
                raise ProjectError(f"{w}: {n} is not an instance parameter of a {b.type} model")
            b.params[n.lower()] = parse(v, f"{w}: params {n}")
            if b.type and b.params[n.lower()] <= 0:
                raise ProjectError(f"{w}: instance parameter {n} must be positive")
        _valid_range(b, d.get("valid_range"), w)
        for p, role in need_map(d.get("roles"), f"{w}: roles").items():
            if role not in ROLES:
                raise ProjectError(f"{w}: roles: pin {p} must be one of {', '.join(ROLES)}")
            if b.model:
                raise ProjectError(f"{w}: roles go with a subcircuit; the pins of a {b.type} model are known from its type")
            b.roles[_pin(p, w)] = role
    return b


def _valid_range(b: Binding, raw, w: str) -> None:
    d = need_keys(need_map(raw, f"{w}: valid_range"), f"{w}: valid_range", ("temperature", "voltage"))
    if d.get("temperature") is not None:
        t = need_keys(need_map(d["temperature"], f"{w}: valid_range temperature"), w, ("min", "max"), ("min", "max"))
        b.temperature = (parse(t["min"], w, "degC"), parse(t["max"], w, "degC"))
        if b.temperature[0] > b.temperature[1]:
            raise ProjectError(f"{w}: valid_range temperature: min above max")
    vs = d.get("voltage")
    if vs is not None:
        if not isinstance(vs, list):
            raise ProjectError(f"{w}: valid_range voltage must be a list of {{between: [pin, pin], min, max}}")
        for v in vs:
            v = need_keys(need_map(v, w), f"{w}: valid_range voltage", ("between", "min", "max"), ("between", "min", "max"))
            p = v["between"]
            if not isinstance(p, list) or len(p) != 2:
                raise ProjectError(f"{w}: valid_range voltage: between must be two pins")
            lo, hi = parse(v["min"], w, "V"), parse(v["max"], w, "V")
            if lo > hi:
                raise ProjectError(f"{w}: valid_range voltage: min above max")
            b.voltages.append((_pin(p[0], w), _pin(p[1], w), lo, hi))


def _opt(d, k, w):
    return need_text(d[k], f"{w}: {k}") if d.get(k) is not None else ""


def _pin(v, w: str) -> str:
    if isinstance(v, int) and not isinstance(v, bool):
        v = str(v)
    return need_text(v, f"{w}: pin")


def lookup(table: dict, ref: str, what: str = "binding"):
    """(key, entry) for a reference: an exact entry wins, otherwise exactly one matching pattern. None if there is none."""
    if ref in table:
        return ref, table[ref]
    hits = [k for k in table if isinstance(k, str) and any(c in k for c in "*?[") and fnmatchcase(ref, k)]
    if len(hits) > 1:
        raise LoadError(f"{ref} matches more than one {what}: {', '.join(sorted(hits))}")
    return (hits[0], table[hits[0]]) if hits else None


def part_fields(part) -> dict:
    """field name -> set of the values the netlist component carries for it (a conflict shows as more than one)."""
    out: dict = {}
    for src, kind, text in part.evidence:
        m = re.match(r"netlist comp (?:field|property) (.+)\Z", src, re.S)
        if not m or kind != "text":
            continue
        name = ast.literal_eval(m.group(1))
        out.setdefault(name, set()).add(text[len(name) + 2:])
    return out


def identity_problems(expect: dict, part) -> list:
    """Why the actual part is not the one a binding or component entry was written for (empty list = it is), each naming the key
    that disagrees with the part."""
    bad = []
    v = expect.get("expect_value")
    if v is not None and (part.value is None or not (part.value == v or values_equal(part.value, v))):
        bad.append(f"expect_value {v!r} does not match its value {part.value!r}")
    f = expect.get("expect_footprint")
    if f is not None and not (part.footprint and (part.footprint == f or fnmatchcase(part.footprint, f))):
        bad.append(f"expect_footprint {f!r} does not match its footprint {part.footprint!r}")
    s = expect.get("expect_symbol")
    sym = f"{part.lib or ''}:{part.libpart or ''}"
    if s is not None and not (sym == s or fnmatchcase(sym, s)):
        bad.append(f"expect_symbol {s!r} does not match its symbol {sym!r}")
    fields = part_fields(part)
    for n, want in (expect.get("expect_field") or {}).items():
        got = fields.get(n, set())
        if got != {want}:
            bad.append(f"expect_field {n} {want!r} does not match its field {n}, which is {', '.join(sorted(map(repr, got))) or 'absent'}")
    return bad


@functools.lru_cache(maxsize=64)
def _parsed(data: bytes):
    try:
        return read_model(data), None
    except ModelError as e:
        return None, str(e)


def load_model(project, include: str):
    """(ModelFile, path relative to the project root, sha256). Raises ModelError."""
    if os.path.isabs(include) or "\\" in include or "\0" in include:
        raise ModelError(f"{include}: model files are given relative to the intent file")
    root = os.path.realpath(project.root)
    path = os.path.realpath(project.resolve(include))
    if path != root and os.path.commonpath([root, path]) != root:
        raise ModelError(f"{include}: model files must be inside the project directory")
    if not os.path.isfile(path):
        raise ModelError(f"{include}: no such model file")
    if os.path.getsize(path) > 1_000_000:
        raise ModelError(f"{include}: model file is too large")
    data = read_input(path)
    parsed, err = _parsed(data)
    if err:
        raise ModelError(f"{include}: {err}")
    return parsed, os.path.relpath(path, root).replace(os.sep, "/"), hashlib.sha256(data).hexdigest()
