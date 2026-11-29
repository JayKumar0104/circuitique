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

import hashlib
import re
from dataclasses import dataclass
from typing import Callable

from .check import check_board, check_design
from .model import Board, Design, Part, norm_net
from .spec import Spec
from .values import parse_value, values_equal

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
    candidate: bool = False           # structurally an equivalent candidate (it may still be genuine once the checks have run)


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


_RKM_CODE = re.compile(r"^([0-9]+)([pnuµμmkKMGR])([0-9]+)$")


def _times_ten(digits: str) -> str:
    """The decimal text ``digits`` ("123", "0.5", ".5", "4.7") multiplied by exactly ten, by moving the decimal point
    (no float formatting: no exponent notation, no lost digits)."""
    whole, _, frac = digits.partition(".")
    frac = frac or "0"
    whole = (whole + frac[0]).lstrip("0") or "0"
    return whole + ("." + frac[1:] if frac[1:] else "")


def change_value(v: str) -> str:
    """A value that is certainly different: a number is multiplied by exactly ten (``4k7`` becomes ``47k``,
    ``100nF`` becomes ``1000nF``, ``1234567`` becomes ``12345670``), written in plain decimal digits that the value
    comparator reads as a number; other text loses its last character (a one-character text gets an ``X``)."""
    t = v.strip()
    m = _RKM_CODE.match(t)
    if m and parse_value(t) is not None:
        new = f"{_times_ten(m.group(1) + '.' + m.group(3))}{m.group(2)}"
    else:
        m = re.match(r"^([0-9]*\.?[0-9]+)(.*)$", t)
        if m and parse_value(t) is not None:
            new = f"{_times_ten(m.group(1))}{m.group(2)}"
        elif len(v) > 1:
            new = v[:-1]
        else:
            new = v + "X"
    if values_equal(new, v):
        new = v + "X"
    return new


def _fresh(base: str, taken) -> str:
    """``base``, or ``base_2``, ``base_3`` ... : the first name not in ``taken``."""
    name, k = base, 1
    while name in taken:
        k += 1
        name = f"{base}_{k}"
    return name


def _net_of(design: Design, pin):
    return norm_net(design.pins.get(pin))


def netlist_mutants(design: Design, seed: int, cap: int) -> list:
    rng = Rng(seed)
    out: list = []
    conn = design.connected_pins()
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
        d.pins[p] = next(raw for q, raw in design.pins.items() if norm_net(raw) == tgt)
        add("pin_moved", f"move pin {p[0]}.{p[1]} from {conn[p]} to {tgt}", d)

    # pin_open: one pin disconnected
    for p in _sample(pin_list, cap, rng):
        d = design.clone()
        d.pins[p] = f"unconnected-({p[0]}-Pad{p[1]})"
        add("pin_open", f"open pin {p[0]}.{p[1]} (was on {conn[p]})", d)

    # nets_merged: two nets joined
    cands = [(a, b) for i, a in enumerate(nets) for b in nets[i + 1:]]
    for a, b in _sample(cands, cap, rng):
        d = design.clone()
        raw_a = next(raw for raw in design.pins.values() if norm_net(raw) == a)
        for p in list(d.pins):
            if norm_net(d.pins[p]) == b:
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
    refs = sorted(r for r, p in design.parts.items() if p.value)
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
        d.pins[(ref, "1")] = next(raw for raw in design.pins.values() if norm_net(raw) == a)
        d.pins[(ref, "2")] = next(raw for raw in design.pins.values() if norm_net(raw) == b)
        add("part_added", f"add extra part {ref} between {a} and {b}", d)
    return out


def board_skipped(board: Board) -> list:
    """Pad numbers carried by several physical pads of one footprint: ``(ref, number, count)``. The board operators leave
    these alone, because the board model cannot say which physical pad an edit would touch."""
    return sorted((r, n, len(v)) for (r, n), v in board.pads.items() if len(v) > 1)


