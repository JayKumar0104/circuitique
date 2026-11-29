"""Compare a specification with a netlist (and optionally with the board's pad nets).

All findings are errors: ``check`` either passes (no findings) or fails.

Connectivity is compared as *partitions of pins*, not by net name, so renaming a net is not a difference
unless ``compare_net_names`` is set. See docs/METHODOLOGY.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase

from .model import Board, Design
from .spec import Spec
from .values import values_equal

KINDS = (
    "missing_part", "extra_part", "value_mismatch", "footprint_mismatch",
    "missing_pin", "extra_pin", "moved_pin", "merged_nets", "split_net", "net_name_mismatch",
    "pad_net_mismatch", "pad_missing", "board_missing_part", "board_extra_part", "board_footprint_mismatch",
)


@dataclass
class Finding:
    kind: str
    message: str
    items: list = field(default_factory=list)   # the refs / pins / nets involved, as strings

    def to_dict(self):
        return asdict(self)


def _pin_s(p):
    return f"{p[0]}.{p[1]}"


def _ignored(globs, s):
    return any(fnmatchcase(s, g) for g in globs)


def _exempt(spec, ref):
    """``ignore_parts`` exempts a part from the board comparison, except a part the spec itself names."""
    return ref not in spec.parts and _ignored(spec.ignore_parts, ref)


def _fp_equal(spec_fp: str, actual_fp: str) -> bool:
    if spec_fp == actual_fp:
        return True
    if ":" not in spec_fp and ":" in actual_fp:
        return actual_fp.split(":", 1)[1] == spec_fp
    return False


def check_design(spec: Spec, design: Design, compare_net_names: bool | None = None) -> list:
    """Spec versus netlist. Returns a list of Findings (empty = pass)."""
    cmp_names = spec.compare_net_names if compare_net_names is None else compare_net_names
    out: list = []

    # ---- parts
    dparts = {r: p for r, p in design.parts.items() if not _ignored(spec.ignore_parts, r)}
    missing = sorted(r for r in spec.parts if r not in design.parts)
    extra = sorted(r for r in dparts if r not in spec.parts)
    for r in missing:
        out.append(Finding("missing_part", f"part {r} is in the spec but not in the netlist", [r]))
    for r in extra:
        out.append(Finding("extra_part", f"part {r} is in the netlist but not in the spec", [r]))
    for r, sp in sorted(spec.parts.items()):
        dp = design.parts.get(r)
        if dp is None:
            continue
        if sp["value"] is not None and not values_equal(sp["value"], dp.value or ""):
            out.append(Finding("value_mismatch", f"{r} value: spec {sp['value']!r}, netlist {dp.value!r}", [r]))
        if sp["footprint"] is not None and not _fp_equal(sp["footprint"], dp.footprint or ""):
            out.append(Finding("footprint_mismatch", f"{r} footprint: spec {sp['footprint']!r}, netlist {dp.footprint!r}", [r]))

    # ---- pins. Pins of missing / extra / ignored parts are left out of the comparison.
    common_refs = set(spec.parts) & set(design.parts)
    conn_pins = design.connected_pins()
    spec_pin = {p: n for p, n in spec.pin_net().items() if p[0] in common_refs and not _ignored(spec.ignore_pins, _pin_s(p))}
    act_pin = {p: n for p, n in conn_pins.items()
               if p[0] in common_refs and not _ignored(spec.ignore_pins, _pin_s(p))}
    raw_name = {}   # normalised net name -> a raw name for messages
    for p, nn in conn_pins.items():
        raw_name.setdefault(nn, design.pins[p])

    for p in sorted(spec_pin):
        if p not in act_pin:
            out.append(Finding("missing_pin", f"{_pin_s(p)} should be on net {spec_pin[p]} but is not connected", [_pin_s(p)]))
    for p in sorted(act_pin):
        if p not in spec_pin:
            out.append(Finding("extra_pin", f"{_pin_s(p)} is on net {act_pin[p]} but the spec lists no connection for it", [_pin_s(p)]))

    common = sorted(set(spec_pin) & set(act_pin))
    groups: dict = {}      # actual net -> spec net -> set(pins)
    spec_count: dict = {}  # spec net -> number of its pins that are compared (parts present, not ignored)
    for n in spec_pin.values():
        spec_count[n] = spec_count.get(n, 0) + 1
    for p in common:
        groups.setdefault(act_pin[p], {}).setdefault(spec_pin[p], set()).add(p)

    def dominant(anet):
        g = groups[anet]
        return sorted(g, key=lambda s: (-len(g[s]), s != anet, s))[0]

    # merged nets and moved pins
    for anet in sorted(groups):
        g = groups[anet]
        if len(g) < 2:
            continue
        own = dominant(anet)
        merged, moved = [], []
        for s in sorted(g):
            if s == own:
                continue
            if len(g[s]) == spec_count[s]:   # the whole spec net, even a single pin, joined another net
                merged.append(s)
            else:
                moved.extend((p, s) for p in sorted(g[s]))
        if merged:
            nets = sorted([own] + merged)
            out.append(Finding("merged_nets", f"spec nets {', '.join(nets)} are one net in the netlist ({raw_name.get(anet, anet)})", nets))
        for p, s in moved:
            out.append(Finding("moved_pin", f"{_pin_s(p)} should be on net {s} but is on {raw_name.get(anet, anet)} (with {own} pins)", [_pin_s(p)]))

    # split nets
    where: dict = {}   # spec net -> actual net -> pins
    for anet, g in groups.items():
        for s, pins in g.items():
            where.setdefault(s, {})[anet] = pins
    for s in sorted(where):
        w = where[s]
        if len(w) < 2:
            continue
        main = sorted(w, key=lambda a: (-len(w[a]), a != s, a))[0]
        pieces = [a for a in sorted(w) if a != main and dominant(a) == s]
        if pieces:
            desc = "; ".join(f"{raw_name.get(a, a)}: {', '.join(_pin_s(p) for p in sorted(w[a]))}" for a in [main] + pieces)
            out.append(Finding("split_net", f"spec net {s} is split over {len(pieces) + 1} netlist nets ({desc})",
                               [_pin_s(p) for a in pieces for p in sorted(w[a])]))

    # optional net-name comparison
    if cmp_names:
        for s in sorted(where):
            w = where[s]
            main = sorted(w, key=lambda a: (-len(w[a]), a != s, a))[0]
            if dominant(main) == s and main != s:
                out.append(Finding("net_name_mismatch", f"spec net {s} is called {raw_name.get(main, main)} in the netlist", [s, main]))
    return out


def check_board(spec: Spec, design: Design, board: Board) -> list:
    """Netlist versus board: every numbered pad's net, plus parts and footprints.

    Stated exemptions: a part matched by ``ignore_parts`` and not named in the spec is skipped; a netlist part with an
    empty footprint field has no board footprint comparison; a board-only footprint is reported only if some pad
    carries a net (mounting holes and fiducials have none); pads without a number are skipped.
    """
    out: list = []
    for r in sorted(design.parts):
        if _exempt(spec, r):
            continue
        if r not in board.footprints:
            out.append(Finding("board_missing_part", f"part {r} is in the netlist but has no footprint on the board", [r]))
    for r in sorted(board.footprints):
        if r in design.parts or _exempt(spec, r):
            continue
        if any(n is not None for (rr, _), nets in board.pads.items() if rr == r for n in nets):
            out.append(Finding("board_extra_part", f"footprint {r} on the board has connected pads but is not in the netlist", [r]))
    for r, dp in sorted(design.parts.items()):
        bf = board.footprints.get(r)
        if bf is not None and dp.footprint and bf != dp.footprint and not _exempt(spec, r):
            out.append(Finding("board_footprint_mismatch", f"{r} footprint: netlist {dp.footprint!r}, board {bf!r}", [r]))
    design_shared = design.shared_unconnected_nets()
    board_shared = board.shared_unconnected_nets()
    for (r, num), nets in sorted(board.pads.items()):
        if r not in design.parts or _exempt(spec, r) or _ignored(spec.ignore_pins, f"{r}.{num}"):
            continue
        want = design.effective_net(design.pins.get((r, num)), _shared=design_shared)
        for n in nets:
            have = board.effective_net(n, _shared=board_shared)
            if have != want:
                out.append(Finding("pad_net_mismatch", f"pad {r}.{num}: netlist net {want or '(unconnected)'}, board net {have or '(none)'}", [f"{r}.{num}"]))
                break
    for (r, num), n in sorted(design.pins.items()):
        eff = design.effective_net(n, _shared=design_shared)
        if r in board.footprints and (r, num) not in board.pads and eff is not None \
                and not _exempt(spec, r) and not _ignored(spec.ignore_pins, f"{r}.{num}"):
            out.append(Finding("pad_missing", f"pin {r}.{num} is on net {eff} in the netlist but the footprint has no such pad", [f"{r}.{num}"]))
    return out


def run_checks(spec: Spec, design: Design, board: Board | None = None, compare_net_names: bool | None = None) -> list:
    findings = check_design(spec, design, compare_net_names)
    if board is not None:
        findings += check_board(spec, design, board)
    return findings
