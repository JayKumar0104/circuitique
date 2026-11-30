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

from .model import LoadError, decode_input, norm_net, read_input, short_repr
from .values import DEC_CTX, format_decimal

MAX_YAML_DEPTH = 32     # maximum container nesting depth (including resolved aliases), well below Python's recursion limit
MAX_YAML_NODES = 100_000   # maximum expanded node count (guards against exponential alias expansion)
_MAX_INT = 10**18 - 1   # 18 decimal digits: rejects absurd / 4301-digit Python integers in parse_spec()
_MAX_FLOAT_EXP = 18
_MIN_FLOAT_MAG = Decimal("1e-18")
_MAX_FLOAT_MAG = Decimal("1e18")
_NONFINITE_FLOAT = re.compile(r"^[+-]?\.(?:inf|Inf|INF|nan|NaN|NAN)\Z")
_SCI_FLOAT = re.compile(r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)[eE]([+-]?[0-9]+)\Z")
_PLAIN_NUM = re.compile(r"^[+-]?(?:[0-9_]+|0[xXoObB][0-9a-fA-F_]+|[0-9_]+\.[0-9_]*|\.[0-9_]+)\Z")
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _check_text(s: str, where: str) -> str:
    if _SURROGATE.search(s):
        raise SpecError(f"{where}: text contains an invalid UTF-16 surrogate code point (U+D800..U+DFFF)")
    return s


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
    symmetric: dict = field(default_factory=dict)   # ref -> bool (only when explicitly stated in spec)

    def pin_net(self) -> dict:
        return {p: n for n, pins in self.nets.items() for p in pins}


