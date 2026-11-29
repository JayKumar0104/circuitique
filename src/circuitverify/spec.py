"""Load the independently written YAML specification.

Format::

    parts:                      # optional; every part named here must exist in the design
      R1: {value: 10k, footprint: "Resistor_SMD:R_0603_1608Metric"}   # value / footprint optional
      J1: {}
    nets:                       # required; net name -> list of "REF.PIN"
      GND: [J1.2, R1.2]
    options:                    # optional
      compare_net_names: false  # also require the design's net names to equal the spec's
      ignore_parts: ["FID*", "H*"]   # fnmatch globs: parts that may exist in the design / board without being in the spec
      ignore_pins: []                # fnmatch globs over "REF.PIN": excluded from every comparison

Every pin of a listed part that is not listed in a net is expected to be unconnected.
Parts that appear only in ``nets`` are expected parts too.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
import math
import re

import yaml

from .model import LoadError, decode_input, norm_net, read_input
from .values import DEC_CTX, format_decimal

_MAX_INT = 10**18 - 1   # 18 decimal digits: rejects absurd / 4301-digit YAML numerals before int()/str()
_MAX_FLOAT_EXP = 18
_MIN_FLOAT_MAG = Decimal("1e-18")
_MAX_FLOAT_MAG = Decimal("1e18")
_DECIMAL_FLOAT = re.compile(r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)(?:[eE]([+-]?[0-9]+))?\Z")


class SpecError(LoadError):
    """The specification file is malformed."""


@dataclass
class Spec:
    parts: dict = field(default_factory=dict)       # ref -> {"value": str|None, "footprint": str|None}
    nets: dict = field(default_factory=dict)        # name -> list[(ref, pin)] (order as written)
    compare_net_names: bool = False
    ignore_parts: tuple = ()
    ignore_pins: tuple = ()
    polarized: dict = field(default_factory=dict)   # ref -> bool (only when explicitly stated in spec)

    def pin_net(self) -> dict:
        return {p: n for n, pins in self.nets.items() for p in pins}


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects explicit tags, duplicate mapping keys, merge keys, oversized numerals and non-finite floats."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        tag = getattr(event, "tag", None)
        if tag is not None:
            raise yaml.composer.ComposerError(
                None, None, f"explicit YAML tag {tag!r} is not allowed in specifications", event.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for knode, _ in node.value:
                if knode.tag == "tag:yaml.org,2002:merge":
                    raise yaml.constructor.ConstructorError(
                        None, None, "YAML merge keys ('<<') are not supported: they can hide duplicate keys", knode.start_mark)
                try:
                    key = self.construct_object(knode, deep=True)
                    hash(key)
                except TypeError:
                    continue   # unhashable keys are reported by the base class
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key {key!r}", knode.start_mark)
                seen.add(key)
        return super().construct_mapping(node, deep)

    def construct_yaml_int(self, node):
        raw = self.construct_scalar(node).replace("_", "")
        if not raw:
            raise yaml.constructor.ConstructorError(
                None, None, "empty integer literal", node.start_mark)
        if len(raw) > 64:
            raise yaml.constructor.ConstructorError(
                None, None, f"oversized integer literal ({len(raw)} characters); put non-numeric text in quotes", node.start_mark)
        try:
            val = super().construct_yaml_int(node)
        except (ValueError, IndexError) as e:
            raise yaml.constructor.ConstructorError(None, None, f"invalid integer literal: {e}", node.start_mark) from e
        if not isinstance(val, int) or val.bit_length() > 60 or abs(val) > _MAX_INT:
            raise yaml.constructor.ConstructorError(
                None, None, "integer literal exceeds maximum supported magnitude (18 digits); put text in quotes", node.start_mark)
        return val

    def construct_yaml_float(self, node):
        raw = self.construct_scalar(node).replace("_", "")
        if len(raw) > 64:
            raise yaml.constructor.ConstructorError(
                None, None, f"oversized float literal ({len(raw)} characters)", node.start_mark)
        m = _DECIMAL_FLOAT.match(raw)
        if not m:
            raise yaml.constructor.ConstructorError(
                None, None, f"unsupported or non-finite float literal {raw!r}; put non-decimal text in quotes", node.start_mark)
        exp_str = m.group(1)
        if exp_str is not None and (len(exp_str.lstrip("+-")) > 6 or abs(int(exp_str)) > _MAX_FLOAT_EXP):
            raise yaml.constructor.ConstructorError(
                None, None,
                f"float literal {raw!r} has an out-of-range exponent (supported: 1e-{_MAX_FLOAT_EXP} .. 1e{_MAX_FLOAT_EXP})",
                node.start_mark,
            )
        try:
            with localcontext(DEC_CTX):
                val = Decimal(raw)
        except InvalidOperation as e:
            raise yaml.constructor.ConstructorError(
                None, None, f"invalid float literal {raw!r}: {e}", node.start_mark) from e
        if not val.is_finite():
            raise yaml.constructor.ConstructorError(
                None, None, f"non-finite float literal {raw!r} is not allowed", node.start_mark)
        if val != 0 and not (_MIN_FLOAT_MAG <= abs(val) <= _MAX_FLOAT_MAG):
            raise yaml.constructor.ConstructorError(
                None, None,
                f"float literal {raw!r} is outside supported magnitude range (1e-{_MAX_FLOAT_EXP} .. 1e{_MAX_FLOAT_EXP})",
                node.start_mark,
            )
        return val


_StrictLoader.add_constructor("tag:yaml.org,2002:int", _StrictLoader.construct_yaml_int)
_StrictLoader.add_constructor("tag:yaml.org,2002:float", _StrictLoader.construct_yaml_float)


def _check_int(v: int, where: str) -> str:
    if v.bit_length() > 60 or abs(v) > _MAX_INT:
        raise SpecError(f"{where}: integer exceeds maximum supported magnitude (18 digits)")
    return str(v)


def _key(k, where):
    """Mapping keys must be text (or a small integer); YAML 1.1 turns bare yes / no / on / off / y / n into booleans."""
    if isinstance(k, bool) or k is None:
        raise SpecError(f"{where}: key {k!r} was read as a YAML boolean / null; put it in quotes")
    if isinstance(k, str):
        return k
    if isinstance(k, int):
        return _check_int(k, where)
    raise SpecError(f"{where}: key must be text, found {type(k).__name__}")


def split_pin(s: str, where: str) -> tuple:
    if not isinstance(s, str) or "." not in s:
        raise SpecError(f"{where}: {s!r} is not of the form REF.PIN")
    ref, _, pin = s.partition(".")
    if not ref or not pin:
        raise SpecError(f"{where}: {s!r} is not of the form REF.PIN")
    return ref, pin


def load_spec(path: str, data: bytes | None = None) -> Spec:
    """Load a specification file. ``data`` are the bytes already read from ``path`` (so they can also be hashed)."""
    text = decode_input(read_input(path, SpecError) if data is None else data, path, "spec", SpecError)
    try:
        loaded = yaml.load(text, Loader=_StrictLoader)
    except (yaml.YAMLError, ValueError, RecursionError) as e:
        raise SpecError(f"spec {path}: invalid YAML: {e}") from e
    return parse_spec(loaded)


def _as_str_or_none(v, where, numbers=True):
    if v is None:
        return None
    if not numbers and not isinstance(v, str):
        raise SpecError(f"{where}: expected text")
    if isinstance(v, bool):
        raise SpecError(f"{where}: expected text (or a plain number for a value)")
    if isinstance(v, str):
        return v
    if isinstance(v, int):
        return _check_int(v, where)
    if isinstance(v, Decimal):
        if not v.is_finite():
            raise SpecError(f"{where}: non-finite number {v!r} is not allowed")
        if v != 0 and not (_MIN_FLOAT_MAG <= abs(v) <= _MAX_FLOAT_MAG):
            raise SpecError(f"{where}: number {v!r} is outside supported magnitude range")
        return format_decimal(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise SpecError(f"{where}: non-finite number {v!r} is not allowed")
        if v != 0.0 and not (1e-18 <= abs(v) <= 1e18):
            raise SpecError(f"{where}: number {v!r} is outside supported magnitude range")
        return str(v)
    raise SpecError(f"{where}: expected text (or a plain number for a value)")


def parse_spec(data) -> Spec:
    if not isinstance(data, dict):
        raise SpecError("spec must be a YAML mapping with a 'nets' section")
    unknown = set(data) - {"parts", "nets", "options"}
    if unknown:
        raise SpecError(f"unknown top-level key(s): {sorted(map(str, unknown))}")
    if not isinstance(data.get("nets"), dict) or not data["nets"]:
        raise SpecError("spec needs a non-empty 'nets' mapping")
    sp = Spec()
    seen: dict = {}
    for name, pins in data["nets"].items():
        name = _key(name, "nets")
        shown = norm_net(name)
        if shown is None:
            raise SpecError(f"net name {name!r} is empty or begins with 'unconnected-', which means 'no net'")
        if shown in sp.nets:
            raise SpecError(f"net names {name!r} and {shown!r} are the same net name once a leading '/' is removed")
        name = shown   # normalised exactly like the netlist's names
        if not isinstance(pins, list) or not pins:
            raise SpecError(f"net {name}: expected a non-empty list of REF.PIN")
        lst = []
        for s in pins:
            ref, pin = split_pin(s, f"net {name}")
            if (ref, pin) in seen:
                raise SpecError(f"pin {ref}.{pin} listed in net {name} and in net {seen[(ref, pin)]}")
            seen[(ref, pin)] = name
            lst.append((ref, pin))
        sp.nets[name] = lst
    raw_parts = data.get("parts")
    parts = {} if raw_parts is None else raw_parts
    if not isinstance(parts, dict):
        raise SpecError("'parts' must be a mapping REF -> {value, footprint}")
    for ref, raw_attrs in parts.items():
        ref = _key(ref, "parts")
        if ref == "":
            raise SpecError("parts: empty component reference")
        if ref in sp.parts:
            raise SpecError(f"part {ref!r} is listed twice (two keys become the same text)")
        attrs = {} if raw_attrs is None else raw_attrs
        if not isinstance(attrs, dict) or set(attrs) - {"value", "footprint", "polarized", "polarised"}:
            raise SpecError(f"part {ref}: expected a mapping with optional keys value, footprint, polarized")
        if "polarized" in attrs and "polarised" in attrs:
            raise SpecError(f"part {ref}: specify only one of 'polarized' or 'polarised'")
        pol_key = "polarized" if "polarized" in attrs else ("polarised" if "polarised" in attrs else None)
        if pol_key is not None and attrs[pol_key] is not None:
            if not isinstance(attrs[pol_key], bool):
                raise SpecError(f"part {ref} {pol_key}: expected true or false, found {attrs[pol_key]!r}")
            sp.polarized[ref] = attrs[pol_key]
        sp.parts[ref] = {"value": _as_str_or_none(attrs.get("value"), f"part {ref} value"),
                         "footprint": _as_str_or_none(attrs.get("footprint"), f"part {ref} footprint", numbers=False)}
    for ref, _pin in seen:
        sp.parts.setdefault(ref, {"value": None, "footprint": None})
    raw_opts = data.get("options")
    opts = {} if raw_opts is None else raw_opts
    if not isinstance(opts, dict) or set(opts) - {"compare_net_names", "ignore_parts", "ignore_pins"}:
        raise SpecError("options: allowed keys are compare_net_names, ignore_parts, ignore_pins")
    cmp_names = opts.get("compare_net_names", False)
    if not isinstance(cmp_names, bool):
        raise SpecError(f"options.compare_net_names: expected true or false, found {cmp_names!r}")
    sp.compare_net_names = cmp_names
    for k in ("ignore_parts", "ignore_pins"):
        v = opts.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise SpecError(f"options.{k}: expected a list of strings")
        setattr(sp, k, tuple(v))
    return sp