def board_mutants(design: Design, board: Board, seed: int, cap: int) -> list:
    rng = Rng(seed + 1)
    out: list = []
    # single physical pads that carry a real net (a pad whose net is empty or "unconnected-..." is not connected)
    numbered = sorted(k for k, nets in board.pads.items() if len(nets) == 1 and norm_net(nets[0]) is not None)
    netnames = sorted({norm_net(n) for nets in board.pads.values() for n in nets if norm_net(n)})

    def add(op, desc, b):
        out.append(Mutant("", op, desc, board=b))

    cands = []
    for k in numbered:
        cur = norm_net(board.pads[k][0])
        others = [n for n in netnames if n != cur]
        if others:
            cands.append((k, rng.choice(others)))
    for k, tgt in _sample(cands, cap, rng):
        b = board.clone()
        b.pads[k] = [tgt]
        add("pad_net_changed", f"board pad {k[0]}.{k[1]}: net {norm_net(board.pads[k][0])} -> {tgt}", b)
    for k in _sample(numbered, cap, rng):
        b = board.clone()
        b.pads[k] = [None]
        add("pad_net_cleared", f"board pad {k[0]}.{k[1]}: net {norm_net(board.pads[k][0])} removed", b)
    swaps = []
    for i, a in enumerate(numbered):
        for c in numbered[i + 1:]:
            if a[0] == c[0] and norm_net(board.pads[a][0]) != norm_net(board.pads[c][0]):
                swaps.append((a, c))
    for a, c in _sample(swaps, cap, rng):
        b = board.clone()
        b.pads[a], b.pads[c] = board.pads[c], board.pads[a]
        add("pad_swap", f"board pads {a[0]}.{a[1]} and {c[0]}.{c[1]} exchange nets", b)
    refs = sorted({r for r, _ in numbered})
    for r in _sample(refs, cap, rng):
        b = board.clone()
        del b.footprints[r]
        b.pads = {k: v for k, v in b.pads.items() if k[0] != r}
        add("board_footprint_removed", f"remove footprint {r} from the board", b)
    for k in _sample(numbered, cap, rng):
        b = board.clone()
        del b.pads[k]
        add("pad_removed", f"remove board pad {k[0]}.{k[1]}", b)
    return out


GENUINE, EQUIVALENT, INVALID = "genuine", "equivalent", "invalid"
_SYMMETRIC_PREFIXES = ("R", "C", "L", "FB")   # two-terminal parts whose pins are assumed interchangeable (a polarised C is not)


def _design_partition(d: Design) -> frozenset:
    return frozenset(d.nets().values())


def _board_partition(b: Board) -> frozenset:
    nets: dict = {}
    for k, ns in b.pads.items():
        for n in ns:
            if norm_net(n) is not None:
                nets.setdefault(norm_net(n), set()).add(k)
    return frozenset(frozenset(v) for v in nets.values())


def _two_terminal_passive(design: Design, ref: str) -> bool:
    prefix = re.match(r"[A-Za-z]*", ref).group(0).upper()
    return prefix in _SYMMETRIC_PREFIXES and len({p for (r, p) in design.pins if r == ref}) == 2