class _StrictLoader(yaml.BaseLoader):
    """BaseLoader subclass that keeps scalar values as strings, resolving ONLY explicit null and YAML 1.2 true/false.

    All other scalars (ratios like ``1:10``, leading zeros like ``010``, hex/binary-looking text like ``0x10``,
    YAML 1.1 boolean-looking text like ``yes``/``no``/``on``/``off``, numbers, dates) keep their exact written text
    and are parsed downstream by the value normaliser. Explicit YAML tags, duplicate mapping keys, merge keys
    (``<<``), non-finite YAML float tokens, out-of-range plain scientific notation and oversized unquoted numeric
    literals are rejected with ``SpecError``.
    """

    yaml_implicit_resolvers = {}

    def __init__(self, stream):
        super().__init__(stream)
        self._compose_depth = 0
        self._node_height: dict[int, int] = {}
        self._node_weight: dict[int, int] = {}

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            anchor = event.anchor
            if anchor not in self.anchors:
                return super().compose_node(parent, index)   # PyYAML raises ComposerError for undefined alias
            target = self.anchors[anchor]
            nid = id(target)
            if nid not in self._node_height:
                raise yaml.composer.ComposerError(
                    None, None, f"cyclic YAML alias {anchor!r} is not allowed", event.start_mark)
            if self._compose_depth + self._node_height[nid] > MAX_YAML_DEPTH:
                raise yaml.composer.ComposerError(
                    None, None, f"YAML nesting depth exceeds {MAX_YAML_DEPTH}", event.start_mark)
            return super().compose_node(parent, index)
        tag = getattr(event, "tag", None)
        if tag is not None:
            raise yaml.composer.ComposerError(
                None, None, f"explicit YAML tag {tag!r} is not allowed in specifications", event.start_mark)
        if self._compose_depth >= MAX_YAML_DEPTH:
            raise yaml.composer.ComposerError(
                None, None, f"YAML nesting depth exceeds {MAX_YAML_DEPTH}", event.start_mark)
        self._compose_depth += 1
        try:
            node = super().compose_node(parent, index)
        finally:
            self._compose_depth -= 1
        if isinstance(node, yaml.SequenceNode):
            h = 1 + max((self._node_height[id(c)] for c in node.value), default=0)
            w = 1 + sum(self._node_weight[id(c)] for c in node.value)
        elif isinstance(node, yaml.MappingNode):
            h = 1 + max(
                (max(self._node_height[id(k)], self._node_height[id(v)]) for k, v in node.value),
                default=0,
            )
            w = 1 + sum(self._node_weight[id(k)] + self._node_weight[id(v)] for k, v in node.value)
        else:
            h = 1
            w = 1
        if self._compose_depth + h > MAX_YAML_DEPTH:
            raise yaml.composer.ComposerError(
                None, None, f"YAML nesting depth exceeds {MAX_YAML_DEPTH}", event.start_mark)
        if w > MAX_YAML_NODES:
            raise yaml.composer.ComposerError(
                None, None, f"YAML expanded size exceeds {MAX_YAML_NODES} nodes", event.start_mark)
        self._node_height[id(node)] = h
        self._node_weight[id(node)] = w
        return node

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for knode, _ in node.value:
                if (isinstance(knode, yaml.ScalarNode) and knode.style is None and knode.value == "<<") \
                        or knode.tag == "tag:yaml.org,2002:merge":
                    raise yaml.constructor.ConstructorError(
                        None, None, "YAML merge keys ('<<') are not supported: they can hide duplicate keys", knode.start_mark)
                try:
                    key = self.construct_object(knode, deep=True)
                    hash(key)
                except TypeError:
                    continue   # unhashable keys are reported by the base class
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key {short_repr(key)}", knode.start_mark)
                seen.add(key)
        return super().construct_mapping(node, deep)

    def construct_yaml_null(self, node):
        self.construct_scalar(node)
        return None

    def construct_yaml_bool(self, node):
        return self.construct_scalar(node).lower() == "true"

    def construct_yaml_str(self, node):
        raw = self.construct_scalar(node)
        if _SURROGATE.search(raw):
            raise yaml.constructor.ConstructorError(
                None, None, "string contains an invalid UTF-16 surrogate code point (U+D800..U+DFFF)", node.start_mark)
        if node.style is None:
            if _NONFINITE_FLOAT.match(raw):
                raise yaml.constructor.ConstructorError(
                    None, None, f"non-finite float literal {raw!r} is not allowed; put literal text in quotes", node.start_mark)
            m = _SCI_FLOAT.match(raw)
            if m:
                exp_str = m.group(1)
                if len(raw) > 64 or len(exp_str.lstrip("+-")) > 6 or abs(int(exp_str)) > _MAX_FLOAT_EXP:
                    raise yaml.constructor.ConstructorError(
                        None, None,
                        f"scientific notation literal {raw!r} has an out-of-range exponent (supported: 1e-{_MAX_FLOAT_EXP} .. 1e{_MAX_FLOAT_EXP}); put literal text in quotes",
                        node.start_mark,
                    )
                try:
                    with localcontext(DEC_CTX):
                        val = Decimal(raw)
                except InvalidOperation as e:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"invalid scientific notation literal {raw!r}: {e}", node.start_mark) from e
                if not val.is_finite() or (val != 0 and not (_MIN_FLOAT_MAG <= abs(val) <= _MAX_FLOAT_MAG)):
                    raise yaml.constructor.ConstructorError(
                        None, None,
                        f"scientific notation literal {raw!r} is outside supported magnitude range (1e-{_MAX_FLOAT_EXP} .. 1e{_MAX_FLOAT_EXP}); put literal text in quotes",
                        node.start_mark,
                    )
            elif len(raw) > 64 and _PLAIN_NUM.match(raw):
                raise yaml.constructor.ConstructorError(
                    None, None, f"oversized numeric literal ({len(raw)} characters); put literal text in quotes", node.start_mark)
        return raw


_StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null",
    re.compile(r"^(?:~|null|Null|NULL|)\Z"),
    ["~", "n", "N", ""],
)
_StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)\Z"),
    ["t", "T", "f", "F"],
)
_StrictLoader.add_constructor("tag:yaml.org,2002:null", _StrictLoader.construct_yaml_null)
_StrictLoader.add_constructor("tag:yaml.org,2002:bool", _StrictLoader.construct_yaml_bool)
_StrictLoader.add_constructor("tag:yaml.org,2002:str", _StrictLoader.construct_yaml_str)


def _check_int(v: int, where: str) -> str:
    if v.bit_length() > 60 or abs(v) > _MAX_INT:
        raise SpecError(f"{where}: integer exceeds maximum supported magnitude (18 digits)")
    return str(v)


def _key(k, where):
    """Mapping keys must be text (or a small integer); plain YAML 1.2 true / false / null must be quoted."""
    if isinstance(k, bool) or k is None:
        raise SpecError(f"{where}: key {k!r} was read as a YAML boolean / null; put it in quotes")
    if isinstance(k, str):
        return _check_text(k, where)
    if isinstance(k, int):
        return _check_int(k, where)
    raise SpecError(f"{where}: key must be text, found {type(k).__name__}")


