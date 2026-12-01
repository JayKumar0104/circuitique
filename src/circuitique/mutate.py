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
from dataclasses import dataclass, field
from typing import Callable

from .check import check_board, check_design
from .model import Board, Design, Part, strip_net
from .spec import Spec
from .values import _MAX_TEXT_LEN, mutate_quantity, normalise_quantity, values_equal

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
    meta: dict = field(default_factory=dict, repr=False)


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
            # "circuitverify" is the tool's former name. It stays here: changing it would change every seeded mutant.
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


def change_value(v: str) -> str | None:
    """A value that is certainly different and semantically valid: numeric quantities are multiplied by ten
    (or divided by ten near the 1e15 ceiling, or changed from 0 to 10 in the same prefix/unit, staying within
    the normaliser's 64-character and magnitude limits) while preserving their explicit unit (``4k7`` -> ``47kΩ``,
    ``4n7`` -> ``47nF``, ``0R`` -> ``10R``, ``1234567`` -> ``12345670``); returns ``None`` if a valid quantity
    cannot be mutated within limits. Non-quantity text (compared exactly, so whitespace counts) loses its last
    character (a one-character text gets ``X`` appended)."""
    if normalise_quantity(v) is not None:
        return mutate_quantity(v)
    new = v[:-1] if len(v) > 1 else v + "X"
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


def _taken_net_names(design: Design) -> set[str]:
    out = set(design.pins.values())
    for raw in design.pins.values():
        s = strip_net(raw)
        if s is not None:
            out.add(s)
    return out


def _preserve_surviving_shared_unconnected(d: Design, shared: frozenset[str], taken: set[str]) -> None:
    """If a netlist mutation left exactly one pin on a formerly-shared ``unconnected-*`` net, promote that
    surviving pin to a fresh ordinary net name so it does not silently disappear from effective connectivity."""
    if not shared:
        return
    for u in sorted(shared):
        survivors = [p for p, raw in d.pins.items() if strip_net(raw) == u]
        if len(survivors) == 1:
            keep = _fresh(f"CV_KEEP_{u}", taken)
            taken.add(keep)
            d.pins[survivors[0]] = keep


# part_added reference naming rule: for the k-th part_added mutant the candidates are tried in this order:
# CVX<k>, CVX<k>_2 .. CVX<k>_<_ADD_SUFFIXES>, then the same for CVADD<k> and ZZMUT<k>. The first candidate that is not
# a netlist part, not named by the spec, not a board footprint and not matched by ignore_parts is used. If every
# candidate is matched by ignore_parts the first free one is used and the mutant is classified out of scope (ignored).
_ADD_PREFIXES = ("CVX", "CVADD", "ZZMUT")
_ADD_SUFFIXES = 20


def _added_part_ref(k: int, taken, ignore_parts) -> tuple:
    """(reference, choice) for the k-th part_added mutant; ``choice`` records which rule picked the reference, so the
    classification can explain it: ``outside`` (a free candidate outside ignore_parts), or a fallback with the
    candidates outside ignore_parts that were already taken (``occupied_outside``) and whether every candidate was taken
    (``exhausted``)."""
    cands = [f"{pre}{k}" if n == 1 else f"{pre}{k}_{n}" for pre in _ADD_PREFIXES for n in range(1, _ADD_SUFFIXES + 1)]
    free = [c for c in cands if c not in taken]
    for c in free:
        if not any(fnmatchcase(c, g) for g in ignore_parts):
            return c, {"outside": True}
    occupied_outside = [c for c in cands if c in taken and not any(fnmatchcase(c, g) for g in ignore_parts)]
    choice = {"outside": False, "occupied_outside": occupied_outside, "exhausted": not free}
    return (free[0] if free else _fresh(f"CVX{k}", taken)), choice


def netlist_mutants(design: Design, seed: int, cap: int, *, ignore_parts=(), avoid=()) -> list:
    """Netlist mutants. ``ignore_parts`` and ``avoid`` (references used elsewhere, e.g. spec parts and board footprints)
    steer only the choice of a part_added reference (see ``_added_part_ref``)."""
    rng = Rng(seed)
    out: list = []
    shared = design.shared_unconnected_nets()
    conn = design.connected_pins()
    raw_by_norm: dict[str, str] = {}
    for p, nn in conn.items():
        raw_by_norm.setdefault(nn, design.pins[p])
    nets = sorted(design.nets())
    pin_list = sorted(conn)
    base_taken = _taken_net_names(design)

    def add(op, desc, d, **meta):
        out.append(Mutant("", op, desc, design=d, meta=meta))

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
        add("pin_swap", f"swap pins {a[0]}.{a[1]} ({conn[a]}) and {b[0]}.{b[1]} ({conn[b]})", d, a=a, b=b)

    # pin_moved: one pin to another existing net (seeded choice of the target)
    cands = []
    for p in pin_list:
        others = [n for n in nets if n != conn[p]]
        if others:
            cands.append((p, rng.choice(others)))
    for p, tgt in _sample(cands, cap, rng):
        d = design.clone()
        d.pins[p] = raw_by_norm[tgt]
        _preserve_surviving_shared_unconnected(d, shared, set(base_taken))
        add("pin_moved", f"move pin {p[0]}.{p[1]} from {conn[p]} to {tgt}", d, pin=p, src_net=conn[p], tgt_net=tgt)

    # pin_open: one pin disconnected
    for p in _sample(pin_list, cap, rng):
        d = design.clone()
        taken = set(base_taken)
        nc = _fresh(f"unconnected-({p[0]}-Pad{p[1]})", taken)
        taken.add(nc)
        d.pins[p] = nc
        _preserve_surviving_shared_unconnected(d, shared, taken)
        add("pin_open", f"open pin {p[0]}.{p[1]} (was on {conn[p]})", d, pin=p, src_net=conn[p])

    # nets_merged: two nets joined
    cands = [(a, b) for i, a in enumerate(nets) for b in nets[i + 1:]]
    for a, b in _sample(cands, cap, rng):
        d = design.clone()
        raw_a = raw_by_norm[a]
        for p in list(d.pins):
            if design.effective_net(d.pins[p], _shared=shared) == b:
                d.pins[p] = raw_a
        add("nets_merged", f"merge net {b} into net {a}", d, net_a=a, net_b=b)

    # net_split: a seeded non-trivial bipartition of one net; the second half moves to a new net
    cands = []
    nm = design.nets()
    for n in nets:
        pins = sorted(nm[n])
        if len(pins) >= 2:
            k = rng.randint(1, len(pins) - 1)
            cands.append((n, sorted(rng.sample(pins, k))))
    for n, moved in _sample(cands, cap, rng):
        d = design.clone()
        taken = set(base_taken)
        new = _fresh(f"CV_SPLIT_{n}", taken)
        taken.add(new)
        for p in moved:
            d.pins[p] = new
        _preserve_surviving_shared_unconnected(d, shared, taken)
        add("net_split", f"split net {n}: {', '.join(f'{r}.{x}' for r, x in moved)} moved to a new net {new}",
            d, net=n, moved=tuple(moved), new_net=new)

    # value_changed
    refs = sorted(r for r, p in design.parts.items() if p.value)
    for r in _sample(refs, cap, rng):
        d = design.clone()
        old = design.parts[r].value
        new = change_value(old)
        if new is not None:
            d.parts[r].value = new
            desc = f"change value of {r}: {old!r} -> {new!r}"
        else:
            desc = f"change value of {r}: {old!r} -> (no valid value within normaliser limits)"
        add("value_changed", desc, d, ref=r, old_val=old, new_val=new)

    # footprint_changed: replaced by the next different footprint in use (or a marked alternative)
    fps = sorted({p.footprint for p in design.parts.values() if p.footprint})
    refs = sorted(r for r, p in design.parts.items() if p.footprint)
    for r in _sample(refs, cap, rng):
        old = design.parts[r].footprint
        others = [f for f in fps if f != old]
        new = others[(fps.index(old)) % len(others)] if others else old + "_ALT"
        d = design.clone()
        d.parts[r].footprint = new
        add("footprint_changed", f"change footprint of {r}: {old!r} -> {new!r}", d, ref=r, old_fp=old, new_fp=new)

    # part_removed
    for r in _sample(sorted(design.parts), cap, rng):
        d = design.clone()
        del d.parts[r]
        d.pins = {p: n for p, n in d.pins.items() if p[0] != r}
        d.pin_meta = {p: v for p, v in d.pin_meta.items() if p[0] != r}
        _preserve_surviving_shared_unconnected(d, shared, set(base_taken))
        add("part_removed", f"remove part {r}", d, ref=r)

    # part_added: an extra two-pin part bridging two existing nets
    cands = [(a, nets[(i + 1 + rng.randrange(len(nets) - 1)) % len(nets)]) for i, a in enumerate(nets)] if len(nets) > 1 else []
    for k, (a, b) in enumerate(_sample(cands, cap, rng), 1):
        d = design.clone()
        ref, choice = _added_part_ref(k, set(design.parts) | set(avoid), tuple(ignore_parts))
        d.parts[ref] = Part(ref, "1k", "Resistor_SMD:R_0603_1608Metric")
        d.pins[(ref, "1")] = raw_by_norm[a]
        d.pins[(ref, "2")] = raw_by_norm[b]
        d.pin_meta[(ref, "1")] = d.pin_meta[(ref, "2")] = (("", ""),)
        add("part_added", f"add extra part {ref} between {a} and {b}", d, ref=ref, net_a=a, net_b=b, ref_choice=choice)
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

    def add(op, desc, b, **meta):
        out.append(Mutant("", op, desc, board=b, meta=meta))

    cands = []
    for k in numbered:
        cur = board.effective_net(board.pads[k][0], _shared=shared)
        others = [n for n in netnames if n != cur]
        if others:
            cands.append((k, rng.choice(others)))
    for k, tgt in _sample(cands, cap, rng):
        old_eff = board.effective_net(board.pads[k][0], _shared=shared)
        b = board.clone()
        b.pads[k] = [raw_by_norm[tgt]]
        add("pad_net_changed", f"board pad {k[0]}.{k[1]}: net {old_eff} -> {tgt}", b, pad=k, old_net=old_eff, new_net=tgt)
    for k in _sample(numbered, cap, rng):
        old_eff = board.effective_net(board.pads[k][0], _shared=shared)
        b = board.clone()
        b.pads[k] = [None]
        add("pad_net_cleared", f"board pad {k[0]}.{k[1]}: net {old_eff} removed", b, pad=k, old_net=old_eff)
    swaps = []
    for i, a in enumerate(numbered):
        for c in numbered[i + 1:]:
            if a[0] == c[0] and board.effective_net(board.pads[a][0], _shared=shared) != board.effective_net(board.pads[c][0], _shared=shared):
                swaps.append((a, c))
    for a, c in _sample(swaps, cap, rng):
        b = board.clone()
        b.pads[a], b.pads[c] = board.pads[c], board.pads[a]
        add("pad_swap", f"board pads {a[0]}.{a[1]} and {c[0]}.{c[1]} exchange nets", b, a=a, c=c)
    refs = sorted({r for r, _ in numbered})
    for r in _sample(refs, cap, rng):
        b = board.clone()
        del b.footprints[r]
        b.values.pop(r, None)
        b.descriptions.pop(r, None)
        b.descr.pop(r, None)
        b.tags.pop(r, None)
        b.evidence.pop(r, None)
        b.pads = {k: v for k, v in b.pads.items() if k[0] != r}
        b.pad_meta = {k: v for k, v in b.pad_meta.items() if k[0] != r}
        add("board_footprint_removed", f"remove footprint {r} from the board", b, ref=r)
    for k in _sample(numbered, cap, rng):
        b = board.clone()
        del b.pads[k]
        b.pad_meta.pop(k, None)
        add("pad_removed", f"remove board pad {k[0]}.{k[1]}", b, pad=k)
    return out