def classify_mutant(design: Design, board: Board | None, m: Mutant) -> tuple:
    """(structural classification, reason) for one mutant, before any check is run.

    invalid     the mutation did not change the model it claims to change;
    equivalent  a CANDIDATE only: it changes nothing the specification can express (the pin / pad partition is unchanged,
                or two pins of a two-terminal R / C / L part were swapped; a polarised capacitor would make that genuine,
                which this heuristic cannot see). ``run_mutation`` confirms it only if NO enabled check reports a finding
                for the mutant (``finalize_classification``); a candidate that any enabled check flags (a pin-specific
                comparison, a net name with ``compare_net_names``, board pad parity) is genuine and is counted by its detection result;
    genuine     everything else.
    Equivalent and invalid mutants are listed by name and left out of the meaningful score.
    """
    if m.design is not None:
        if m.design.parts == design.parts and m.design.pins == design.pins:
            return INVALID, "the mutation left the netlist model unchanged"
        if m.operator == "pin_swap":
            ref = next(p[0] for p in m.design.pins if m.design.pins[p] != design.pins.get(p))
            if _two_terminal_passive(design, ref):
                return EQUIVALENT, f"swap of the two pins of two-terminal part {ref}: the spec cannot know which end is which"
        if m.operator in NETLIST_OPERATORS and m.operator not in ("value_changed", "footprint_changed", "part_removed", "part_added"):
            if _design_partition(m.design) == _design_partition(design):
                return EQUIVALENT, "the partition of pins into nets is unchanged"
    elif m.board is not None and board is not None:
        if m.board.pads == board.pads and m.board.footprints == board.footprints:
            return INVALID, "the mutation left the board model unchanged"
        if m.operator == "pad_swap":
            ref = next(k[0] for k in board.pads if m.board.pads.get(k) != board.pads[k])
            if _two_terminal_passive(design, ref):
                return EQUIVALENT, f"swap of the two pads of two-terminal part {ref}: the netlist comparison is pad-specific, the circuit is not"
        if m.operator in ("pad_net_changed", "pad_net_cleared", "pad_swap") and _board_partition(m.board) == _board_partition(board):
            return EQUIVALENT, "the partition of pads into nets is unchanged"
    return GENUINE, ""


def finalize_classification(m: Mutant, findings: list) -> None:
    """The rule: a mutant is equivalent only if it is a structural candidate AND no enabled check reports anything for it.
    A candidate that some enabled check flags is genuine; its score contribution is the detection result."""
    m.candidate = m.classification == EQUIVALENT
    if m.classification == EQUIVALENT and findings:
        m.reason = f"structurally equivalent ({m.reason}) but flagged by an enabled check ({', '.join(sorted({f.kind for f in findings}))}), so it is genuine"
        m.classification = GENUINE


def generate(design: Design, board: Board | None, seed: int = 0, cap: int = 60) -> list:
    ms = netlist_mutants(design, seed, cap)
    if board is not None:
        ms += board_mutants(design, board, seed, cap)
    counters: dict = {}
    for m in ms:
        m.classification, m.reason = classify_mutant(design, board, m)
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
    for m in generate(design, board, seed, cap):
        fs = evaluate(spec, design, board, m, compare_net_names)
        finalize_classification(m, fs)
        result["mutants"].append({"id": m.id, "operator": m.operator, "description": m.description,
                                  "detected": bool(fs), "finding_kinds": sorted({f.kind for f in fs}),
                                  "classification": m.classification, "reason": m.reason,
                                  "equivalent_candidate": m.candidate})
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
    genuine = [m for m in ms if m["classification"] == GENUINE]
    det = sum(m["detected"] for m in genuine)
    total = len(genuine)
    return {"total": total, "detected": det, "undetected": total - det,
            "score": (det / total) if total else None,
            "trivially_detected": [m["id"] for m in genuine if m["operator"] == "part_added" and m["detected"]],
            "all_total": len(ms), "all_detected": sum(m["detected"] for m in ms),
            "per_operator": {k: per[k] for k in OPERATORS if k in per},
            "undetected_ids": [m["id"] for m in genuine if not m["detected"]],
            "flagged_equivalent_candidates": [m["id"] for m in genuine if m.get("equivalent_candidate")],
            "equivalent": [{"id": m["id"], "description": m["description"], "reason": m["reason"], "detected": m["detected"]}
                           for m in ms if m["classification"] == EQUIVALENT],
            "invalid": [{"id": m["id"], "description": m["description"], "reason": m["reason"]}
                        for m in ms if m["classification"] == INVALID]}
