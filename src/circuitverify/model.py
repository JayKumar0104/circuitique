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


def short_repr(obj, max_len: int = 80) -> str:
    """Safe, non-recursive bounded representation of an untrusted value for error messages."""
    if obj is None or isinstance(obj, bool):
        return repr(obj)
    if isinstance(obj, int):
        if obj.bit_length() > 256:
            return "<oversized int>"
        s = repr(obj)
    elif isinstance(obj, float):
        s = repr(obj)
    elif isinstance(obj, str):
        s = repr(obj if len(obj) <= max_len else obj[:max_len] + "...")
    elif isinstance(obj, list):
        return f"<list of length {len(obj)}>"
    elif isinstance(obj, dict):
        return f"<mapping of length {len(obj)}>"
    elif isinstance(obj, tuple):
        return f"<tuple of length {len(obj)}>"
    elif isinstance(obj, (set, frozenset)):
        return f"<{type(obj).__name__} of length {len(obj)}>"
    else:
        return f"<{type(obj).__name__}>"
    return s if len(s) <= max_len else s[: max_len - 3] + "..."


def strip_net(name: str | None) -> str | None:
    """Strip leading '/' characters from a KiCad net name; empty and slash-only names map to None."""
    if name is None:
        return None
    stripped = name.lstrip("/")
    return stripped if stripped else None


def norm_net(name: str | None) -> str | None:
    """Normalise a KiCad net name: strip leading '/' characters that KiCad adds for the root sheet.

    Unconnected-pin nets ("unconnected-(U1-NC-Pad4)"), empty names and slash-only names map to None.
    Idempotent: ``norm_net(norm_net(x)) == norm_net(x)``.
    """
    stripped = strip_net(name)
    if stripped is None or stripped.startswith("unconnected-"):
        return None
    return stripped


# Metadata kinds by (case-insensitive) KiCad field / property name. Any other name is free text ("text"), kept as
# "NAME: VALUE" so a user field such as "Polarity" is visible to the polarity veto. Names that describe the sheet a
# symbol sits on, not the part, carry no part evidence and are not collected.
METADATA_KINDS = {
    "description": "description", "ki_description": "description", "ki_keywords": "keywords",
    "ki_fp_filters": "fp_filters", "footprint": "footprint", "value": "value", "datasheet": "datasheet",
    "reference": "reference",
}
NOT_PART_METADATA = frozenset({"sheetname", "sheetfile"})


def metadata_entry(source: str, name: str, value: str | None):
    """One collected metadata copy ``(source, kind, text)`` for field / property ``name``, or None (empty value, or a
    sheet-level name)."""
    if not value:
        return None
    key = name.lower()
    if key in NOT_PART_METADATA:
        return None
    kind = METADATA_KINDS.get(key, "text")
    return (f"{source} {name!r}", kind, value if kind != "text" else f"{name}: {value}")


@dataclass
class LibPin:
    num: str
    name: str = ""
    pin_type: str = ""


@dataclass
class LibPart:
    lib: str
    part: str
    description: str | None = None
    pins: tuple = ()   # tuple[LibPin, ...]
    # Every metadata copy of the libpart record, as (source, kind, text) (see ``metadata_entry``); used only by the
    # equivalence assessment, which collects ALL copies uniformly. Read-only metadata, never mutated, so it is left out
    # of model equality (a mutant never changes it).
    evidence: tuple = field(default=(), compare=False)


@dataclass
class Part:
    ref: str
    value: str | None = None
    footprint: str | None = None
    description: str | None = None
    libpart: str | None = None
    lib: str | None = None
    keywords: str | None = None   # symbol keywords (netlist ki_keywords property); used only to defeat equivalence
    # Every metadata copy of the comp record other than (value) / (footprint), as (source, kind, text) (see
    # ``metadata_entry``): direct description and datasheet, libsource description, every field and property.
    # Read-only (no mutant changes it) and left out of model equality.
    evidence: tuple = field(default=(), compare=False)


@dataclass
class Design:
    """Parts plus the net of every netlist node. ``pins`` maps (ref, pin) to the RAW net name."""

    parts: dict = field(default_factory=dict)      # ref -> Part
    pins: dict = field(default_factory=dict)       # (ref, pin) -> raw net name
    tool: str | None = None
    libparts: dict = field(default_factory=dict)   # (lib, part) -> LibPart
    libraries: dict = field(default_factory=dict)  # logical library name -> uri
    # (ref, pin) -> tuple of the distinct (pinfunction, pintype) pairs of every node occurrence, in file order
    # (missing fields are ""); more than one pair means the netlist defines the pin ambiguously.
    pin_meta: dict = field(default_factory=dict)

    def shared_unconnected_nets(self) -> frozenset[str]:
        """Stripped ``unconnected-*`` net names shared by two or more distinct (ref, pin) terminals."""
        counts: dict[str, int] = {}
        for raw in self.pins.values():
            s = strip_net(raw)
            if s is not None and s.startswith("unconnected-"):
                counts[s] = counts.get(s, 0) + 1
        return frozenset(s for s, c in counts.items() if c >= 2)

    def effective_net(self, raw: str | None, *, _shared: frozenset[str] | None = None) -> str | None:
        """Normalised net name in this design: a reserved ``unconnected-*`` net is a real net if shared."""
        s = strip_net(raw)
        if s is None:
            return None
        if s.startswith("unconnected-"):
            shared = self.shared_unconnected_nets() if _shared is None else _shared
            return s if s in shared else None
        return s

    def connected_pins(self) -> dict:
        """(ref, pin) -> normalised net name, for pins that are on a real net (including shared unconnected-* nets)."""
        shared = self.shared_unconnected_nets()
        out = {}
        for p, n in self.pins.items():
            nn = self.effective_net(n, _shared=shared)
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
    descriptions: dict = field(default_factory=dict) # ref -> board Description property text (when present)
    descr: dict = field(default_factory=dict)        # ref -> board footprint (descr ...) text (when present)
    tags: dict = field(default_factory=dict)         # ref -> board footprint (tags ...) text (when present)
    # (ref, pad number) -> list of (pinfunction, pintype), one per physical pad, parallel to ``pads`` ("" = absent)
    pad_meta: dict = field(default_factory=dict)
    # ref -> tuple of every metadata copy of the footprint record other than its name, as (source, kind, text) (see
    # ``metadata_entry``): every property except Reference, fp_text value / user, descr, tags. Read-only metadata,
    # left out of model equality.
    evidence: dict = field(default_factory=dict, compare=False)

    def shared_unconnected_nets(self) -> frozenset[str]:
        """Stripped ``unconnected-*`` net names shared by two or more distinct (ref, pad) terminals."""
        terms: dict[str, set] = {}
        for k, nets in self.pads.items():
            for raw in nets:
                s = strip_net(raw)
                if s is not None and s.startswith("unconnected-"):
                    terms.setdefault(s, set()).add(k)
        return frozenset(s for s, ks in terms.items() if len(ks) >= 2)

    def effective_net(self, raw: str | None, *, _shared: frozenset[str] | None = None) -> str | None:
        """Normalised net name on this board: a reserved ``unconnected-*`` net is a real net if shared."""
        s = strip_net(raw)
        if s is None:
            return None
        if s.startswith("unconnected-"):
            shared = self.shared_unconnected_nets() if _shared is None else _shared
            return s if s in shared else None
        return s

    def clone(self) -> "Board":
        return copy.deepcopy(self)