GENUINE, EQUIVALENT, INVALID, IGNORED = "genuine", "equivalent", "invalid", "ignored"

# Explicit allow-list of stock KiCad non-polar symmetric two-terminal symbols and their expected description family.
# Equivalence is NEVER inferred from reference prefix or library nickname alone: a stock symbol also requires
# a stock KiCad library URI in (libraries ...) and a consistent matching (libparts ...) entry (2 passive symmetric
# pins and a matching non-polar description), or an explicit ``symmetric: true`` in the spec with no contradictions.
_STOCK_SYMBOL_FAMILY = {
    ("Device", "R"): "resistor",
    ("Device", "R_Small"): "resistor",
    ("Device", "R_US"): "resistor",
    ("Device", "R_Small_US"): "resistor",
    ("Device", "C"): "capacitor",
    ("Device", "C_Small"): "capacitor",
    ("Device", "L"): "inductor",
    ("Device", "L_Small"): "inductor",
    ("Device", "FerriteBead"): "ferrite",
    ("Device", "FerriteBead_Small"): "ferrite",
}
SYMMETRIC_STOCK_SYMBOLS = frozenset(_STOCK_SYMBOL_FAMILY)

_STOCK_LIB_PREFIX = re.compile(
    r"^(?:\$\{KICAD[0-9]*_SYMBOL_DIR\}"
    r"|/usr/(?:local/)?share/kicad/symbols"
    r"|/Applications/KiCad/KiCad\.app/Contents/SharedSupport/symbols"
    r"|[A-Za-z]:/Program Files/KiCad/(?:[0-9.]+/)?share/kicad/symbols)$"
)

# ---- Positive (structured) evidence. Equivalence is established ONLY by these allow-lists; anything they do not
# recognise is genuine. Free text (values, descriptions, keywords, board descr / tags, footprint names, libpart names)
# can only DEFEAT equivalence (see _polarity_words), never establish it.

# Stock KiCad non-polar footprint families, per symbol family. The library nickname must be the stock one and the name
# must belong to a non-polar family (CP_*, C_Elec_*, C_Radial_*, C_Trimmer_*, tantalum libraries ... are NOT listed).
_FP_TAIL = r"(?:_[A-Za-z0-9.\-]+)*"
_STOCK_FP_FAMILY = {
    "resistor": re.compile(r"^(?:Resistor_SMD:R_[0-9]{4}_[0-9]{4}Metric" + _FP_TAIL
                           + r"|Resistor_THT:R_Axial_[A-Za-z0-9.\-]+" + _FP_TAIL + r")\Z"),
    "capacitor": re.compile(r"^(?:Capacitor_SMD:C_[0-9]{4}_[0-9]{4}Metric" + _FP_TAIL
                            + r"|Capacitor_THT:C_(?:Disc|Rect|Axial)_[A-Za-z0-9.\-]+" + _FP_TAIL + r")\Z"),
    "inductor": re.compile(r"^(?:Inductor_SMD:L_[0-9]{4}_[0-9]{4}Metric" + _FP_TAIL
                           + r"|Inductor_THT:L_Axial_[A-Za-z0-9.\-]+" + _FP_TAIL + r")\Z"),
}
_STOCK_FP_FAMILY["ferrite"] = _STOCK_FP_FAMILY["inductor"]

# Stock symbol descriptions: every word must come from the family's vocabulary and the family word must be present.
# (KiCad 6.0-10.0: "Resistor", "Resistor, small symbol", "Resistor, US symbol", "Resistor, small US symbol",
# "Unpolarized capacitor", "Unpolarized capacitor, small symbol", "Inductor", "Inductor, small symbol",
# "Ferrite bead", "Ferrite bead, small symbol".) An edited or unknown description is not positive evidence.
_DESC_VOCAB = {
    "resistor": ("resistor", frozenset({"resistor", "small", "us", "symbol"})),
    "capacitor": ("capacitor", frozenset({"unpolarized", "unpolarised", "capacitor", "small", "symbol"})),
    "inductor": ("inductor", frozenset({"inductor", "small", "symbol"})),
    "ferrite": ("ferrite", frozenset({"ferrite", "bead", "small", "symbol"})),
}