def _check_depth(obj, max_depth: int = MAX_YAML_DEPTH, max_nodes: int = MAX_YAML_NODES) -> None:
    """Iteratively bound container nesting depth, cycles, and node count so parse_spec never recurses unboundedly."""
    stack: list[tuple[object, int, bool]] = [(obj, 1, False)]
    active: set[int] = set()
    visited = 0
    while stack:
        cur, depth, exiting = stack.pop()
        if exiting:
            active.discard(id(cur))
            continue
        if depth > max_depth:
            raise SpecError(f"spec nesting depth exceeds {max_depth}")
        visited += 1
        if visited > max_nodes:
            raise SpecError(f"spec size exceeds {max_nodes} nodes")
        if isinstance(cur, (list, tuple, set, frozenset)):
            cid = id(cur)
            if cid in active:
                raise SpecError("spec contains a cyclic reference")
            active.add(cid)
            stack.append((cur, depth, True))
            for item in cur:
                stack.append((item, depth + 1, False))
        elif isinstance(cur, dict):
            cid = id(cur)
            if cid in active:
                raise SpecError("spec contains a cyclic reference")
            active.add(cid)
            stack.append((cur, depth, True))
            for k, v in cur.items():
                stack.append((v, depth + 1, False))
                stack.append((k, depth + 1, False))


def split_pin(s: str, where: str) -> tuple:
    if not isinstance(s, str) or "." not in s:
        raise SpecError(f"{where}: {short_repr(s)} is not of the form REF.PIN")
    _check_text(s, where)
    ref, _, pin = s.partition(".")
    if not ref or not pin:
        raise SpecError(f"{where}: {short_repr(s)} is not of the form REF.PIN")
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
        return _check_text(v, where)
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
    _check_depth(data)
    if not isinstance(data, dict):
        raise SpecError("spec must be a YAML mapping with a 'nets' section")
    unknown = set(data) - {"parts", "nets", "options"}
    if unknown:
        raise SpecError(f"unknown top-level key(s): {sorted(short_repr(k) for k in unknown)}")
    if not isinstance(data.get("nets"), dict) or not data["nets"]:
        raise SpecError("spec needs a non-empty 'nets' mapping")
    sp = Spec()
    seen: dict = {}
    for name, pins in data["nets"].items():
        name = _key(name, "nets")
        shown = norm_net(name)
        if shown is None:
            raise SpecError(f"net name {short_repr(name)} is empty or begins with 'unconnected-', which means 'no net'")
        if shown in sp.nets:
            raise SpecError(f"net names {short_repr(name)} and {short_repr(shown)} are the same net name once a leading '/' is removed")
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
            raise SpecError(f"part {short_repr(ref)} is listed twice (two keys become the same text)")
        attrs = {} if raw_attrs is None else raw_attrs
        if not isinstance(attrs, dict) or set(attrs) - {"value", "footprint", "polarized", "polarised", "symmetric"}:
            raise SpecError(f"part {ref}: expected a mapping with optional keys value, footprint, polarized, symmetric")
        if "polarized" in attrs and "polarised" in attrs:
            raise SpecError(f"part {ref}: specify only one of 'polarized' or 'polarised'")
        pol_key = "polarized" if "polarized" in attrs else ("polarised" if "polarised" in attrs else None)
        if pol_key is not None and attrs[pol_key] is not None:
            if not isinstance(attrs[pol_key], bool):
                raise SpecError(f"part {ref} {pol_key}: expected true or false, found {short_repr(attrs[pol_key])}")
            sp.polarized[ref] = attrs[pol_key]
        if "symmetric" in attrs and attrs["symmetric"] is not None:
            if not isinstance(attrs["symmetric"], bool):
                raise SpecError(f"part {ref} symmetric: expected true or false, found {short_repr(attrs['symmetric'])}")
            sp.symmetric[ref] = attrs["symmetric"]
        if sp.symmetric.get(ref) is True and sp.polarized.get(ref) is True:
            raise SpecError(f"part {ref}: cannot be both symmetric=true and polarized=true")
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
        raise SpecError(f"options.compare_net_names: expected true or false, found {short_repr(cmp_names)}")
    sp.compare_net_names = cmp_names
    for k in ("ignore_parts", "ignore_pins"):
        v = opts.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise SpecError(f"options.{k}: expected a list of strings")
        for x in v:
            _check_text(x, f"options.{k}")
        setattr(sp, k, tuple(v))
    return sp
