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

import yaml

from .model import LoadError, norm_net


class SpecError(LoadError):
    """The specification file is malformed."""


@dataclass
class Spec:
    parts: dict = field(default_factory=dict)       # ref -> {"value": str|None, "footprint": str|None}
    nets: dict = field(default_factory=dict)        # name -> list[(ref, pin)] (order as written)
    compare_net_names: bool = False
    ignore_parts: tuple = ()
    ignore_pins: tuple = ()

    def pin_net(self) -> dict:
        return {p: n for n, pins in self.nets.items() for p in pins}


def _key(k, where):
    """Mapping keys must be text; YAML 1.1 turns bare yes / no / on / off / y / n into booleans."""
    if isinstance(k, bool) or k is None:
        raise SpecError(f"{where}: key {k!r} was read as a YAML boolean / null; put it in quotes")
    return str(k)


def split_pin(s: str, where: str) -> tuple:
    if not isinstance(s, str) or "." not in s:
        raise SpecError(f"{where}: {s!r} is not of the form REF.PIN")
    ref, _, pin = s.partition(".")
    if not ref or not pin:
        raise SpecError(f"{where}: {s!r} is not of the form REF.PIN")
    return ref, pin


def load_spec(path: str) -> Spec:
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except (OSError, UnicodeDecodeError) as e:
        raise SpecError(f"cannot read spec {path}: {e}") from e
    except yaml.YAMLError as e:
        raise SpecError(f"spec {path}: invalid YAML: {e}") from e
    return parse_spec(data)


def _as_str_or_none(v, where):
    if v is None:
        return None
    if isinstance(v, (str, int, float)):
        return str(v)
    raise SpecError(f"{where}: expected a string")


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
            ref, pin = split_pin(s if isinstance(s, str) else str(s), f"net {name}")
            if (ref, pin) in seen:
                raise SpecError(f"pin {ref}.{pin} listed in net {name} and in net {seen[(ref, pin)]}")
            seen[(ref, pin)] = name
            lst.append((ref, pin))
        sp.nets[name] = lst
    parts = data.get("parts") or {}
    if not isinstance(parts, dict):
        raise SpecError("'parts' must be a mapping REF -> {value, footprint}")
    for ref, attrs in parts.items():
        ref = _key(ref, "parts")
        attrs = attrs or {}
        if not isinstance(attrs, dict) or set(attrs) - {"value", "footprint"}:
            raise SpecError(f"part {ref}: expected a mapping with optional keys value, footprint")
        sp.parts[ref] = {"value": _as_str_or_none(attrs.get("value"), f"part {ref} value"),
                         "footprint": _as_str_or_none(attrs.get("footprint"), f"part {ref} footprint")}
    for ref, _pin in seen:
        sp.parts.setdefault(ref, {"value": None, "footprint": None})
    opts = data.get("options") or {}
    if not isinstance(opts, dict) or set(opts) - {"compare_net_names", "ignore_parts", "ignore_pins"}:
        raise SpecError("options: allowed keys are compare_net_names, ignore_parts, ignore_pins")
    sp.compare_net_names = bool(opts.get("compare_net_names", False))
    for k in ("ignore_parts", "ignore_pins"):
        v = opts.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise SpecError(f"options.{k}: expected a list of strings")
        setattr(sp, k, tuple(v))
    return sp