# Stock keyword and footprint-filter allow-lists (KiCad 10.0.8 Device library: ki_keywords / ki_fp_filters of the
# allow-listed symbols). A keywords copy must use only these words (case-insensitive); a footprint-filter copy must use
# only these filters. A filter that selects polarised footprints ("CP_*") or anything else unlisted gives no positive
# evidence, so the swap stays genuine.
_KEYWORD_VOCAB = {
    "resistor": frozenset({"r", "res", "resistor"}),
    "capacitor": frozenset({"cap", "capacitor"}),
    "inductor": frozenset({"inductor", "choke", "coil", "reactor", "magnetic"}),
    "ferrite": frozenset({"l", "ferrite", "bead", "inductor", "filter"}),
}
_FP_FILTERS = {
    "resistor": frozenset({"R_*"}),
    "capacitor": frozenset({"C_*"}),
    "inductor": frozenset({"Choke_*", "*Coil*", "Inductor_*", "L_*"}),
    "ferrite": frozenset({"Inductor_*", "L_*", "*Ferrite*"}),
}
# Stock libpart Reference field (the reference prefix) per family.
_REF_PREFIX = {"resistor": "R", "capacitor": "C", "inductor": "L", "ferrite": "FB"}

# ---- Defeating (free-text) evidence: words that indicate polarity or asymmetry. Text is split into words on anything
# that is not a letter or digit (underscores, hyphens, punctuation, whitespace) and again on camelCase / letter-digit
# boundaries; matching is case-insensitive (casefold). A word equal to one of _POLAR_WORDS or starting with one of
# _POLAR_STEMS defeats equivalence. Ambiguous text such as "non-polarized" is split and therefore DEFEATS (fails safe).
_POLAR_WORDS = frozenset({
    "pol", "polar", "cpol", "cp", "elec", "elko", "tant", "led", "leds", "tvs", "edlc", "solar", "plus", "minus",
    "pos", "neg", "positive", "negative", "bat", "batt", "k", "a",
})
_POLAR_STEMS = ("polari", "electrolyt", "tantal", "niob", "supercap", "ultracap", "diode", "zener", "schottky", "rectif",
                "varactor", "varicap", "batter", "buzzer", "photodiod", "anod", "cathod")
# "k" and "a" are only polarity words in PIN names (cathode / anode); in other text they are ordinary letters.
_PIN_ONLY_WORDS = frozenset({"k", "a"})
_CHUNK = re.compile(r"[^\W_]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+|[^\W\d_]+")
_POLAR_LIBPART = re.compile(
    r"^(?:C_Polari[sz]ed(?:_|$)|CP(?:[0-9_]|$)|D(?:_|$)|LED(?:_|$)"
    r"|Battery(?:_|$)|Buzzer(?:_|$)|Photodiode(?:_|$)|Zener(?:_|$)|Schottky(?:_|$)|Solar_Cell(?:_|$))"
)
_POLAR_LIB = re.compile(r"^(?:Diode|LED)(?:_|$)")
_POLAR_PIN_NAME = re.compile(
    r"^(?:\+|-|−|–|A|K|a|k|v\+|V\+|v-|V-|v−|V−)$"
    r"|^(?i:anode|cathode|pos|positive|neg|negative|plus|minus|vcc|vdd|gnd|vss|in|out|input|output|g|d|s|b|c|e)$"
)


def _words(text: str) -> set:
    """Case-folded words of ``text``: every maximal letter/digit run, plus its camelCase / letter-digit pieces."""
    out: set = set()
    for chunk in _CHUNK.findall(text):
        out.add(chunk.casefold())
        for piece in _CAMEL.findall(chunk):
            out.add(piece.casefold())
    return out


def _polarity_words(text: str | None, *, pin: bool = False) -> list:
    """The polarity / asymmetry words found in ``text`` (empty list = none found)."""
    if not text:
        return []
    found = []
    for w in sorted(_words(text)):
        if w in _PIN_ONLY_WORDS and not pin:
            continue
        if w in _POLAR_WORDS or w.startswith(_POLAR_STEMS):
            found.append(w)
    return found


def _plain_words(text: str) -> set:
    return {w.casefold() for w in _CHUNK.findall(text)}


def _stock_description_ok(family: str, text: str | None, *, required: bool) -> bool:
    """True if ``text`` uses only the stock description vocabulary of ``family`` (and names the family when required)."""
    if not text:
        return not required
    must, vocab = _DESC_VOCAB[family]
    ws = _plain_words(text)
    return bool(ws) and ws <= vocab and (must in ws or not required)


def _is_stock_library_uri(lib: str, uri: str | None) -> bool:
    """True only when ``uri`` points directly to the stock KiCad symbol library ``{lib}.kicad_sym`` (or ``.lib``)."""
    if not uri or ".." in uri:
        return False
    norm = uri.replace("\\", "/")
    prefix, sep, fname = norm.rpartition("/")
    if not sep or fname not in (f"{lib}.kicad_sym", f"{lib}.lib"):
        return False
    return bool(_STOCK_LIB_PREFIX.match(prefix))


def _norm_pin_name(name: str, pin_num: str | None = None) -> str:
    """KiCad's "no name" forms (``""``, ``"~"``, ``"~{}"``) map to ``""``; a ``_<pin number>`` suffix (KiCad's
    de-duplication of repeated names) is removed. No stripping or case-folding."""
    s = name
    if pin_num and s.endswith(f"_{pin_num}"):
        s = s[: -(len(pin_num) + 1)]
    if s.startswith("~{") and s.endswith("}"):
        s = s[2:-1]
    return "" if s in ("", "~") else s


def _evidence_copies(design: Design, board: Board | None, spec: Spec | None, ref: str) -> list:
    """EVERY metadata copy of ``ref`` that the accepted records carry, as (source, kind, text), non-empty only.

    One path for all inputs: the netlist comp record (value, footprint and ``Part.evidence``: direct description and
    datasheet, libsource description, every field and property except the sheet name / file), its matching libpart
    (``LibPart.evidence``: description, docs, every field, footprint filters; the libpart's Value / Footprint /
    Reference fields get the kinds ``lib_value`` / ``lib_footprint`` / ``lib_reference``), the board footprint (its
    name and ``Board.evidence``: every property except Reference, fp_text value / user, descr, tags) and the
    specification (``spec_value`` / ``spec_footprint``). Models built directly in code without the readers fall back to
    the joined ``description`` / ``keywords`` / board text fields.
    """
    out: list = []
    part = design.parts.get(ref)
    if part is not None:
        out.append(("netlist footprint", "footprint", part.footprint))
        out.append(("netlist value", "value", part.value))
        if part.evidence:
            out.extend(part.evidence)
        else:
            out.append(("netlist description", "description", part.description))
            out.append(("netlist keywords", "keywords", part.keywords))
        lp = design.libparts.get((part.lib, part.libpart)) if part.lib and part.libpart else None
        if lp is not None:
            lib_kinds = {"value": "lib_value", "footprint": "lib_footprint", "reference": "lib_reference"}
            if lp.evidence:
                out.extend((src, lib_kinds.get(kind, kind), txt) for src, kind, txt in lp.evidence)
            else:
                out.append(("libpart description", "description", lp.description))
    if board is not None and ref in board.footprints:
        out.append(("board footprint", "footprint", board.footprints[ref]))
        if ref in board.evidence:
            out.extend(board.evidence[ref])
        else:
            out += [("board value", "value", board.values.get(ref)),
                    ("board description", "description", board.descriptions.get(ref)),
                    ("board descr", "text", board.descr.get(ref)), ("board tags", "text", board.tags.get(ref))]
    if spec is not None and ref in spec.parts:
        out.append(("spec value", "spec_value", spec.parts[ref].get("value")))
        out.append(("spec footprint", "spec_footprint", spec.parts[ref].get("footprint")))
    return [(src, kind, txt) for src, kind, txt in out if isinstance(txt, str) and txt]


