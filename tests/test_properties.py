"""Bounded, deterministic property-based tests (Hypothesis) for sexp, values, and mutate.

Every test uses ``derandomize=True``, ``database=None`` (no untracked cache files), and small example
counts so the suite stays fast and reproducible across runs.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings, strategies as st

from circuitverify import sexp
from circuitverify.model import LoadError, norm_net
from circuitverify.mutate import EQUIVALENT, INVALID, change_value, generate
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.values import format_quantity, normalise_quantity, values_equal
from helpers import make_net, make_pcb, serialize_board, serialize_design

BOUNDED = settings(max_examples=60, derandomize=True, database=None, deadline=None)


# ---------------------------------------------------------------------------
# 1. S-expression parser & readers
# ---------------------------------------------------------------------------

def _kicad_quote(s: str) -> str:
    esc = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return f'"{esc}"'


def _format_tree(tree) -> str:
    parts = []
    for item in tree:
        if isinstance(item, list):
            parts.append(_format_tree(item))
        else:
            parts.append(_kicad_quote(item))
    return "(" + " ".join(parts) + ")"


def _unquote_tree(node):
    return [_unquote_tree(x) if isinstance(x, list) else sexp.uq(x) for x in node]


_SEXP_ATOMS = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), max_codepoint=0x2600),
    min_size=0, max_size=12,
)
_SEXP_TREES = st.recursive(
    st.lists(_SEXP_ATOMS, min_size=1, max_size=4),
    lambda children: st.lists(st.one_of(_SEXP_ATOMS, children), min_size=1, max_size=4),
    max_leaves=12,
)


@BOUNDED
@given(tree=_SEXP_TREES)
def test_sexp_round_trip_arbitrary_trees(tree):
    rendered = _format_tree(tree)
    parsed = sexp.parse(rendered)
    assert _unquote_tree(parsed) == tree


@BOUNDED
@given(raw=st.text(alphabet='() "\\nabc0123x\r\t\n/\\789', min_size=0, max_size=80))
def test_sexp_and_readers_never_crash_on_arbitrary_junk(raw):
    try:
        sexp.parse(raw)
    except sexp.ParseError:
        pass
    try:
        parse_netlist(raw)
    except LoadError:
        pass
    try:
        parse_pcb(raw)
    except LoadError:
        pass


_SAMPLE_NET = make_net(
    {"R1": ("4k7", "Resistor_SMD:R_0603_1608Metric"), "C1": ("100nF", "Capacitor_SMD:C_0603_1608Metric")},
    {"/IN": [("R1", "1"), ("C1", "1")], "GND": [("R1", "2"), ("C1", "2")]},
)
_SAMPLE_PCB = make_pcb(
    {"R1": ("Resistor_SMD:R_0603_1608Metric", {"1": "/IN", "2": "GND"}),
     "C1": ("Capacitor_SMD:C_0603_1608Metric", {"1": "/IN", "2": "GND"})},
    legacy=True,
)


@BOUNDED
@given(cut=st.integers(min_value=0, max_value=len(_SAMPLE_NET) - 1))
def test_truncated_netlist_always_raises_loaderror(cut):
    with pytest.raises(LoadError):
        parse_netlist(_SAMPLE_NET[:cut])


@BOUNDED
@given(cut=st.integers(min_value=0, max_value=len(_SAMPLE_PCB) - 1))
def test_truncated_board_always_raises_loaderror(cut):
    with pytest.raises(LoadError):
        parse_pcb(_SAMPLE_PCB[:cut])


@BOUNDED
@given(depth=st.integers(min_value=1, max_value=sexp.MAX_DEPTH + 40))
def test_nesting_depth_bounded_without_recursion_error(depth):
    text = "(" * depth + "a" + ")" * depth
    if depth <= sexp.MAX_DEPTH:
        assert sexp.parse(text) is not None
    else:
        with pytest.raises(sexp.ParseError, match="nesting depth"):
            sexp.parse(text)


# ---------------------------------------------------------------------------
# 2. Value normaliser
# ---------------------------------------------------------------------------

_PREFIXES = st.sampled_from(["p", "n", "u", "m", "", "k", "M", "G"])
_UNITS = st.sampled_from([None, "ohm", "F", "H"])
_EXPLICIT_UNITS = st.sampled_from(["ohm", "F", "H"])
_MANTISSAS = st.sampled_from([
    Decimal("0"), Decimal("0.1"), Decimal("0.47"), Decimal("1"), Decimal("2.2"),
    Decimal("4.7"), Decimal("10"), Decimal("47"), Decimal("100"), Decimal("470"), Decimal("1000"),
])
_PREFIX_SCALE = {
    "p": Decimal("1e-12"), "n": Decimal("1e-9"), "u": Decimal("1e-6"),
    "m": Decimal("1e-3"), "": Decimal("1"), "k": Decimal("1e3"),
    "M": Decimal("1e6"), "G": Decimal("1e9"),
}


@BOUNDED
@given(mant=_MANTISSAS, prefix=_PREFIXES, unit=_UNITS)
def test_value_format_round_trip_and_change_value_properties(mant, prefix, unit):
    val = mant * _PREFIX_SCALE[prefix]
    rendered = format_quantity(val, unit, prefix=prefix)
    q = normalise_quantity(rendered)
    assert q is not None
    assert q.value == val
    assert q.unit == unit
    assert values_equal(rendered, rendered)

    # Mutating a valid quantity must re-parse cleanly with the same explicit unit and a different value
    mut = change_value(rendered)
    qm = normalise_quantity(mut)
    assert qm is not None, f"{rendered!r} -> {mut!r}"
    assert qm.unit == q.unit
    assert qm.value != q.value
    assert not values_equal(mut, rendered)


@BOUNDED
@given(mant=_MANTISSAS, prefix=_PREFIXES, u1=_EXPLICIT_UNITS, u2=_EXPLICIT_UNITS)
def test_different_explicit_units_never_compare_equal(mant, prefix, u1, u2):
    val = mant * _PREFIX_SCALE[prefix]
    s1 = format_quantity(val, u1, prefix=prefix)
    s2 = format_quantity(val, u2, prefix=prefix)
    assert values_equal(s1, s2) == (u1 == u2)
    assert values_equal(s2, s1) == (u1 == u2)


@BOUNDED
@given(a=st.text(max_size=80), b=st.text(max_size=80))
def test_values_equal_and_change_value_safe_on_arbitrary_strings(a, b):
    assert values_equal(a, a) is True
    assert values_equal(a, b) == values_equal(b, a)
    if a.strip():
        mut = change_value(a)
        assert isinstance(mut, str)
        assert not values_equal(mut, a)


@BOUNDED
@given(
    whole=st.integers(min_value=0, max_value=999),
    code=st.sampled_from(["R", "k", "K", "M", "G", "p", "n", "u", "µ", "μ", "m"]),
    frac=st.integers(min_value=0, max_value=99),
)
def test_rkm_infix_codes_preserve_implied_unit_and_mutate_validly(whole, code, frac):
    raw = f"{whole}{code}{frac}"
    q = normalise_quantity(raw)
    assert q is not None
    expected_unit = "ohm" if code in "RkKMG" else ("F" if code in "pnuµμ" else None)
    assert q.unit == expected_unit
    if expected_unit is not None:
        other_unit = "F" if expected_unit == "ohm" else "H"
        assert not values_equal(raw, format_quantity(q.value, other_unit))
    mut = change_value(raw)
    qm = normalise_quantity(mut)
    assert qm is not None and qm.unit == q.unit and qm.value != q.value
    assert not values_equal(mut, raw)


# ---------------------------------------------------------------------------
# 3. Mutation generation
# ---------------------------------------------------------------------------

_VAL_POOL = st.sampled_from(["0R", "4k7", "10k", "100nF", "4n7", "1u5", "10uH", "MCP6001R", "1234567"])
_FP_MAP = {
    "R": "Resistor_SMD:R_0603_1608Metric",
    "C": "Capacitor_SMD:C_0603_1608Metric",
    "L": "Inductor_SMD:L_0603_1608Metric",
    "D": "Diode_SMD:D_0603_1608Metric",
    "J": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
}


@st.composite
def _small_design_and_board(draw):
    prefixes = draw(st.lists(st.sampled_from(["R", "C", "L", "D", "J"]), min_size=2, max_size=4))
    slash = draw(st.booleans())
    net_names = [("/N" if slash else "N") + str(i) for i in range(draw(st.integers(min_value=2, max_value=3)))]
    parts = {}
    nets = {n: [] for n in net_names}
    fps = {}
    for idx, pfx in enumerate(prefixes, 1):
        ref = f"{pfx}{idx}"
        val = draw(_VAL_POOL)
        fp = _FP_MAP[pfx]
        parts[ref] = (val, fp)
        n1 = net_names[idx % len(net_names)]
        n2 = net_names[(idx + 1) % len(net_names)]
        nets[n1].append((ref, "1"))
        nets[n2].append((ref, "2"))
        fps[ref] = (fp, {"1": n1, "2": n2})
    # Drop any net that happened to get 0 pins
    nets = {k: v for k, v in nets.items() if v}
    design = parse_netlist(make_net(parts, nets))
    board = parse_pcb(make_pcb(fps))
    seed = draw(st.integers(min_value=0, max_value=20))
    return design, board, seed


@settings(max_examples=25, derandomize=True, database=None, deadline=None)
@given(case=_small_design_and_board())
def test_generated_mutants_reparse_and_satisfy_operator_invariants(case):
    design, board, seed = case
    mutants = generate(design, board, seed=seed, cap=10)
    assert len({m.id for m in mutants}) == len(mutants)
    for m in mutants:
        assert m.classification != INVALID
        if m.classification == EQUIVALENT:
            assert m.operator in ("pin_swap", "pad_swap")
        if m.design is not None:
            rep = parse_netlist(serialize_design(m.design))
            assert rep == m.design
            assert (m.design.parts != design.parts) or (m.design.pins != design.pins)
            if m.operator == "value_changed":
                (ref,) = [r for r in design.parts if design.parts[r].value != m.design.parts[r].value]
                old_v, new_v = design.parts[ref].value, m.design.parts[ref].value
                assert not values_equal(old_v, new_v)
                qo = normalise_quantity(old_v)
                if qo is not None:
                    qn = normalise_quantity(new_v)
                    assert qn is not None and qn.unit == qo.unit and qn.value != qo.value
            elif m.operator == "nets_merged":
                assert len(m.design.nets()) == len(design.nets()) - 1
            elif m.operator == "net_split":
                assert len(m.design.nets()) == len(design.nets()) + 1
            elif m.operator == "part_removed":
                assert len(m.design.parts) == len(design.parts) - 1
            elif m.operator == "part_added":
                assert len(m.design.parts) == len(design.parts) + 1
            elif m.operator == "pin_open":
                changed = [p for p in design.pins if m.design.pins[p] != design.pins[p]]
                assert len(changed) == 1 and norm_net(m.design.pins[changed[0]]) is None
            elif m.operator == "pin_swap":
                changed = [p for p in design.pins if m.design.pins[p] != design.pins[p]]
                assert len(changed) == 2 and changed[0][0] == changed[1][0]
        else:
            assert m.board is not None
            rep = parse_pcb(serialize_board(m.board))
            assert rep == m.board
            assert (m.board.footprints != board.footprints) or (m.board.pads != board.pads)
            if m.operator in ("pad_net_changed", "pad_net_cleared", "pad_swap"):
                assert {k: len(v) for k, v in m.board.pads.items()} == {k: len(v) for k, v in board.pads.items()}


def test_board_serializer_preserves_value_description_descr_and_tags_across_mutants():
    """Codex review 3: board round-trip must preserve Value, Description, descr and tags (e.g. pad_removed)."""
    d = parse_netlist(make_net({"C1": ("10uF", "Capacitor_THT:C_Radial")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    b = parse_pcb(
        '(kicad_pcb (version 20260206) (generator "pcbnew") '
        '(footprint "Capacitor_THT:C_Radial" (layer "F.Cu") '
        '(descr "Polarized electrolytic capacitor") (tags "CP electrolytic") '
        '(property "Reference" "C1" (at 0 0 0)) '
        '(property "Value" "10uF" (at 0 0 0)) '
        '(property "Description" "Bulk cap" (at 0 0 0)) '
        '(pad "1" thru_hole circle (at 0 0) (size 1 1) (layers "*.Cu") (net "A")) '
        '(pad "2" thru_hole circle (at 2 0) (size 1 1) (layers "*.Cu") (net "B"))))'
    )
    assert parse_pcb(serialize_board(b)) == b
    board_muts = [m for m in generate(d, b, seed=0, cap=10) if m.board is not None]
    assert any(m.operator == "pad_removed" for m in board_muts)
    for m in board_muts:
        rep = parse_pcb(serialize_board(m.board))
        assert rep == m.board
        if m.operator == "pad_removed":
            assert rep.values == {"C1": "10uF"}
            assert rep.descriptions == {"C1": "Bulk cap"}
            assert rep.descr == {"C1": "Polarized electrolytic capacitor"}
            assert rep.tags == {"C1": "CP electrolytic"}


@BOUNDED
@given(
    whole=st.integers(min_value=1, max_value=9),
    code=st.sampled_from(["R", "k", "M", "p", "n", "u"]),
    frac_len=st.integers(min_value=55, max_value=62),
    digit=st.sampled_from(["1", "5", "9"]),
)
def test_near_limit_64_char_rkm_quantities_always_mutate_within_limits(whole, code, frac_len, digit):
    from circuitverify.values import _MAX_TEXT_LEN
    raw = f"{whole}{code}" + digit * frac_len
    assert len(raw) <= _MAX_TEXT_LEN
    q = normalise_quantity(raw)
    assert q is not None
    mut = change_value(raw)
    assert mut is not None and len(mut) <= _MAX_TEXT_LEN
    qm = normalise_quantity(mut)
    assert qm is not None and qm.unit == q.unit and qm.value != q.value
    assert not values_equal(mut, raw)
