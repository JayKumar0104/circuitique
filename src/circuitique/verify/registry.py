"""The known engines. A plain list: adding one means adding a line here."""
from __future__ import annotations

from importlib import import_module

_ENGINES = (
    ("structural", "StructuralEngine"),
    ("kicad", "KicadEngine"),
    ("ngspice", "NgspiceEngine"),
    ("manufacturing", "ManufacturingEngine"),
    ("statistics", "StatisticsEngine"),
)


def all_engines() -> list:
    out = []
    for mod, cls in _ENGINES:
        try:
            m = import_module(f".engines.{mod}", __package__)
        except ModuleNotFoundError as e:
            if e.name != f"{__package__}.engines.{mod}":
                raise
            continue
        out.append(getattr(m, cls)())
    return out


def engines_by_kind(engines) -> dict:
    """requirement kind -> engine; two engines claiming one kind is a programming error."""
    table: dict = {}
    for e in engines:
        for k in e.kinds:
            if k in table:
                raise RuntimeError(f"requirement kind {k} is claimed by both {table[k].name} and {e.name}")
            table[k] = e
    return table