def _stock_copy_conflicts(family: str, lp, part, copies: list) -> list:
    """Every way the collected copies disagree with the stock non-polar evidence of ``family`` (empty list = none).

    Allow-list rules: all description copies are one identical text in the family's stock vocabulary, and at least one
    comes from the libpart; all keyword copies are one identical text of stock keywords; every footprint-filter copy is
    the same set of stock filters; all footprint copies (netlist comp, its fields / properties, board name and
    properties) are one identical footprint in the stock non-polar family; a libpart default footprint is in that family;
    the spec footprint equals the netlist footprint or its name part; the libpart Value field is the symbol name and its
    Reference field the stock prefix. Values (netlist, board, spec), datasheets and other free text have no stock form:
    they are not equivalence evidence and are covered by the polarity veto only (a netlist / board value difference is
    a value-parity question, which the board check does not compare).
    """
    by_kind: dict = {}
    for src, kind, txt in copies:
        by_kind.setdefault(kind, []).append((src, txt))
    bad: list = []

    def disagree(kind: str, label: str) -> bool:
        texts = by_kind.get(kind, [])
        if len({t for _, t in texts}) > 1:
            bad.append(f"{label} copies disagree ({'; '.join(f'{s} {t!r}' for s, t in texts)})")
            return True
        return False

    descs = by_kind.get("description", [])
    if not disagree("description", "description"):
        if not any(src.startswith("libpart") for src, _ in descs):
            bad.append("no libpart description, so there is no stock description evidence")
        for src, txt in descs[:1]:
            if not _stock_description_ok(family, txt, required=True):
                bad.append(f"{src} {txt!r} is not a recognised stock {family} description")
    if not disagree("keywords", "keywords"):
        for src, txt in by_kind.get("keywords", [])[:1]:
            if not _plain_words(txt) <= _KEYWORD_VOCAB[family]:
                bad.append(f"{src} {txt!r} is not in the stock {family} keyword vocabulary")
    filter_sets = [(src, txt, frozenset(txt.split())) for src, txt in by_kind.get("fp_filters", [])]
    if len({fs for _, _, fs in filter_sets}) > 1:
        bad.append(f"footprint filter copies disagree ({'; '.join(f'{s} {t!r}' for s, t, _ in filter_sets)})")
    for src, txt, fs in filter_sets:
        if not fs <= _FP_FILTERS[family]:
            bad.append(f"{src} {txt!r} selects footprints outside the stock {family} filters "
                       f"({' '.join(sorted(_FP_FILTERS[family]))})")
    fp_re = _STOCK_FP_FAMILY[family]
    if not disagree("footprint", "footprint"):
        for src, txt in by_kind.get("footprint", [])[:1]:
            if not fp_re.match(txt):
                bad.append(f"{src} {txt!r} is not in the stock non-polar {family} footprint families")
    for src, txt in by_kind.get("lib_footprint", []):
        if not fp_re.match(txt):
            bad.append(f"{src} {txt!r} is not in the stock non-polar {family} footprint families")
    for src, txt in by_kind.get("spec_footprint", []):
        nfp = part.footprint or ""
        if txt not in (nfp, nfp.split(":", 1)[-1]):
            bad.append(f"{src} {txt!r} differs from the netlist footprint {nfp!r}")
    for src, txt in by_kind.get("lib_value", []):
        if txt != lp.part:
            bad.append(f"{src} {txt!r} is not the stock symbol name {lp.part!r}")
    for src, txt in by_kind.get("lib_reference", []):
        if txt != _REF_PREFIX[family]:
            bad.append(f"{src} {txt!r} is not the stock reference prefix {_REF_PREFIX[family]!r}")
    return bad


