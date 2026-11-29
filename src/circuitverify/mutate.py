"""Deterministic single-fault mutants of a netlist (and of a board's pad nets) and the mutation score.

Each mutant applies exactly one fault to an in-memory copy of the design. The same checks that ``check`` runs
are then run on the mutant; a mutant is *detected* when the check reports at least one finding. The unmutated
baseline must pass first. The score applies only to the operator set defined here (see OPERATORS) and to the
specification in use; it is not a probability of detecting real-world defects.

Netlist operators are judged with the specification-versus-netlist check. Board operators change the board and
are judged with the netlist-versus-board pad parity check (plus the specification check on the unmutated
netlist). A netlist mutant is NOT additionally compared with the unmutated board: that would make every
netlist mutant trivially "detected" by parity.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
import hashlib
import re
from dataclasses import dataclass
from typing import Callable

from .check import check_board, check_design
from .model import Board, Design, Part, strip_net
from .spec import Spec
from .values import mutate_quantity, values_equal

NETLIST_OPERATORS = (
    "pin_swap", "pin_moved", "pin_open", "nets_merged", "net_split",
    "value_changed", "footprint_changed", "part_removed", "part_added",
)
BOARD_OPERATORS = ("pad_net_changed", "pad_net_cleared", "pad_swap", "board_footprint_removed", "pad_removed")
OPERATORS = NETLIST_OPERATORS + BOARD_OPERATORS


@dataclass
class Mutant:
    id: str
    operator: str
    description: str
    design: Design | None = None   # mutated netlist model (netlist operators)
    board: Board | None = None     # mutated board model (board operators)
    classification: str = "genuine"   # genuine | equivalent | invalid  (see classify_mutant)
    reason: str = ""


class Rng:
    """Deterministic generator whose sequence is fixed by this code, not by the Python version: the stream is
    SHA-256("circuitverify:<seed>:<counter>"); a value in [0, n) is drawn by rejection sampling from 256-bit words.
    (The standard ``random`` module guarantees reproducibility of ``random()`` only; ``sample`` / ``choice`` / ``randrange``
    have changed between Python releases.)"""

    def __init__(self, seed: int):
        self.seed, self.counter = int(seed), 0

    def below(self, n: int) -> int:
        limit = (1 << 256) - ((1 << 256) % n)
        while True:
            w = int.from_bytes(hashlib.sha256(f"circuitverify:{self.seed}:{self.counter}".encode()).digest(), "big")
            self.counter += 1
            if w < limit:
                return w % n

    def randrange(self, n: int) -> int:
        return self.below(n)

    def randint(self, a: int, b: int) -> int:
        return a + self.below(b - a + 1)

    def choice(self, seq):
        return seq[self.below(len(seq))]

    def sample(self, seq, k: int) -> list:
        """k distinct items of ``seq`` (partial Fisher-Yates)."""
        pool = list(seq)
        for i in range(k):
            j = i + self.below(len(pool) - i)
            pool[i], pool[j] = pool[j], pool[i]
        return pool[:k]


def _sample(items: list, cap: int, rng: Rng) -> list:
    """Keep at most ``cap`` items, chosen by the seeded rng, in their original (sorted) order."""
    if len(items) <= cap:
        return items
    keep = sorted(rng.sample(range(len(items)), cap))
    return [items[i] for i in keep]


def change_value(v: str) -> str:
    """A value that is certainly different and semantically valid: numeric quantities are multiplied by ten
    (or divided by ten near the 1e15 ceiling, or changed from 0 to 10 in the same prefix/unit) while preserving
    their explicit unit (``4k7`` -> ``47kΩ``, ``4n7`` -> ``47nF``, ``0R`` -> ``10R``, ``1234567`` -> ``12345670``);
    other text loses its last character (a one-character text gets an ``X``)."""
    mutated = mutate_quantity(v)
    if mutated is not None:
        return mutated
    t = v.strip()
    new = t[:-1] if len(t) > 1 else t + "X"
    if values_equal(new, v):
        new = t + "X"
    return new


def _fresh(base: str, taken) -> str:
    """``base``, or ``base_2``, ``base_3`` ... : the first name not in ``taken``."""
    name, k = base, 1
    while name in taken:
        k += 1
        name = f"{base}_{k}"
    return name


def netlist_mutants(design: Design, seed: int, cap: int) -> list:
    rng = Rng(seed)
    out: list = []
    shared = design.shared_unconnected_nets()
    conn = design.connected_pins()
    raw_by_norm: dict[str, str] = {}
    for p, nn in conn.items():
        raw_by_norm.setdefault(nn, design.pins[p])
    nets = sorted(design.nets())
    pin_list = sorted(conn)

    def add(op, desc, d):
        out.append(Mutant("", op, desc, design=d))

    # pin_swap: two pins of one part on different nets exchange nets
    cands = []
    by_ref: dict = {}
    for p in pin_list:
        by_ref.setdefault(p[0], []).append(p)
    for ref in sorted(by_ref):
        ps = by_ref[ref]
        for i in range(len(ps)):
            for j in range(i + 1, len(ps)):
                if conn[ps[i]] != conn[ps[j]]:
                    cands.append((ps[i], ps[j]))
    for a, b in _sample(cands, cap, rng):
        d = design.clone()
        d.pins[a], d.pins[b] = design.pins[b], design.pins[a]
        add("pin_swap", f"swap pins {a[0]}.{a[1]} ({conn[a]}) and {b[0]}.{b[1]} ({conn[b]})", d)

    # pin_moved: one pin to another existing net (seeded choice of the target)
    cands = []
    for p in pin_list:
        others = [n for n in nets if n != conn[p]]
        if others:
            cands.append((p, rng.choice(others)))
    for p, tgt in _sample(cands, cap, rng):
        d = design.clone()
        d.pins[p] = raw_by_norm[tgt]
        add("pin_moved", f"move pin {p[0]}.{p[1]} from {conn[p]} to {tgt}", d)

    # pin_open: one pin disconnected
    existing_raw_nets = set(design.pins.values()) | {s for raw in design.pins.values() if (s := strip_net(raw)) is not None}
    for p in _sample(pin_list, cap, rng):
        d = design.clone()
        d.pins[p] = _fresh(f"unconnected-({p[0]}-Pad{p[1]})", existing_raw_nets)
        add("pin_open", f"open pin {p[0]}.{p[1]} (was on {conn[p]})", d)

    # nets_merged: two nets joined
    cands = [(a, b) for i, a in enumerate(nets) for b in nets[i + 1:]]
    for a, b in _sample(cands, cap, rng):
        d = design.clone()
        raw_a = raw_by_norm[a]
        for p in list(d.pins):
            if design.effective_net(d.pins[p], _shared=shared) == b:
                d.pins[p] = raw_a
        add("nets_merged", f"merge net {b} into net {a}", d)

    # net_split: a seeded non-trivial bipartition of one net; the second half moves to a new net
    cands = []
    nm = design.nets()
    for n in nets:
        pins = sorted(nm[n])
        if len(pins) >= 2:
            k = rng.randint(1, len(pins) - 1)
            cands.append((n, sorted(rng.sample(pins, k))))
    taken = set(design.pins.values()) | set(nets)
    for n, moved in _sample(cands, cap, rng):
        d = design.clone()
        new = _fresh(f"CV_SPLIT_{n}", taken)
        for p in moved:
            d.pins[p] = new
        add("net_split", f"split net {n}: {', '.join(f'{r}.{x}' for r, x in moved)} moved to a new net {new}", d)

    # value_changed
    refs = sorted(r for r, p in design.parts.items() if p.value and p.value.strip())
    for r in _sample(refs, cap, rng):
        d = design.clone()
        new = change_value(design.parts[r].value)
        d.parts[r].value = new
        add("value_changed", f"change value of {r}: {design.parts[r].value!r} -> {new!r}", d)

    # footprint_changed: replaced by the next different footprint in use (or a marked alternative)
    fps = sorted({p.footprint for p in design.parts.values() if p.footprint})
    refs = sorted(r for r, p in design.parts.items() if p.footprint)
    for r in _sample(refs, cap, rng):
        old = design.parts[r].footprint
        others = [f for f in fps if f != old]
        new = others[(fps.index(old)) % len(others)] if others else old + "_ALT"
        d = design.clone()
        d.parts[r].footprint = new
        add("footprint_changed", f"change footprint of {r}: {old!r} -> {new!r}", d)

    # part_removed
    for r in _sample(sorted(design.parts), cap, rng):
        d = design.clone()
        del d.parts[r]
        d.pins = {p: n for p, n in d.pins.items() if p[0] != r}
        add("part_removed", f"remove part {r}", d)

    # part_added: an extra two-pin part bridging two existing nets
    cands = [(a, nets[(i + 1 + rng.randrange(len(nets) - 1)) % len(nets)]) for i, a in enumerate(nets)] if len(nets) > 1 else []
    for k, (a, b) in enumerate(_sample(cands, cap, rng), 1):
        d = design.clone()
        ref = _fresh(f"CVX{k}", design.parts)
        d.parts[ref] = Part(ref, "1k", "Resistor_SMD:R_0603_1608Metric")
        d.pins[(ref, "1")] = raw_by_norm[a]
        d.pins[(ref, "2")] = raw_by_norm[b]
        add("part_added", f"add extra part {ref} between {a} and {b}", d)
    return out


def board_skipped(board: Board) -> list:
    """Pad numbers carried by several physical pads of one footprint: ``(ref, number, count)``. The board operators leave
    these alone, because the board model cannot say which physical pad an edit would touch."""
    return sorted((r, n, len(v)) for (r, n), v in board.pads.items() if len(v) > 1)


def board_mutants(design: Design, board: Board, seed: int, cap: int) -> list:
    rng = Rng(seed + 1)
    out: list = []
    shared = board.shared_unconnected_nets()
    # single physical pads that carry a real net (a singleton "unconnected-..." net is not connected)
    numbered = sorted(k for k, nets in board.pads.items() if len(nets) == 1 and board.effective_net(nets[0], _shared=shared) is not None)
    raw_by_norm: dict[str, str] = {}
    for nets in board.pads.values():
        for n in nets:
            nn = board.effective_net(n, _shared=shared)
            if nn is not None:
                raw_by_norm.setdefault(nn, n)
    netnames = sorted(raw_by_norm)

    def add(op, desc, b):
        out.append(Mutant("", op, desc, board=b))

    cands = []
    for k in numbered:
        cur = board.effective_net(board.pads[k][0], _shared=shared)
        others = [n for n in netnames if n != cur]
        if others:
            cands.append((k, rng.choice(others)))
    for k, tgt in _sample(cands, cap, rng):
        b = board.clone()
        b.pads[k] = [raw_by_norm[tgt]]
        add("pad_net_changed", f"board pad {k[0]}.{k[1]}: net {board.effective_net(board.pads[k][0], _shared=shared)} -> {tgt}", b)
    for k in _sample(numbered, cap, rng):
        b = board.clone()
        b.pads[k] = [None]
        add("pad_net_cleared", f"board pad {k[0]}.{k[1]}: net {board.effective_net(board.pads[k][0], _shared=shared)} removed", b)
    swaps = []
    for i, a in enumerate(numbered):
        for c in numbered[i + 1:]:
            if a[0] == c[0] and board.effective_net(board.pads[a][0], _shared=shared) != board.effective_net(board.pads[c][0], _shared=shared):
                swaps.append((a, c))
    for a, c in _sample(swaps, cap, rng):
        b = board.clone()
        b.pads[a], b.pads[c] = board.pads[c], board.pads[a]
        add("pad_swap", f"board pads {a[0]}.{a[1]} and {c[0]}.{c[1]} exchange nets", b)
    refs = sorted({r for r, _ in numbered})
    for r in _sample(refs, cap, rng):
        b = board.clone()
        del b.footprints[r]
        b.values.pop(r, None)
        b.descriptions.pop(r, None)
        b.descr.pop(r, None)
        b.tags.pop(r, None)
        b.pads = {k: v for k, v in b.pads.items() if k[0] != r}
        add("board_footprint_removed", f"remove footprint {r} from the board", b)
    for k in _sample(numbered, cap, rng):
        b = board.clone()
        del b.pads[k]
        add("pad_removed", f"remove board pad {k[0]}.{k[1]}", b)
    return out


GENUINE, EQUIVALENT, INVALID = "genuine", "equivalent", "invalid"

# Explicit allow-list of stock KiCad non-polar symmetric two-terminal symbols.
# Equivalence is NEVER inferred from reference prefix alone; a part must either carry one of these
# stock symbols (with no conflicting polarity evidence) or be explicitly marked ``symmetric: true`` in the spec.
SYMMETRIC_STOCK_SYMBOLS = frozenset({
    ("Device", "R"),
    ("Device", "R_Small"),
    ("Device", "R_US"),
    ("Device", "R_Small_US"),
    ("Device", "C"),
    ("Device", "C_Small"),
    ("Device", "L"),
    ("Device", "L_Small"),
    ("Device", "FerriteBead"),
    ("Device", "FerriteBead_Small"),
})

_POLAR_FP = re.compile(
    r"(?i)(?:^|[:_\-/])CP(?:[_0-9\-]|$)"
    r"|(?<!un)(?<!non)(?<!non-)polari[sz]ed"
    r"|tantalum|electrolytic|supercap|niobium"
    r"|(?:^|[:_\-/])(?:pol|polar|elec|diode|led|zener|schottky)(?:$|[:_\-/])"
)
_POLAR_TEXT = re.compile(
    r"(?i)(?<!un)(?<!non)(?<!non-)\bpolari[sz]ed\b"
    r"|\btantalum\b|\btant\b|\belectrolytic\b|\bal-?elec\b|\bsupercap\b|\bpolar\b|\bniobium\b"
    r"|\bdiode\b|\bzener\b|\bschottky\b|\btvs\b|\bphotodiode\b|\banode\b|\bcathode\b|\bcp\b"
)
_POLAR_LIBPART = re.compile(
    r"(?i)^(?:C_Polari[sz]ed(?:_|$)|CP(?:[0-9_]|$)|D(?:_|$)|LED(?:_|$)"
    r"|Battery(?:_|$)|Buzzer(?:_|$)|Photodiode(?:_|$)|Zener(?:_|$)|Schottky(?:_|$)|Solar_Cell(?:_|$))"
)
_POLAR_LIB = re.compile(r"(?i)^(?:Diode|LED)(?:_|$)")


def _assess_passive_equivalence(design: Design, board: Board | None, spec: Spec | None, ref: str) -> tuple[bool, str]:
    """Decide whether swapping the two terminals of ``ref`` is positively established as symmetric and non-polar.

    Returns ``(is_equivalent, reason)``.
    - A part must have exactly two pins in the netlist (and the same two numbered pads on the board if present).
    - Equivalence requires POSITIVE identification: either the netlist ``libsource`` is in ``SYMMETRIC_STOCK_SYMBOLS``
      (``Device:R``, ``Device:C``, ``Device:L``, ``Device:FerriteBead`` and their ``_Small``/``_US`` variants), OR the
      spec explicitly sets ``symmetric: true`` for ``ref``.
    - Any explicit ``symmetric: false`` or ``polarized: true`` in the spec, or any conflicting polarity evidence in
      inspected netlist / board / spec fields (footprint, value, description, board ``descr`` / ``tags``, polar symbol),
      overrides equivalence and classifies the swap as genuine.
    - Everything else (unknown symbols, solar cells, diodes, LEDs, connectors, missing symbol evidence) is genuine.
    """
    design_pins = {p for (r, p) in design.pins if r == ref}
    if len(design_pins) != 2:
        return False, ""
    if board is not None and ref in board.footprints:
        board_pads = {n for (r, n) in board.pads if r == ref}
        if len(board_pads) != 2 or board_pads != design_pins:
            return False, ""

    if spec is not None:
        if spec.symmetric.get(ref) is False:
            return False, f"{ref} is marked symmetric=false in spec"
        if spec.polarized.get(ref) is True:
            return False, f"{ref} is marked polarized=true in spec"

    part = design.parts.get(ref)
    stock_sym = part is not None and (part.lib, part.libpart) in SYMMETRIC_STOCK_SYMBOLS
    spec_sym = spec is not None and spec.symmetric.get(ref) is True

    polar: list[str] = []

    def check_fp(src: str, fp: str | None) -> None:
        if fp and _POLAR_FP.search(fp):
            polar.append(f"{src} footprint {fp!r}")

    def check_text(src: str, txt: str | None) -> None:
        if txt and _POLAR_TEXT.search(txt):
            polar.append(f"{src} {txt!r}")

    if part is not None:
        check_fp("netlist", part.footprint)
        check_text("netlist value", part.value)
        check_text("netlist description", part.description)
        sym_label = f"{part.lib}:{part.libpart}" if part.lib and part.libpart else (part.libpart or part.lib)
        if (part.lib and _POLAR_LIB.match(part.lib)) or (part.libpart and _POLAR_LIBPART.match(part.libpart)):
            polar.append(f"netlist symbol {sym_label!r}")
    else:
        sym_label = None

    if board is not None:
        check_fp("board", board.footprints.get(ref))
        check_text("board value", board.values.get(ref))
        check_text("board description", board.descriptions.get(ref))
        check_text("board descr", board.descr.get(ref))
        check_text("board tags", board.tags.get(ref))

    if spec is not None:
        sp_part = spec.parts.get(ref)
        if sp_part is not None:
            check_fp("spec", sp_part.get("footprint"))
            check_text("spec value", sp_part.get("value"))

    if polar:
        if stock_sym or spec_sym:
            return False, f"polarity evidence for {ref} conflicts ({'; '.join(polar)}); treated as genuine"
        return False, f"{ref} is polarised ({'; '.join(polar)})"

    if not stock_sym and not spec_sym:
        if sym_label:
            return False, f"symbol {sym_label!r} for {ref} is not in the symmetric non-polar allow-list and spec does not set symmetric=true"
        return False, f"missing stock symmetric symbol or spec symmetric=true for {ref}; treated as genuine"

    return True, ""


def _swap_changes_compared_net_names(design: Design, spec: Spec | None, a, b) -> tuple[bool, str]:
    """True if swapping terminals ``a`` and ``b`` exchanges the names of two nets with no other compared pins."""
    conn = design.connected_pins()
    na, nb = conn.get(a), conn.get(b)
    if na is None or nb is None or na == nb:
        return False, ""
    nets = design.nets()
    ign_pins = spec.ignore_pins if spec is not None else ()
    common_refs = (set(spec.parts) & set(design.parts)) if spec is not None else set(design.parts)

    def _is_ignored(p) -> bool:
        s = f"{p[0]}.{p[1]}"
        return any(fnmatchcase(s, g) for g in ign_pins)

    other_a = [p for p in nets.get(na, ()) if p != a and p[0] in common_refs and not _is_ignored(p)]
    other_b = [p for p in nets.get(nb, ()) if p != b and p[0] in common_refs and not _is_ignored(p)]
    if not other_a and not other_b:
        return True, f"swap on {a[0]} exchanges compared net names ({na} <-> {nb}) with compare_net_names enabled"
    return False, ""


def classify_mutant(design: Design, board: Board | None, m: Mutant, spec: Spec | None = None,
                    compare_net_names: bool | None = None) -> tuple:
    """(classification, reason) for one mutant.

    invalid     the mutation left the model unchanged or its effect diverged from its description;
    equivalent  ONLY a ``pin_swap`` (or ``pad_swap``) of the two terminals of a part positively identified as a
                symmetric non-polar two-terminal part (a stock symbol in ``SYMMETRIC_STOCK_SYMBOLS`` or spec
                ``symmetric: true``, with no conflicting polarity evidence) that does not change any property
                compared by an enabled check (such as net names when ``compare_net_names`` is enabled);
    genuine     every other change (including unknown symbols, solar cells, diodes, polarised parts, missing
                symmetry evidence, and swaps that change compared net names).
    Equivalent and invalid mutants are listed and left out of the score; an equivalent mutant that the (pin-specific)
    checks flag is reported as a false alarm, not as a detection.
    """
    cmp_names = (spec.compare_net_names if spec is not None else False) if compare_net_names is None else bool(compare_net_names)
    if m.design is not None:
        if m.design.parts == design.parts and m.design.pins == design.pins:
            return INVALID, "the mutation left the netlist model unchanged"
        if m.operator == "pin_swap":
            changed = sorted(p for p in m.design.pins if m.design.pins[p] != design.pins.get(p))
            ref = changed[0][0]
            ok, reason = _assess_passive_equivalence(design, board, spec, ref)
            if not ok:
                return GENUINE, reason
            if cmp_names and len(changed) == 2:
                chg, creason = _swap_changes_compared_net_names(design, spec, changed[0], changed[1])
                if chg:
                    return GENUINE, creason
            return EQUIVALENT, f"swap of the two pins of symmetric two-terminal part {ref}: the circuit is the same"
    elif m.board is not None and board is not None:
        if m.board.pads == board.pads and m.board.footprints == board.footprints:
            return INVALID, "the mutation left the board model unchanged"
        if m.operator == "pad_swap":
            changed = sorted(k for k in board.pads if m.board.pads.get(k) != board.pads[k])
            ref = changed[0][0]
            ok, reason = _assess_passive_equivalence(design, board, spec, ref)
            if not ok:
                return GENUINE, reason
            if cmp_names and len(changed) == 2:
                chg, creason = _swap_changes_compared_net_names(design, spec, changed[0], changed[1])
                if chg:
                    return GENUINE, creason
            return EQUIVALENT, f"swap of the two pads of symmetric two-terminal part {ref}: the circuit is the same"
    return GENUINE, ""


def generate(design: Design, board: Board | None, seed: int = 0, cap: int = 60, spec: Spec | None = None,
             compare_net_names: bool | None = None) -> list:
    ms = netlist_mutants(design, seed, cap)
    if board is not None:
        ms += board_mutants(design, board, seed, cap)
    counters: dict = {}
    for m in ms:
        m.classification, m.reason = classify_mutant(design, board, m, spec=spec, compare_net_names=compare_net_names)
        counters[m.operator] = counters.get(m.operator, 0) + 1
        m.id = f"{m.operator}-{counters[m.operator]:03d}"
    return ms


def evaluate(spec: Spec, design: Design, board: Board | None, mutant: Mutant, compare_net_names=None) -> list:
    """Run the checks on one mutant and return its findings."""
    if mutant.board is not None:
        return check_design(spec, design, compare_net_names) + check_board(spec, design, mutant.board)
    return check_design(spec, mutant.design, compare_net_names)


def run_mutation(spec: Spec, design: Design, board: Board | None, seed: int = 0, cap: int = 60,
                 compare_net_names=None, on_progress: Callable | None = None) -> dict:
    base = check_design(spec, design, compare_net_names) + (check_board(spec, design, board) if board is not None else [])
    result: dict = {"baseline_clean": not base, "baseline_findings": [f.to_dict() for f in base], "seed": seed,
                    "cap_per_operator": cap, "mutants": [],
                    "skipped_pads": [f"{r}.{n} ({c} physical pads share the number)" for r, n, c in board_skipped(board)] if board is not None else []}
    if base:
        return result
    for m in generate(design, board, seed, cap, spec=spec, compare_net_names=compare_net_names):
        fs = evaluate(spec, design, board, m, compare_net_names)
        result["mutants"].append({"id": m.id, "operator": m.operator, "description": m.description,
                                  "detected": bool(fs), "finding_kinds": sorted({f.kind for f in fs}),
                                  "classification": m.classification, "reason": m.reason})
        if on_progress:
            on_progress(m)
    return result


def summarise(result: dict) -> dict:
    """Counts. ``total`` / ``detected`` / ``score`` are for GENUINE mutants only (the meaningful score); equivalent and invalid
    mutants are listed by name and counted separately. ``all_total`` / ``all_detected`` count every mutant."""
    ms = result["mutants"]
    per: dict = {}
    for m in ms:
        p = per.setdefault(m["operator"], {"all": 0, "total": 0, "detected": 0, "equivalent": 0, "invalid": 0})
        p["all"] += 1
        if m["classification"] == GENUINE:
            p["total"] += 1
            p["detected"] += m["detected"]
        else:
            p[m["classification"]] += 1
    equiv = [{"id": m["id"], "description": m["description"], "reason": m["reason"], "detected": m["detected"]}
             for m in ms if m["classification"] == EQUIVALENT]
    genuine = [m for m in ms if m["classification"] == GENUINE]
    det = sum(m["detected"] for m in genuine)
    total = len(genuine)
    return {"total": total, "detected": det, "undetected": total - det,
            "score": (det / total) if total else None,
            "trivially_detected": [m["id"] for m in genuine if m["operator"] == "part_added" and m["detected"]],
            "all_total": len(ms), "all_detected": sum(m["detected"] for m in ms),
            "per_operator": {k: per[k] for k in OPERATORS if k in per},
            "undetected_ids": [m["id"] for m in genuine if not m["detected"]],
            "equivalent": equiv,
            "equivalent_flagged": [e for e in equiv if e["detected"]],       # false alarms of a pin-specific specification
            "equivalent_not_flagged": [e for e in equiv if not e["detected"]],
            "invalid": [{"id": m["id"], "description": m["description"], "reason": m["reason"]}
                        for m in ms if m["classification"] == INVALID]}
