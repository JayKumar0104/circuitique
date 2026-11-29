"""In-memory connectivity model shared by the netlist loader, the checks and the mutation engine."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

Pin = tuple  # (ref, pin_number_as_string)


class LoadError(ValueError):
    """Raised when an input file cannot be read or does not have the expected structure."""


def read_input(path: str, error=LoadError) -> bytes:
    """Read an input file once, as bytes. Everything derived from a file (parse, hash) must come from these bytes."""
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as e:
        raise error(f"cannot read {path}: {e}") from e


def decode_input(data: bytes, path: str, what: str, error=LoadError) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise error(f"cannot read {what} {path}: {e}") from e


def norm_net(name: str | None) -> str | None:
    """Normalise a KiCad net name: strip leading '/' characters that KiCad adds for the root sheet.

    Unconnected-pin nets ("unconnected-(U1-NC-Pad4)"), empty names and slash-only names map to None.
    Idempotent: ``norm_net(norm_net(x)) == norm_net(x)``.
    """
    if name is None:
        return None
    stripped = name.lstrip("/")
    if stripped == "" or stripped.startswith("unconnected-"):
        return None
    return stripped


@dataclass
class Part:
    ref: str
    value: str | None = None
    footprint: str | None = None
    description: str | None = None
    libpart: str | None = None


@dataclass
class Design:
    """Parts plus the net of every netlist node. ``pins`` maps (ref, pin) to the RAW net name."""

    parts: dict = field(default_factory=dict)   # ref -> Part
    pins: dict = field(default_factory=dict)    # (ref, pin) -> raw net name
    tool: str | None = None

    def connected_pins(self) -> dict:
        """(ref, pin) -> normalised net name, only for pins that are on a real net."""
        out = {}
        for p, n in self.pins.items():
            nn = norm_net(n)
            if nn is not None:
                out[p] = nn
        return out

    def nets(self) -> dict:
        """normalised net name -> frozenset of (ref, pin), real nets only."""
        d: dict = {}
        for p, n in self.connected_pins().items():
            d.setdefault(n, set()).add(p)
        return {k: frozenset(v) for k, v in d.items()}

    def clone(self) -> "Design":
        return copy.deepcopy(self)


@dataclass
class Board:
    """Footprints and pad nets read from a .kicad_pcb."""

    footprints: dict = field(default_factory=dict)  # ref -> footprint id (library:name)
    pads: dict = field(default_factory=dict)        # (ref, pad number) -> list of raw net names (None = no net)
    version: str | None = None
    values: dict = field(default_factory=dict)       # ref -> board Value text (when present)
    descriptions: dict = field(default_factory=dict) # ref -> board Description text (when present)

    def clone(self) -> "Board":
        return copy.deepcopy(self)