def _assess_passive_equivalence(design: Design, board: Board | None, spec: Spec | None, ref: str) -> tuple[bool, str]:
    """Decide whether swapping the two terminals of ``ref`` is positively and consistently established as symmetric.

    Returns ``(is_equivalent, reason)``. The design fails safe: equivalence needs POSITIVE structured evidence, and
    anything missing, unknown or contradictory makes the swap genuine. Every metadata copy is collected through one
    path (``_evidence_copies``), so no accepted record is left out.

    Positive evidence (one of):
      * spec ``symmetric: true`` (an explicit human declaration), or
      * ALL of: a ``libsource`` in ``SYMMETRIC_STOCK_SYMBOLS``; ``(libraries ...)`` mapping that nickname to a stock
        KiCad library URI; a matching ``(libparts ...)`` entry with exactly two pins whose numbers equal the netlist's,
        both of type exactly ``passive`` and both unnamed (``""`` / ``"~"``); and EVERY collected copy consistent with
        the stock non-polar evidence of the symbol's family (``_stock_copy_conflicts``: identical copies, each in the
        stock allow-list of descriptions, keywords, footprint filters and non-polar footprints). A part with no
        footprint has no positive footprint evidence.
    Defeating evidence (any one makes the swap genuine, whatever the positive evidence, ``symmetric: true`` included):
      * spec ``symmetric: false`` / ``polarized: true``; a part that is not exactly two pins (pads) on both sides;
      * a polarity / asymmetry word (see ``_polarity_words``) in ANY collected copy (``_evidence_copies``), or a
        polarised symbol name;
      * node / board pad ``pinfunction`` / ``pintype``: non-passive types, polarity names, differing names, several
        different definitions of one pin, or a board pad whose metadata differs from the netlist node's; libpart pin
        count, types or names.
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
    copies = _evidence_copies(design, board, spec, ref)
    for src, _kind, txt in copies:
        ws = _polarity_words(txt)
        if ws:
            polar.append(f"{src} {txt!r} (polarity word(s) {', '.join(ws)})")

    lp = None
    sym_label = None
    if part is not None:
        sym_label = f"{part.lib}:{part.libpart}" if part.lib and part.libpart else (part.libpart or part.lib)
        ws = _polarity_words(sym_label)
        if ws:
            polar.append(f"netlist symbol {sym_label!r} (polarity word(s) {', '.join(ws)})")
        if (part.lib and _POLAR_LIB.match(part.lib)) or (part.libpart and _POLAR_LIBPART.match(part.libpart)):
            polar.append(f"netlist symbol {sym_label!r}")
        if part.lib and part.libpart:
            lp = design.libparts.get((part.lib, part.libpart))

    lp_names: tuple = ()
    if lp is not None:
        if lp.pins:
            if len(lp.pins) != 2:
                polar.append(f"libpart defines {len(lp.pins)} pins (expected 2)")
            else:
                lp_nums = {p.num for p in lp.pins}
                if lp_nums != design_pins:
                    polar.append(f"libpart pin numbers {sorted(lp_nums)!r} do not match netlist pins {sorted(design_pins)!r}")
                for p in lp.pins:
                    if p.pin_type != "passive":
                        polar.append(f"libpart pin {p.num} has non-passive type {p.pin_type!r}")
                n1 = _norm_pin_name(lp.pins[0].name)
                n2 = _norm_pin_name(lp.pins[1].name)
                lp_names = (n1, n2)
                if _POLAR_PIN_NAME.match(n1) or _POLAR_PIN_NAME.match(n2) \
                        or _polarity_words(n1, pin=True) or _polarity_words(n2, pin=True):
                    polar.append(f"libpart polarised pin names ({lp.pins[0].name!r}, {lp.pins[1].name!r})")
                elif n1 != n2:
                    polar.append(f"libpart asymmetric pin names ({lp.pins[0].name!r}, {lp.pins[1].name!r})")

    p1_num, p2_num = sorted(design_pins)
    named_functions: list[str] = []

    def check_pin_labels(src: str, fn1: str, pt1: str, fn2: str, pt2: str) -> None:
        """Polarity / asymmetry evidence in the (pinfunction, pintype) pair of each terminal from one source."""
        if pt1 and pt1 != "passive":
            polar.append(f"{src} {ref}.{p1_num} pintype {pt1!r}")
        if pt2 and pt2 != "passive":
            polar.append(f"{src} {ref}.{p2_num} pintype {pt2!r}")
        if fn1 or fn2:
            c1 = _norm_pin_name(fn1, p1_num)
            c2 = _norm_pin_name(fn2, p2_num)
            if c1 or c2:
                named_functions.append(f"{src} ({fn1!r}, {fn2!r})")
            if _POLAR_PIN_NAME.match(c1) or _POLAR_PIN_NAME.match(c2) \
                    or _polarity_words(c1, pin=True) or _polarity_words(c2, pin=True):
                polar.append(f"{src} polarised pin functions ({fn1!r}, {fn2!r})")
            elif c1 != c2:
                polar.append(f"{src} asymmetric pin functions ({fn1!r}, {fn2!r})")

    def single(src: str, num: str, entries) -> tuple:
        """The one (pinfunction, pintype) pair of a terminal; several different pairs are an ambiguous definition."""
        distinct = list(dict.fromkeys(entries))
        if len(distinct) > 1:
            polar.append(f"{src} {ref}.{num} is defined more than once with different pinfunction/pintype {distinct!r}")
            for fn, pt in distinct:   # every occurrence is still checked for explicit polarity labels
                check_pin_labels(f"{src} (one occurrence)", fn, pt, "", "")
        return distinct[0] if distinct else ("", "")

    net1 = single("node", p1_num, design.pin_meta.get((ref, p1_num), ()))
    net2 = single("node", p2_num, design.pin_meta.get((ref, p2_num), ()))
    check_pin_labels("node", net1[0], net1[1], net2[0], net2[1])

    if board is not None and ref in board.footprints:
        pad1 = single("board pad", p1_num, board.pad_meta.get((ref, p1_num), ()))
        pad2 = single("board pad", p2_num, board.pad_meta.get((ref, p2_num), ()))
        check_pin_labels("board pad", pad1[0], pad1[1], pad2[0], pad2[1])
        for num, nm, bm in ((p1_num, net1, pad1), (p2_num, net2, pad2)):
            # A board pad that carries metadata must carry exactly the netlist node's (KiCad copies it on update).
            if bm != ("", "") and bm != nm:
                polar.append(f"netlist node and board pad {ref}.{num} disagree on pinfunction/pintype ({nm!r} vs {bm!r})")

    if polar:
        if stock_sym or spec_sym:
            return False, f"polarity/asymmetry evidence for {ref} conflicts ({'; '.join(polar)}); treated as genuine"
        return False, f"{ref} is polarised ({'; '.join(polar)})"

    if spec_sym:
        return True, ""

    if not stock_sym:
        if sym_label:
            return False, f"symbol {sym_label!r} for {ref} is not in the symmetric non-polar allow-list and spec does not set symmetric=true"
        return False, f"missing stock symmetric symbol or spec symmetric=true for {ref}; treated as genuine"

    # Stock symbol: every piece of positive evidence must be present and recognised, and every copy must agree.
    family = _STOCK_SYMBOL_FAMILY[(part.lib, part.libpart)]
    lib_uri = design.libraries.get(part.lib)
    if not _is_stock_library_uri(part.lib, lib_uri):
        if lib_uri is None:
            return False, f"missing (libraries ...) entry for {part.lib!r} on {ref}; library nickname alone does not establish stock identity"
        return False, f"library {part.lib!r} for {ref} maps to non-stock URI {lib_uri!r}; treated as genuine"
    if lp is None:
        return False, f"missing matching (libparts ...) entry for {sym_label!r} on {ref}; treated as genuine"
    if not lp.pins:
        return False, f"matching (libparts ...) entry for {sym_label!r} on {ref} has no pin definitions; treated as genuine"
    if lp_names != ("", ""):
        return False, f"libpart pins of {sym_label!r} on {ref} are named {lp_names!r}; stock symmetric pins are unnamed; treated as genuine"
    if named_functions:
        return False, f"named pin functions on {ref} ({'; '.join(named_functions)}); stock symmetric pins are unnamed; treated as genuine"
    if not part.footprint:
        return False, f"{ref} has no footprint, so there is no positive stock non-polar footprint evidence; treated as genuine"
    conflicts = _stock_copy_conflicts(family, lp, part, copies)
    if conflicts:
        return False, (f"metadata of {ref} is not consistent with stock {sym_label!r} non-polar evidence "
                       f"({'; '.join(conflicts)}); treated as genuine")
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


def _board_effective_pads(board: Board) -> dict:
    sh = board.shared_unconnected_nets()
    return {k: [board.effective_net(n, _shared=sh) for n in nets] for k, nets in board.pads.items()}


def _verify_mutant(design: Design, board: Board | None, m: Mutant) -> str | None:
    """Recompute effective connectivity and verify the mutant's exact change matches its stated operator.

    Returns ``None`` when valid, or an explanation string if the mutant diverges from its description.
    """
    meta = m.meta or {}
    if m.design is not None:
        d = m.design
        if d.parts == design.parts and d.pins == design.pins:
            return "the mutation left the netlist model unchanged"
        if not meta:
            return None
        base_conn = design.connected_pins()
        mut_conn = d.connected_pins()
        base_nets = design.nets()
        mut_nets = d.nets()
        mut_part = frozenset(mut_nets.values())
        op = m.operator
        if op == "pin_swap":
            a, b = meta["a"], meta["b"]
            if d.parts != design.parts:
                return "pin_swap unexpectedly modified parts"
            if set(mut_conn) != set(base_conn):
                return "pin_swap changed the set of connected pins"
            if base_conn.get(a) == base_conn.get(b) or mut_conn.get(a) != base_conn.get(b) or mut_conn.get(b) != base_conn.get(a):
                return f"pin_swap did not exchange effective nets of {a[0]}.{a[1]} and {b[0]}.{b[1]}"
            if any(mut_conn[p] != base_conn[p] for p in base_conn if p not in (a, b)):
                return "pin_swap altered the effective net of an unrelated pin"
        elif op == "pin_moved":
            pin, src_net, tgt_net = meta["pin"], meta["src_net"], meta["tgt_net"]
            if d.parts != design.parts:
                return "pin_moved unexpectedly modified parts"
            if set(mut_conn) != set(base_conn):
                return f"moving {pin[0]}.{pin[1]} changed the set of connected pins"
            if mut_conn.get(pin) != tgt_net:
                return f"moving {pin[0]}.{pin[1]} did not place it on effective net {tgt_net}"
            exp_nets = {k: set(v) for k, v in base_nets.items()}
            exp_nets[src_net].discard(pin)
            if not exp_nets[src_net]:
                del exp_nets[src_net]
            exp_nets[tgt_net].add(pin)
            if mut_part != frozenset(frozenset(v) for v in exp_nets.values()):
                return f"moving {pin[0]}.{pin[1]} produced a different effective connectivity partition than described"
            if any(mut_conn[p] != base_conn[p] for p in base_conn if p not in base_nets[src_net]):
                return "pin_moved altered an unrelated net"
        elif op == "pin_open":
            pin, src_net = meta["pin"], meta["src_net"]
            if d.parts != design.parts:
                return "pin_open unexpectedly modified parts"
            if set(mut_conn) != set(base_conn) - {pin}:
                return f"opening {pin[0]}.{pin[1]} changed connectivity for pins other than {pin[0]}.{pin[1]}"
            exp_nets = {k: set(v) for k, v in base_nets.items()}
            exp_nets[src_net].discard(pin)
            if not exp_nets[src_net]:
                del exp_nets[src_net]
            if mut_part != frozenset(frozenset(v) for v in exp_nets.values()):
                return f"opening {pin[0]}.{pin[1]} produced a different effective connectivity partition than described"
        elif op == "nets_merged":
            net_a, net_b = meta["net_a"], meta["net_b"]
            if d.parts != design.parts:
                return "nets_merged unexpectedly modified parts"
            if set(mut_conn) != set(base_conn) or len(mut_nets) != len(base_nets) - 1:
                return f"merging {net_b} into {net_a} did not reduce effective net count by one"
            exp_nets = {k: set(v) for k, v in base_nets.items() if k not in (net_a, net_b)}
            exp_nets[net_a] = set(base_nets[net_a]) | set(base_nets[net_b])
            if mut_part != frozenset(frozenset(v) for v in exp_nets.values()):
                return f"merging {net_b} into {net_a} produced a different effective connectivity partition"
        elif op == "net_split":
            net, moved, new_net = meta["net"], frozenset(meta["moved"]), meta["new_net"]
            stayed = base_nets[net] - moved
            if d.parts != design.parts:
                return "net_split unexpectedly modified parts"
            if not moved or not stayed:
                return f"split of {net} did not produce two non-empty pin groups"
            if set(mut_conn) != set(base_conn) or len(mut_nets) != len(base_nets) + 1:
                return f"splitting {net} did not produce two effective groups from {net}"
            exp_groups = [v for k, v in base_nets.items() if k != net] + [moved, stayed]
            if mut_part != frozenset(exp_groups) or mut_nets.get(new_net) != moved:
                return f"splitting {net} produced a different effective connectivity partition"
        elif op == "value_changed":
            ref, old_val, new_val = meta["ref"], meta["old_val"], meta["new_val"]
            if mut_conn != base_conn:
                return "value_changed unexpectedly modified connectivity"
            if set(d.parts) != set(design.parts):
                return "value_changed unexpectedly modified part set"
            for r in design.parts:
                if r == ref:
                    continue
                if d.parts[r] != design.parts[r]:
                    return f"value_changed modified unrelated part {r}"
            if new_val is None or new_val == old_val or values_equal(old_val, new_val):
                return f"value_changed on {ref} did not produce a distinct value"
            q_old = normalise_quantity(old_val)
            if q_old is not None:
                if len(new_val) > _MAX_TEXT_LEN:
                    return f"value_changed on {ref} produced a {len(new_val)}-character value exceeding the {_MAX_TEXT_LEN}-character normaliser limit"
                q_new = normalise_quantity(new_val)
                if q_new is None:
                    return f"value_changed on {ref} produced {new_val!r}, which does not parse as a valid quantity"
                if q_new.unit != q_old.unit or q_new.value == q_old.value:
                    return f"value_changed on {ref} changed unit or failed to change quantity magnitude"
        elif op == "footprint_changed":
            ref, old_fp, new_fp = meta["ref"], meta["old_fp"], meta["new_fp"]
            if mut_conn != base_conn or set(d.parts) != set(design.parts):
                return "footprint_changed unexpectedly modified connectivity or parts"
            if new_fp == old_fp or d.parts[ref].footprint != new_fp:
                return f"footprint_changed on {ref} did not change footprint"
        elif op == "part_removed":
            ref = meta["ref"]
            if set(d.parts) != set(design.parts) - {ref}:
                return f"part_removed did not remove only {ref}"
            if any(d.parts[r] != design.parts[r] for r in d.parts):
                return "part_removed modified another part"
            if set(mut_conn) != {p for p in base_conn if p[0] != ref}:
                return f"removing {ref} changed connectivity of pins on other parts"
            exp_groups = []
            for pins in base_nets.values():
                rem = frozenset(p for p in pins if p[0] != ref)
                if rem:
                    exp_groups.append(rem)
            if mut_part != frozenset(exp_groups):
                return f"removing {ref} produced a different effective connectivity partition"
        elif op == "part_added":
            ref, net_a, net_b = meta["ref"], meta["net_a"], meta["net_b"]
            if set(d.parts) != set(design.parts) | {ref}:
                return f"part_added did not add only {ref}"
            if set(mut_conn) != set(base_conn) | {(ref, "1"), (ref, "2")}:
                return f"part_added did not connect exactly {ref}.1 and {ref}.2"
            if mut_conn[(ref, "1")] != net_a or mut_conn[(ref, "2")] != net_b:
                return f"part_added did not bridge {net_a} and {net_b}"
            if any(mut_conn[p] != base_conn[p] for p in base_conn):
                return "part_added altered effective nets of existing pins"
        return None

    if m.board is not None and board is not None:
        b = m.board
        if b.pads == board.pads and b.footprints == board.footprints:
            return "the mutation left the board model unchanged"
        if not meta:
            return None
        eff_base = _board_effective_pads(board)
        eff_mut = _board_effective_pads(b)
        op = m.operator
        if op == "pad_net_changed":
            pad, old_net, new_net = meta["pad"], meta["old_net"], meta["new_net"]
            if b.footprints != board.footprints or set(b.pads) != set(board.pads):
                return "pad_net_changed unexpectedly modified footprints or pad set"
            if eff_mut.get(pad) != [new_net] or new_net == old_net:
                return f"pad_net_changed on {pad[0]}.{pad[1]} did not set effective net to {new_net}"
            other_diff = [k for k in eff_base if k != pad and eff_mut.get(k) != eff_base[k]]
            if other_diff:
                ks = ", ".join(f"{r}.{n}" for r, n in sorted(other_diff))
                return f"changing board pad {pad[0]}.{pad[1]} also altered effective net on {ks}"
        elif op == "pad_net_cleared":
            pad, old_net = meta["pad"], meta["old_net"]
            if b.footprints != board.footprints or set(b.pads) != set(board.pads):
                return "pad_net_cleared unexpectedly modified footprints or pad set"
            if eff_mut.get(pad) != [None] or old_net is None:
                return f"pad_net_cleared on {pad[0]}.{pad[1]} did not clear its effective net"
            other_diff = [k for k in eff_base if k != pad and eff_mut.get(k) != eff_base[k]]
            if other_diff:
                ks = ", ".join(f"{r}.{n}" for r, n in sorted(other_diff))
                return f"clearing board pad {pad[0]}.{pad[1]} also altered effective net on {ks}"
        elif op == "pad_swap":
            a, c = meta["a"], meta["c"]
            if b.footprints != board.footprints or set(b.pads) != set(board.pads):
                return "pad_swap unexpectedly modified footprints or pad set"
            if eff_base.get(a) == eff_base.get(c) or eff_mut.get(a) != eff_base.get(c) or eff_mut.get(c) != eff_base.get(a):
                return f"pad_swap did not exchange effective nets of {a[0]}.{a[1]} and {c[0]}.{c[1]}"
            other_diff = [k for k in eff_base if k not in (a, c) and eff_mut.get(k) != eff_base[k]]
            if other_diff:
                ks = ", ".join(f"{r}.{n}" for r, n in sorted(other_diff))
                return f"swapping board pads {a[0]}.{a[1]} and {c[0]}.{c[1]} also altered effective net on {ks}"
        elif op == "board_footprint_removed":
            ref = meta["ref"]
            if set(b.footprints) != set(board.footprints) - {ref} or set(b.pads) != {k for k in board.pads if k[0] != ref}:
                return f"board_footprint_removed did not remove only {ref}"
            other_diff = [k for k in eff_mut if eff_mut[k] != eff_base[k]]
            if other_diff:
                ks = ", ".join(f"{r}.{n}" for r, n in sorted(other_diff))
                return f"removing footprint {ref} also altered effective net on {ks}"
        elif op == "pad_removed":
            pad = meta["pad"]
            if b.footprints != board.footprints or set(b.pads) != set(board.pads) - {pad}:
                return f"pad_removed did not remove only {pad[0]}.{pad[1]}"
            other_diff = [k for k in eff_mut if eff_mut[k] != eff_base[k]]
            if other_diff:
                ks = ", ".join(f"{r}.{n}" for r, n in sorted(other_diff))
                return f"removing board pad {pad[0]}.{pad[1]} also altered effective net on {ks}"
        return None
    return None


def _pin_ignored(spec: Spec, ref: str, pin: str) -> bool:
    return any(fnmatchcase(f"{ref}.{pin}", g) for g in spec.ignore_pins)


def _part_ignored(spec: Spec, ref: str) -> bool:
    return any(fnmatchcase(ref, g) for g in spec.ignore_parts)


def _netlist_uncompared(spec: Spec, p) -> bool:
    """A netlist pin the specification check never looks at by declaration: matched by ``ignore_pins``, or on a part the
    spec does not list (with a clean baseline such a part can only be one exempted by ``ignore_parts``)."""
    return p[0] not in spec.parts or _pin_ignored(spec, p[0], p[1])


def _board_uncompared(spec: Spec, design: Design, k) -> bool:
    """A board pad the pad parity check never looks at (the same exemptions as ``check_board``)."""
    r, num = k
    exempt = r not in spec.parts and _part_ignored(spec, r)
    return r not in design.parts or exempt or _pin_ignored(spec, r, num)


def _netlist_view(spec: Spec, design: Design, cmp_names: bool):
    """The compared pins and their nets (by name when net names are compared, otherwise as a partition, since the
    partition comparison does not see names)."""
    act = {p: n for p, n in design.connected_pins().items() if not _netlist_uncompared(spec, p) and p[0] in design.parts}
    if cmp_names:
        return act
    groups: dict = {}
    for p, n in act.items():
        groups.setdefault(n, set()).add(p)
    return frozenset(frozenset(g) for g in groups.values())


def _design_check_view(spec: Spec, design: Design, cmp_names: bool) -> dict:
    """EVERYTHING ``check_design`` reads from the netlist, as configured: which spec parts are present, which
    non-exempt parts are not in the spec, the raw value / footprint of every part whose value / footprint the spec
    states, and the compared pins (``_netlist_view``). Equal views give identical findings."""
    return {
        "present": frozenset(r for r in spec.parts if r in design.parts),
        "extra": frozenset(r for r in design.parts if r not in spec.parts and not _part_ignored(spec, r)),
        "values": {r: design.parts[r].value or "" for r, sp in spec.parts.items()
                   if sp["value"] is not None and r in design.parts},
        "footprints": {r: design.parts[r].footprint or "" for r, sp in spec.parts.items()
                       if sp["footprint"] is not None and r in design.parts},
        "pins": _netlist_view(spec, design, cmp_names),
    }


def _board_check_view(spec: Spec, design: Design, board: Board) -> dict:
    """EVERYTHING ``check_board`` reads from the board for this (unmutated) netlist: footprints of non-exempt netlist
    parts, non-exempt board-only footprints with a pad carrying a net, and the effective nets of every compared pad."""
    sh = board.shared_unconnected_nets()

    def exempt(r):
        return r not in spec.parts and _part_ignored(spec, r)

    return {
        "footprints": {r: board.footprints.get(r) for r in design.parts if not exempt(r)},
        "extra": frozenset(r for r in board.footprints if r not in design.parts and not exempt(r)
                           and any(n is not None for (rr, _), nets in board.pads.items() if rr == r for n in nets)),
        "pads": {k: tuple(board.effective_net(n, _shared=sh) for n in nets) for k, nets in board.pads.items()
                 if not _board_uncompared(spec, design, k)},
    }


def _first_glob(globs, text: str):
    return next((g for g in globs if fnmatchcase(text, g)), None)


def _part_exclusion(spec: Spec, ref: str) -> str:
    """Why part ``ref`` is outside the netlist comparison (it is not named by the spec), naming the glob that applied."""
    g = _first_glob(spec.ignore_parts, ref)
    return (f"{ref} is not named by the specification and matches ignore_parts {g!r}" if g
            else f"{ref} is not named by the specification")


def _netlist_pin_exclusion(spec: Spec, p) -> str:
    """Which exclusion applies to the uncompared netlist pin ``p`` (see ``_netlist_uncompared``)."""
    if p[0] not in spec.parts:
        return _part_exclusion(spec, p[0])
    return f"{p[0]}.{p[1]} matches ignore_pins {_first_glob(spec.ignore_pins, f'{p[0]}.{p[1]}')!r}"


def _board_pad_exclusion(spec: Spec, design: Design, k) -> str:
    """Which exclusion applies to the uncompared board pad ``k`` (see ``_board_uncompared``)."""
    r, num = k
    if r not in design.parts:
        why = f"{r} is a board-only footprint (not in the netlist), so its pads are not compared with the netlist"
        g = None if r in spec.parts else _first_glob(spec.ignore_parts, r)
        return (f"{why}, and it is not named by the specification and matches ignore_parts {g!r}, so the board check "
                f"does not report it as an extra footprint" if g else why)
    if r not in spec.parts and _first_glob(spec.ignore_parts, r):
        return _part_exclusion(spec, r)
    return f"{r}.{num} matches ignore_pins {_first_glob(spec.ignore_pins, f'{r}.{num}')!r}"


def _pin_list(pins) -> str:
    return ", ".join(f"{r}.{x}" for r, x in sorted(pins))


def _peers(conn: dict, p) -> set:
    n = conn.get(p)
    return set() if n is None else {q for q, m in conn.items() if m == n and q != p}


def _scope_exclusions(design: Design, board: Board | None, m: Mutant, spec: Spec, cmp_names: bool) -> list:
    """The exclusion conditions that actually hide each change of a mutant from the checks, derived from the change
    itself: one entry per changed part, value, footprint, pin net, compared-pin connection or board pad, naming the
    rule (spec does not state it, ignore_parts / ignore_pins glob, board-only footprint, net names not compared) that
    applied. Called at classification time; the ignored reason is rendered from this list."""
    meta, op = m.meta or {}, m.operator
    out: list = []
    if m.design is not None:
        old_parts, new_parts = set(design.parts), set(m.design.parts)
        whole = (old_parts ^ new_parts)
        for r in sorted(new_parts - old_parts):
            choice = meta.get("ref_choice") if op == "part_added" and r == meta.get("ref") else None
            why = _part_exclusion(spec, r)
            if choice is not None and not choice.get("outside", True):
                occ = choice.get("occupied_outside") or []
                if choice.get("exhausted"):
                    why += (f"; every candidate reference the part_added operator may generate "
                            f"({', '.join(_ADD_PREFIXES)}<k>[_n], {len(_ADD_PREFIXES) * _ADD_SUFFIXES} in all) was "
                            f"already used by the netlist, the specification or the board, so the fallback reference "
                            f"{r} was taken")
                elif occ:
                    why += (f"; no candidate reference outside ignore_parts was free ({', '.join(occ)} "
                            f"{'is' if len(occ) == 1 else 'are'} already used by the netlist, the specification or the "
                            f"board), so the first free candidate was taken")
                else:
                    why += (f"; every candidate reference the part_added operator may generate "
                            f"({', '.join(_ADD_PREFIXES)}<k>[_n]) matches ignore_parts {list(spec.ignore_parts)!r}")
            out.append(f"added part {r}: {why}; it and its pins are not compared (the connection it bridges is not "
                       f"examined)")
        for r in sorted(old_parts - new_parts):
            out.append(f"removed part {r}: {_part_exclusion(spec, r)}, so it and its pins are not compared")
        for r in sorted(old_parts & new_parts):
            a, b = design.parts[r], m.design.parts[r]
            for what, va, vb in (("value", a.value, b.value), ("footprint", a.footprint, b.footprint)):
                if va == vb:
                    continue
                if r not in spec.parts:
                    out.append(f"{what} of {r}: {_part_exclusion(spec, r)}, so its {what} is not compared")
                else:
                    out.append(f"{what} of {r}: the specification does not state a {what} for {r}, so no check "
                               f"compares it")
        conn_b, conn_a = design.connected_pins(), m.design.connected_pins()
        changed = sorted(p for p in set(design.pins) | set(m.design.pins)
                         if design.pins.get(p) != m.design.pins.get(p) and p[0] not in whole)
        for p in changed:
            if _netlist_uncompared(spec, p):
                out.append(f"net of {p[0]}.{p[1]} changed: {_netlist_pin_exclusion(spec, p)}, so the pin is not compared")
        connection_changed = False
        compared = sorted(p for p in set(conn_b) | set(conn_a)
                          if p[0] not in whole and not _netlist_uncompared(spec, p))
        for q in compared:
            before, after = _peers(conn_b, q), _peers(conn_a, q)
            gained = {x for x in after - before if x[0] not in whole}
            lost = {x for x in before - after if x[0] not in whole}
            if gained:
                connection_changed = True
                out.append(f"{q[0]}.{q[1]} is newly connected to {_pin_list(gained)}, "
                           f"{'which is' if len(gained) == 1 else 'which are'} excluded from the comparison")
            if lost:
                connection_changed = True
                out.append(f"{q[0]}.{q[1]} is disconnected from {_pin_list(lost)}, "
                           f"{'which is' if len(lost) == 1 else 'which are'} excluded from the comparison")
            if q in changed and not gained and not lost and not cmp_names:
                out.append(f"net of {q[0]}.{q[1]} renamed ({conn_b.get(q)} -> {conn_a.get(q)}) with the same connections; "
                           f"net names are not compared (compare_net_names is off; connectivity is compared as a "
                           f"partition)")
        if connection_changed or any(_netlist_uncompared(spec, p) for p in changed):
            out.append("the connections among compared pins are unchanged")
    elif m.board is not None and board is not None:
        for r in sorted(set(board.footprints) - set(m.board.footprints)):
            if r not in design.parts:
                g = None if r in spec.parts else _first_glob(spec.ignore_parts, r)
                if g:
                    out.append(f"removed footprint {r}: a board-only footprint (not in the netlist) that is not named by "
                               f"the specification and matches ignore_parts {g!r}, so the board check does not report "
                               f"it")
                else:
                    out.append(f"removed footprint {r}: a board-only footprint with no pad carrying a net, which the "
                               f"board check does not report")
            else:
                out.append(f"removed footprint {r}: {_part_exclusion(spec, r)}, so its footprint and pads are not "
                           f"compared")
        removed = set(board.footprints) - set(m.board.footprints)
        eb, em = _board_effective_pads(board), _board_effective_pads(m.board)
        for k in sorted(set(eb) | set(em)):
            if eb.get(k) != em.get(k) and k[0] not in removed:
                out.append(f"board pad {k[0]}.{k[1]} changed: {_board_pad_exclusion(spec, design, k)}")
    return list(dict.fromkeys(out)) or ["it changes nothing that an enabled check reads"]


def _out_of_scope_reason(design: Design, board: Board | None, m: Mutant, spec: Spec, cmp_names: bool) -> str | None:
    """Reason why a mutant lies entirely outside the configured verification scope, or None.

    A mutant is out of scope when everything the checks read, as configured (``_design_check_view`` for netlist
    mutants; ``_board_check_view`` for board mutants, whose netlist is unmutated), is exactly unchanged: by construction
    no check can then report it. This covers ignored pins and parts (``ignore_pins`` / ``ignore_parts``), net-name-only
    changes when net names are not compared, and values / footprints the specification does not state. A mutant that
    changes anything a check reads stays genuine. As a safeguard, ``run_mutation`` keeps any out-of-scope mutant that
    the checks nevertheless flag in the score as genuine.
    """
    if m.design is not None:
        if _design_check_view(spec, design, cmp_names) != _design_check_view(spec, m.design, cmp_names):
            return None
    elif m.board is not None and board is not None:
        if _board_check_view(spec, design, board) != _board_check_view(spec, design, m.board):
            return None
    else:
        return None
    exclusions = _scope_exclusions(design, board, m, spec, cmp_names)
    m.meta["scope_exclusions"] = exclusions   # recorded at classification time; the reason is rendered from it
    return f"out of scope: {'; '.join(exclusions)}; no enabled check reads anything it changes"


def classify_mutant(design: Design, board: Board | None, m: Mutant, spec: Spec | None = None,
                    compare_net_names: bool | None = None) -> tuple:
    """(classification, reason) for one mutant.

    invalid     the mutation left the model unchanged or its effect diverged from its description;
    equivalent  ONLY a ``pin_swap`` (or ``pad_swap``) of the two terminals of a part positively identified as a
                symmetric non-polar two-terminal part (a stock symbol in ``SYMMETRIC_STOCK_SYMBOLS`` or spec
                ``symmetric: true``, with no conflicting polarity evidence) that does not change any property
                compared by an enabled check (such as net names when ``compare_net_names`` is enabled);
    ignored     an otherwise genuine mutant of any operator whose entire effect lies outside the configured verification
                scope: everything the checks read, as configured, is unchanged (see ``_out_of_scope_reason``; ignored
                pins / parts, net-name-only changes with names not compared, values / footprints the spec does not
                state); undetectable by construction and recorded with its reason;
    genuine     every other change (including unknown symbols, solar cells, diodes, polarised parts, missing
                symmetry evidence, and swaps that change compared net names).
    Equivalent, ignored and invalid mutants are listed and left out of the score; an equivalent mutant that the (pin-specific)
    checks flag is reported as a false alarm, not as a detection.
    """
    invalid_reason = _verify_mutant(design, board, m)
    if invalid_reason is not None:
        return INVALID, invalid_reason
    cmp_names = (spec.compare_net_names if spec is not None else False) if compare_net_names is None else bool(compare_net_names)
    cls, reason = _classify_valid(design, board, m, spec, cmp_names)
    if cls == GENUINE and spec is not None:
        ign = _out_of_scope_reason(design, board, m, spec, cmp_names)
        if ign is not None:
            return IGNORED, f"{ign} (not equivalent: {reason})" if reason else ign
    return cls, reason


def _classify_valid(design: Design, board: Board | None, m: Mutant, spec: Spec | None, cmp_names: bool) -> tuple:
    """Genuine or equivalent, for a mutant that is not invalid."""
    if m.design is not None:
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
    avoid = (set(spec.parts) if spec is not None else set()) | (set(board.footprints) if board is not None else set())
    ms = netlist_mutants(design, seed, cap, ignore_parts=spec.ignore_parts if spec is not None else (), avoid=avoid)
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


def _model_changed(design: Design, board: Board | None, m: Mutant) -> bool:
    if m.design is not None:
        return m.design.parts != design.parts or m.design.pins != design.pins
    if m.board is not None and board is not None:
        return m.board.pads != board.pads or m.board.footprints != board.footprints
    return False


def run_mutation(spec: Spec, design: Design, board: Board | None, seed: int = 0, cap: int = 60,
                 compare_net_names=None, on_progress: Callable | None = None) -> dict:
    base = check_design(spec, design, compare_net_names) + (check_board(spec, design, board) if board is not None else [])
    result: dict = {"baseline_clean": not base, "baseline_findings": [f.to_dict() for f in base], "seed": seed,
                    "cap_per_operator": cap, "mutants": [],
                    "skipped_pads": [f"{r}.{n} ({c} physical pads share the number)" for r, n, c in board_skipped(board)] if board is not None else []}
    if base:
        return result
    for m in generate(design, board, seed, cap, spec=spec, compare_net_names=compare_net_names):
        applied = _model_changed(design, board, m)
        fs = evaluate(spec, design, board, m, compare_net_names) if applied else []
        if m.classification == IGNORED and fs:
            # Safeguard: a mutant classified out of scope must be undetectable; if a check flags it, keep it scored.
            m.classification = GENUINE
            m.reason = f"classified out of scope ({m.reason}) but flagged by the checks; kept in the score as genuine"
        result["mutants"].append({"id": m.id, "operator": m.operator, "description": m.description,
                                  "applied": applied, "evaluated": applied,
                                  "detected": bool(fs), "finding_kinds": sorted({f.kind for f in fs}),
                                  "classification": m.classification, "reason": m.reason})
        if on_progress:
            on_progress(m)
    return result


def summarise(result: dict) -> dict:
    """Counts. ``total`` / ``detected`` / ``score`` are for GENUINE mutants only (the meaningful score); equivalent, ignored and
    invalid mutants are listed by name and counted separately. ``all_total`` / ``all_detected`` count every mutant."""
    ms = result["mutants"]
    per: dict = {}
    for m in ms:
        p = per.setdefault(m["operator"], {"all": 0, "total": 0, "detected": 0, "equivalent": 0, "invalid": 0, "ignored": 0})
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
            "ignored": [{"id": m["id"], "description": m["description"], "reason": m["reason"], "detected": m["detected"]}
                        for m in ms if m["classification"] == IGNORED],
            "invalid": [{
                "id": m["id"], "description": m["description"], "reason": m["reason"],
                "applied": m.get("applied", bool(m["detected"])),
                "evaluated": m.get("evaluated", bool(m["detected"])),
                "detected": m["detected"],
                "finding_kinds": list(m.get("finding_kinds", [])),
            } for m in ms if m["classification"] == INVALID]}
