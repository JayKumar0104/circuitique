"""Known-answer tests for each mutation operator, on a small synthetic design."""
import copy

import pytest

from circuitverify.check import check_board, check_design
from circuitverify.model import LibPart, LibPin, norm_net
from circuitverify.values import values_equal
from circuitverify.mutate import (BOARD_OPERATORS, NETLIST_OPERATORS, change_value, evaluate, generate, run_mutation,
                                  summarise)
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.spec import parse_spec
from helpers import make_net, make_pcb
from test_check import FP, NETS, PARTS, SPEC

SP = parse_spec(SPEC)
NL = parse_netlist(make_net(PARTS, NETS))
BD = parse_pcb(make_pcb(FP))


def by_op(ms, op):
    return [m for m in ms if m.operator == op]


@pytest.fixture(scope="module")
def mutants():
    return generate(NL, BD, seed=0, cap=1000)


def test_baseline_clean_and_all_operators_present(mutants):
    assert check_design(SP, NL) == [] and check_board(SP, NL, BD) == []
    assert {m.operator for m in mutants} == set(NETLIST_OPERATORS) | set(BOARD_OPERATORS)


def test_ids_unique_and_deterministic(mutants):
    assert len({m.id for m in mutants}) == len(mutants)
    again = generate(NL, BD, seed=0, cap=1000)
    assert [(m.id, m.description) for m in again] == [(m.id, m.description) for m in mutants]


def test_seed_changes_sampled_choices_only():
    a = generate(NL, BD, seed=0, cap=1000)
    b = generate(NL, BD, seed=1, cap=1000)
    assert {m.operator for m in a} == {m.operator for m in b}
    assert [m.description for m in a] != [m.description for m in b]       # seeded target choices differ
    c = generate(NL, BD, seed=0, cap=5)
    assert all(len(by_op(c, op)) <= 5 for op in NETLIST_OPERATORS + BOARD_OPERATORS)


def test_originals_are_not_modified(mutants):
    assert NL.pins == parse_netlist(make_net(PARTS, NETS)).pins and set(NL.parts) == set(PARTS)
    assert BD.pads == parse_pcb(make_pcb(FP)).pads


def _changed_pins(m):
    return sorted(p for p in set(NL.pins) | set(m.design.pins) if m.design.pins.get(p) != NL.pins.get(p))


def test_pin_swap(mutants):
    for m in by_op(mutants, "pin_swap"):
        a, b = _changed_pins(m)
        assert a[0] == b[0] and NL.pins[a] != NL.pins[b]                          # two pins of one part, on different nets
        assert (m.design.pins[a], m.design.pins[b]) == (NL.pins[b], NL.pins[a])   # exactly exchanged
        assert m.design.parts == NL.parts
        assert f"{a[0]}.{a[1]}" in m.description and f"{b[0]}.{b[1]}" in m.description
    # J1.1 / J1.2 swap is among them and is found as two moved pins
    m = next(m for m in by_op(mutants, "pin_swap") if "J1.1" in m.description and "J1.2" in m.description)
    assert sorted(f.kind for f in evaluate(SP, NL, BD, m)) == ["moved_pin", "moved_pin"]


def test_pin_moved(mutants):
    for m in by_op(mutants, "pin_moved"):
        (p,) = _changed_pins(m)
        old, new = norm_net(NL.pins[p]), norm_net(m.design.pins[p])
        assert new in set(NL.nets()) - {old}                                        # an existing, different net
        assert f"move pin {p[0]}.{p[1]} from {old} to {new}" == m.description
        assert evaluate(SP, NL, BD, m)


def test_pin_open(mutants):
    for m in by_op(mutants, "pin_open"):
        (p,) = _changed_pins(m)
        assert norm_net(m.design.pins[p]) is None and norm_net(NL.pins[p]) is not None
        assert m.design.parts == NL.parts and f"open pin {p[0]}.{p[1]}" in m.description
        assert {f.kind for f in evaluate(SP, NL, BD, m)} == {"missing_pin"}


def test_nets_merged(mutants):
    for m in by_op(mutants, "nets_merged"):
        before, after = NL.nets(), m.design.nets()
        gone = set(before) - set(after)
        assert len(gone) == 1 and len(after) == len(before) - 1
        (b,) = gone
        (a,) = [n for n in after if after[n] == before[n] | before[b]]            # exactly one net absorbed exactly b's pins
        assert m.description == f"merge net {b} into net {a}"
        assert {f.kind for f in evaluate(SP, NL, BD, m)} == {"merged_nets"}


def test_net_split(mutants):
    assert len(by_op(mutants, "net_split")) == 3          # IN, MID, GND have >= 2 pins
    for m in by_op(mutants, "net_split"):
        moved = set(_changed_pins(m))
        old = {norm_net(NL.pins[p]) for p in moved}
        assert len(old) == 1                                                           # all moved pins came from one net
        (n,) = old
        new = {m.design.pins[p] for p in moved}
        assert len(new) == 1 and not new & set(NL.pins.values())                       # to one fresh net
        assert 0 < len(moved) < len(NL.nets()[n])                                      # both halves non-empty
        assert m.design.nets()[norm_net(new.pop())] == frozenset(moved)
        assert m.design.nets()[n] == NL.nets()[n] - moved
        assert {f.kind for f in evaluate(SP, NL, BD, m)} <= {"split_net", "moved_pin"} and evaluate(SP, NL, BD, m)


def test_value_changed(mutants):
    for m in by_op(mutants, "value_changed"):
        diff = [r for r in NL.parts if NL.parts[r].value != m.design.parts[r].value]
        assert len(diff) == 1 and m.design.pins == NL.pins and set(m.design.parts) == set(NL.parts)
        (ref,) = diff
        assert m.description.startswith(f"change value of {ref}:")
        assert m.design.parts[ref].footprint == NL.parts[ref].footprint
        old, new = NL.parts[ref].value, m.design.parts[ref].value
        if parse_value(old) is not None:
            assert parse_value(new) == pytest.approx(10 * parse_value(old))
    # J1 has no value in the spec: its mutant must be reported as undetected, the others detected
    det = {m.id: bool(evaluate(SP, NL, BD, m)) for m in by_op(mutants, "value_changed")}
    undetected = [m for m in by_op(mutants, "value_changed") if not det[m.id]]
    assert [u.description.split()[3] for u in undetected] == ["J1:"]
    assert all(det[m.id] for m in by_op(mutants, "value_changed") if "J1:" not in m.description)


def test_footprint_changed(mutants):
    for m in by_op(mutants, "footprint_changed"):
        diff = [r for r in NL.parts if NL.parts[r].footprint != m.design.parts[r].footprint]
        assert len(diff) == 1 and m.design.pins == NL.pins
        (ref,) = diff
        assert m.design.parts[ref].footprint in {p.footprint for p in NL.parts.values()}   # another footprint already in use
        assert m.design.parts[ref].value == NL.parts[ref].value
        assert m.description == f"change footprint of {ref}: {NL.parts[ref].footprint!r} -> {m.design.parts[ref].footprint!r}"
    assert "footprint_mismatch" in {f.kind for m in by_op(mutants, "footprint_changed") for f in evaluate(SP, NL, BD, m)}


def test_part_removed(mutants):
    for m in by_op(mutants, "part_removed"):
        (gone,) = set(NL.parts) - set(m.design.parts)
        assert set(m.design.parts) == set(NL.parts) - {gone}
        assert m.design.pins == {p: n for p, n in NL.pins.items() if p[0] != gone}      # its pins, and only its pins, are gone
        assert m.description == f"remove part {gone}"
        assert {f.kind for f in evaluate(SP, NL, BD, m)} == {"missing_part"}


def test_part_added(mutants):
    for m in by_op(mutants, "part_added"):
        (new,) = set(m.design.parts) - set(NL.parts)
        new_pins = {p: n for p, n in m.design.pins.items() if p[0] == new}
        assert {p: n for p, n in m.design.pins.items() if p[0] != new} == NL.pins        # nothing else changed
        assert sorted(p[1] for p in new_pins) == ["1", "2"]
        a, b = norm_net(new_pins[(new, "1")]), norm_net(new_pins[(new, "2")])
        assert a != b and {a, b} <= set(NL.nets()) and m.description == f"add extra part {new} between {a} and {b}"
        assert {f.kind for f in evaluate(SP, NL, BD, m)} == {"extra_part"}


def _changed_pads(m):
    return sorted(k for k in set(BD.pads) | set(m.board.pads) if m.board.pads.get(k) != BD.pads.get(k))


def test_pad_net_changed(mutants):
    for m in by_op(mutants, "pad_net_changed"):
        assert m.design is None and m.board is not None and m.board.footprints == BD.footprints
        (k,) = _changed_pads(m)
        old, new = norm_net(BD.pads[k][0]), norm_net(m.board.pads[k][0])
        assert len(m.board.pads[k]) == len(BD.pads[k]) and new != old and new in set(NL.nets())
        assert m.description == f"board pad {k[0]}.{k[1]}: net {old} -> {new}"
        assert [f.items for f in evaluate(SP, NL, BD, m)] == [[f"{k[0]}.{k[1]}"]]


def test_pad_net_cleared(mutants):
    for m in by_op(mutants, "pad_net_cleared"):
        (k,) = _changed_pads(m)
        assert m.board.pads[k] == [None] and norm_net(BD.pads[k][0]) is not None
        assert m.description == f"board pad {k[0]}.{k[1]}: net {norm_net(BD.pads[k][0])} removed"
        assert [(f.kind, f.items) for f in evaluate(SP, NL, BD, m)] == [("pad_net_mismatch", [f"{k[0]}.{k[1]}"])]


def test_pad_swap(mutants):
    assert by_op(mutants, "pad_swap")
    for m in by_op(mutants, "pad_swap"):
        a, c = _changed_pads(m)
        assert a[0] == c[0] and (m.board.pads[a], m.board.pads[c]) == (BD.pads[c], BD.pads[a]) and BD.pads[a] != BD.pads[c]
        assert sorted(f.items[0] for f in evaluate(SP, NL, BD, m)) == sorted([f"{a[0]}.{a[1]}", f"{c[0]}.{c[1]}"])
        assert m.description == f"board pads {a[0]}.{a[1]} and {c[0]}.{c[1]} exchange nets"


def test_board_footprint_removed(mutants):
    for m in by_op(mutants, "board_footprint_removed"):
        (gone,) = set(BD.footprints) - set(m.board.footprints)
        assert m.board.pads == {k: v for k, v in BD.pads.items() if k[0] != gone}
        assert m.description == f"remove footprint {gone} from the board"
        assert [(f.kind, f.items) for f in evaluate(SP, NL, BD, m)] == [("board_missing_part", [gone])]


def test_pad_removed(mutants):
    for m in by_op(mutants, "pad_removed"):
        (k,) = set(BD.pads) - set(m.board.pads)
        assert m.board.footprints == BD.footprints and {q: v for q, v in BD.pads.items() if q != k} == m.board.pads
        assert m.description == f"remove board pad {k[0]}.{k[1]}"
        assert [(f.kind, f.items) for f in evaluate(SP, NL, BD, m)] == [("pad_missing", [f"{k[0]}.{k[1]}"])]


def test_without_board_no_board_operators():
    ms = generate(NL, None, seed=0, cap=1000)
    assert not {m.operator for m in ms} & set(BOARD_OPERATORS)


def test_run_and_summary():
    r = run_mutation(SP, NL, BD, seed=0, cap=1000)
    s = summarise(r)
    assert r["baseline_clean"] and s["all_total"] == len(r["mutants"]) and s["total"] > 50
    assert s["total"] + len(s["equivalent"]) + len(s["invalid"]) + len(s["ignored"]) == s["all_total"]
    # the spec states no J1 value and footprints only for R1: those four mutants cannot be seen. Before Review 7 they
    # were scored as genuine misses; they are now out of scope (ignored) with a reason.
    assert s["undetected"] == len(s["undetected_ids"]) == 0
    assert len(s["ignored"]) == 4 and all("does not state" in m["reason"] for m in s["ignored"])
    fc = s["per_operator"]["footprint_changed"]
    assert (fc["total"], fc["detected"], fc["ignored"]) == (1, 1, 3)
    assert s["detected"] + s["undetected"] == s["total"]
    assert set(s["per_operator"]) == set(NETLIST_OPERATORS) | set(BOARD_OPERATORS)


def test_baseline_failure_aborts_without_mutating():
    nets = copy.deepcopy(NETS)
    nets["/MID"].remove(("C1", "1"))
    nets["GND"].append(("C1", "1"))
    r = run_mutation(SP, parse_netlist(make_net(PARTS, nets)), None)
    assert not r["baseline_clean"] and r["mutants"] == [] and r["baseline_findings"]


def test_an_empty_spec_check_would_miss_everything():
    """Mutation testing exposes a weak specification: a spec that lists no values leaves value mutants undetected."""
    spec = copy.deepcopy(SPEC)
    for p in spec["parts"].values():
        p.pop("value", None); p.pop("footprint", None)
    r = run_mutation(parse_spec(spec), NL, BD, cap=1000)
    s = summarise(r)
    assert s["per_operator"]["value_changed"]["detected"] == 0 and s["per_operator"]["footprint_changed"]["detected"] == 0
    assert s["per_operator"]["pin_swap"]["detected"] == s["per_operator"]["pin_swap"]["total"]


@pytest.mark.parametrize("old", ["10k", "100nF", "4.7k", "1", "MCP6001R", "X", "0.5"])
def test_change_value_always_differs(old):
    from circuitverify.values import values_equal
    assert not values_equal(change_value(old), old)


# ---- Review A6: every operator produces exactly the fault it reports

from circuitverify.mutate import board_skipped  # noqa: E402
from circuitverify.values import parse_value  # noqa: E402


def _small(extra_nets=None, extra_parts=None):
    parts = {"R1": ("10k", "R"), "R2": ("1k", "R")}
    parts.update(extra_parts or {})
    nets = {"A": [("R1", "1"), ("R2", "1")], "B": [("R1", "2"), ("R2", "2")]}
    nets.update(extra_nets or {})
    return parse_netlist(make_net(parts, nets))


def test_net_split_uses_a_fresh_net_name_even_if_the_obvious_one_exists():
    d = _small(extra_parts={"R3": ("1k", "R")}, extra_nets={"CV_SPLIT_A": [("R3", "1")]})
    splits = [m for m in generate(d, None, seed=0, cap=100) if m.operator == "net_split"]
    a_split = next(m for m in splits if "split net A:" in m.description)
    before, after = d.nets(), a_split.design.nets()
    assert after["CV_SPLIT_A"] == before["CV_SPLIT_A"]                       # the existing net is untouched
    assert len(after) == len(before) + 1
    assert sorted(map(sorted, after.values())) != sorted(map(sorted, before.values()))
    moved = {p for p in d.pins if a_split.design.pins[p] != d.pins[p]}
    new_net = {a_split.design.pins[p] for p in moved}
    assert len(new_net) == 1 and new_net.isdisjoint(set(d.pins.values()))     # one fresh name, not an existing one
    assert {d.pins[p] for p in moved} == {"A"} and 0 < len(moved) < 2


def test_part_added_never_overwrites_an_existing_part():
    d = _small(extra_parts={"CVX1": ("keep", "F"), "CVX2": ("keep2", "F")}, extra_nets={"C": [("CVX1", "1"), ("CVX2", "1")]})
    ms = [m for m in generate(d, None, seed=0, cap=100) if m.operator == "part_added"]
    assert ms
    for m in ms:
        assert len(m.design.parts) == len(d.parts) + 1
        assert m.design.parts["CVX1"] == d.parts["CVX1"] and m.design.parts["CVX2"] == d.parts["CVX2"]
        new = set(m.design.parts) - set(d.parts)
        assert len(new) == 1 and new.pop() not in d.parts


@pytest.mark.parametrize("old", ["4k7", "2R2", "1u5", "4.7k", "100nF", "10kΩ", "0.1uF", "47", "1M"])
def test_change_value_multiplies_numbers_by_exactly_ten(old):
    assert parse_value(change_value(old)) == pytest.approx(10 * parse_value(old), rel=1e-9)


def test_change_value_4k7_is_47k_not_40k7():
    assert parse_value(change_value("4k7")) == pytest.approx(47000)


@pytest.mark.parametrize("old,new", [("MCP6001R", "MCP6001"), ("X", "XX"), ("74HC595", "74HC59")])
def test_change_value_text_values(old, new):
    assert change_value(old) == new


def _two_pad_board():
    fp = lambda ref, pads: f'(footprint "L:F" (property "Reference" "{ref}") {pads})'
    pad = lambda n, net: f'(pad "{n}" smd rect (net "{net}"))' if net else f'(pad "{n}" smd rect)'
    return parse_pcb("(kicad_pcb " + fp("R1", pad("1", "A") + pad("1", "A") + pad("2", "B")) + fp("R2", pad("1", "A") + pad("2", "B"))
                     + fp("R3", pad("1", None) + pad("2", "B")) + ")")


def test_board_operators_act_on_single_physical_pads_and_report_the_skipped_ones():
    d = parse_netlist(make_net({"R1": ("1k", "L:F"), "R2": ("1k", "L:F"), "R3": ("1k", "L:F")},
                               {"A": [("R1", "1"), ("R2", "1")], "B": [("R1", "2"), ("R2", "2"), ("R3", "2")]}))
    b = _two_pad_board()
    assert board_skipped(b) == [("R1", "1", 2)]
    ms = [m for m in generate(d, b, seed=0, cap=1000) if m.board is not None]
    for m in ms:
        # multiplicities are preserved by every operator that is not a footprint removal or pad removal
        if m.operator in ("pad_net_changed", "pad_net_cleared", "pad_swap"):
            assert {k: len(v) for k, v in m.board.pads.items()} == {k: len(v) for k, v in b.pads.items()}
        if m.operator != "board_footprint_removed":
            assert m.board.pads[("R1", "1")] == b.pads[("R1", "1")]           # the two-pad key is never edited
    cleared = [m for m in ms if m.operator == "pad_net_cleared"]
    assert not any("R3.1" in m.description for m in cleared)          # R3.1 has no net on the board: cannot be "cleared"
    removed = [m for m in ms if m.operator == "pad_removed"]
    for m in removed:
        gone = set(b.pads) - set(m.board.pads)
        assert len(gone) == 1 and all(len(b.pads[k]) == 1 for k in gone)


def test_pad_swap_exchanges_exactly_two_single_pads():
    d = parse_netlist(make_net({"R1": ("1k", "L:F"), "R2": ("1k", "L:F"), "R3": ("1k", "L:F")},
                               {"A": [("R1", "1"), ("R2", "1")], "B": [("R1", "2"), ("R2", "2"), ("R3", "2")]}))
    b = _two_pad_board()
    for m in (m for m in generate(d, b, seed=0, cap=1000) if m.operator == "pad_swap"):
        changed = [k for k in b.pads if m.board.pads[k] != b.pads[k]]
        assert len(changed) == 2 and changed[0][0] == changed[1][0]
        assert m.board.pads[changed[0]] == b.pads[changed[1]] and m.board.pads[changed[1]] == b.pads[changed[0]]


def test_skipped_pads_are_reported():
    d = parse_netlist(make_net({"R1": ("1k", "L:F")}, {"A": [("R1", "1")], "B": [("R1", "2")]}))
    b = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A")) (pad "1" smd rect (net "A")) '
                  '(pad "2" smd rect (net "B"))))')
    r = run_mutation(parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}}), d, b, cap=100)
    assert r["skipped_pads"] == ["R1.1 (2 physical pads share the number)"]


# ---- Review A9: genuine / equivalent / invalid classification and the meaningful score

_STOCK_DESC = {
    "R": "Resistor", "R_Small": "Resistor, small symbol",
    "R_US": "Resistor, US symbol", "R_Small_US": "Resistor, small US symbol",
    "C": "Unpolarized capacitor", "C_Small": "Unpolarized capacitor, small symbol",
    "L": "Inductor", "L_Small": "Inductor, small symbol",
    "FerriteBead": "Ferrite bead", "FerriteBead_Small": "Ferrite bead, small symbol",
}


def _set_stock_symbol(design, ref, lib, part):
    """Attach a consistent stock KiCad libsource, (libraries ...) URI, and (libparts ...) entry to ``ref``."""
    design.parts[ref].lib = lib
    design.parts[ref].libpart = part
    if lib == "Device" and part in _STOCK_DESC:
        design.libraries[lib] = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"
        design.libparts[(lib, part)] = LibPart(
            lib, part, _STOCK_DESC[part], (LibPin("1", "", "passive"), LibPin("2", "", "passive")),
        )


def _cls(design, board, op, pred):
    ms = [m for m in generate(design, board, seed=0, cap=1000) if m.operator == op and pred(m)]
    assert ms
    return ms


def test_symmetric_two_terminal_pin_swap_is_equivalent_and_a_connector_swap_is_genuine():
    d = NL.clone()
    _set_stock_symbol(d, "R1", "Device", "R")
    r1 = _cls(d, BD, "pin_swap", lambda m: "R1.1" in m.description and "R1.2" in m.description)
    assert [m.classification for m in r1] == ["equivalent"] and "two-terminal" in r1[0].reason
    j1 = _cls(d, BD, "pin_swap", lambda m: "J1.1" in m.description and "J1.2" in m.description)
    assert [m.classification for m in j1] == ["genuine"]


def test_partition_preserving_swap_on_a_multi_pin_part_is_genuine():
    d = parse_netlist(make_net({"U1": ("x", ""), "R1": ("1k", "")}, {"X": [("U1", "1")], "Y": [("U1", "2")], "Z": [("U1", "3"), ("R1", "1")]}))
    ms = _cls(d, None, "pin_swap", lambda m: "U1.1" in m.description and "U1.2" in m.description)
    assert all(m.classification == "genuine" for m in ms)


def test_unchanged_model_is_invalid():
    from circuitverify.mutate import Mutant, classify_mutant
    assert classify_mutant(NL, BD, Mutant("x", "pin_swap", "no-op", design=NL.clone()))[0] == "invalid"
    assert classify_mutant(NL, BD, Mutant("x", "pad_swap", "no-op", board=BD.clone()))[0] == "invalid"


def test_board_swap_on_a_two_terminal_part_is_equivalent():
    d = NL.clone()
    _set_stock_symbol(d, "R1", "Device", "R")
    ms = _cls(d, BD, "pad_swap", lambda m: m.description.startswith("board pads R1."))
    assert all(m.classification == "equivalent" for m in ms)


def test_meaningful_score_excludes_equivalent_and_lists_them_by_name():
    d = NL.clone()
    _set_stock_symbol(d, "R1", "Device", "R")
    s = summarise(run_mutation(SP, d, BD, seed=0, cap=1000))
    assert s["equivalent"] and all({"id", "description", "reason", "detected"} <= set(e) for e in s["equivalent"])
    assert s["all_total"] > s["total"] and s["detected"] <= s["total"]
    assert all(e["id"].startswith(("pin_swap", "pad_swap")) for e in s["equivalent"])
    assert len(s["trivially_detected"]) == s["per_operator"]["part_added"]["total"]
    assert {e["id"] for e in s["equivalent_flagged"]} | {e["id"] for e in s["equivalent_not_flagged"]} == {e["id"] for e in s["equivalent"]}
    text = __import__("circuitverify.report", fromlist=["x"]).mutate_text(
        {"tool_version": "t", "identity": {"tool_version": "t", "created_utc": "u", "files": []}, "baseline": "PASS", "seed": 0,
         "cap_per_operator": 1000, "summary": s, "undetected": [],
         "scope": "scope"})
    assert "genuine mutants only" in text and "false alarm" in text and s["equivalent"][0]["id"] in text


# ---- Review B3: sampling does not depend on the Python version

def test_rng_known_answers_are_fixed_by_this_code():
    from circuitverify.mutate import Rng
    r = Rng(0)
    assert [r.below(1000) for _ in range(6)] == [918, 412, 87, 593, 148, 861]
    assert Rng(1).sample(range(10), 4) == [3, 4, 7, 6]
    assert Rng(-5).below(7) in range(7)


def test_rng_sample_is_distinct_and_uniform_enough():
    from circuitverify.mutate import Rng
    r = Rng(3)
    for _ in range(50):
        s = r.sample(range(20), 7)
        assert len(set(s)) == 7 and set(s) <= set(range(20))
    counts = [0] * 5
    r = Rng(9)
    for _ in range(5000):
        counts[r.below(5)] += 1
    assert all(800 < c < 1200 for c in counts)


@pytest.mark.parametrize("seed,cap,total,digest", [
    (0, 60, 251, "9031b05b63a56e6d9d0936508cf0e864fd1418d617d987f9ed274fab659f6246"),
    (1, 60, 251, "33189f813b27ec32c19e273fec48d05caab0dd0fbc642c817efa6ea50dbe0280"),
    (0, 5, 70, "55bb1b43e3e835eb134588192bfd3f03cc3213e48946004c47187dbcee2ba172"),
])
def test_example_mutant_list_is_identical_on_every_python(seed, cap, total, digest):
    """Golden hash of the generated mutant ids and descriptions; any Python version must reproduce it."""
    import hashlib
    import os
    from circuitverify.netlist import load_netlist
    from circuitverify.pcb import load_pcb
    ex = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")
    ms = generate(load_netlist(os.path.join(ex, "opamp_buffer.net")), load_pcb(os.path.join(ex, "opamp_buffer.kicad_pcb")), seed, cap)
    assert len(ms) == total
    assert hashlib.sha256("\n".join(m.id + "|" + m.description for m in ms).encode()).hexdigest() == digest


# ---- Re-review A6: value_changed is exactly x10 and written so the comparator reads it as a number

@pytest.mark.parametrize("old", ["1234567", "0.000001", "100000000", "12345678901234", ".5", "0.1234567890123", "1234567890", "10G", "1234567k", "4k7", "1R5"])
def test_change_value_is_parsed_and_exactly_ten_times(old):
    new = change_value(old)
    assert parse_value(new) is not None, new
    assert parse_value(new) == pytest.approx(10 * parse_value(old), rel=1e-12)
    assert not values_equal(new, old)


def test_change_value_1234567_is_12345670():
    assert change_value("1234567") == "12345670"


# ---- Re-review A9: classification is electrical and independent of detection

def _u1_case():
    d = parse_netlist(make_net({"U1": ("x", "")}, {"A": [("U1", "1")], "B": [("U1", "2")]}))
    return d, {"nets": {"A": ["U1.1"], "B": ["U1.2"]}}


def _swap(r):
    return next(m for m in r["mutants"] if m["operator"] == "pin_swap")


def test_u1_swap_on_singleton_nets_is_genuine_and_detected_when_net_names_are_compared():
    d, sp = _u1_case()
    r = run_mutation(parse_spec(sp), d, None, seed=0, cap=100, compare_net_names=True)
    assert _swap(r)["classification"] == "genuine" and _swap(r)["detected"] and "net_name_mismatch" in _swap(r)["finding_kinds"]


def test_u1_swap_without_net_name_comparison_is_out_of_scope_and_listed():
    # Before Review 7 this was scored as a genuine miss. With net names not compared, the swap of two singleton nets
    # changes only net names, which no enabled check reads: it is out of scope (ignored), listed with its reason.
    d, sp = _u1_case()
    r = run_mutation(parse_spec(sp), d, None, seed=0, cap=100)
    assert _swap(r)["classification"] == "ignored" and not _swap(r)["detected"] and "net names" in _swap(r)["reason"]
    s = summarise(r)
    assert _swap(r)["id"] in {m["id"] for m in s["ignored"]} and _swap(r)["id"] not in s["undetected_ids"]


def test_u1_pad_swap_is_genuine_and_detected_by_pad_parity():
    d, sp = _u1_case()
    b = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))')
    r = run_mutation(parse_spec(sp), d, b, seed=0, cap=100)
    pad = next(m for m in r["mutants"] if m["operator"] == "pad_swap")
    assert pad["classification"] == "genuine" and pad["detected"]


def test_resistor_swap_is_equivalent_regardless_of_detection_and_listed_as_flagged():
    fp = "Resistor_SMD:R_0603_1608Metric"   # Review 7: a stock non-polar footprint is required positive evidence
    d = parse_netlist(make_net({"R1": ("1k", fp), "R2": ("1k", fp)}, {"A": [("R1", "1"), ("R2", "1")], "B": [("R1", "2"), ("R2", "2")]}))
    for r in ("R1", "R2"):
        _set_stock_symbol(d, r, "Device", "R")
    sp = parse_spec({"nets": {"A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]}})
    s = summarise(run_mutation(sp, d, None, seed=0, cap=100))
    swaps = [e for e in s["equivalent"] if e["id"].startswith("pin_swap")]
    assert swaps and s["detected"] <= s["total"]
    assert all(e["id"] in {x["id"] for x in s["equivalent_flagged"]} and e["detected"] for e in swaps)   # a false alarm, not a detection
    assert all(m for m in s["undetected_ids"]) and not set(e["id"] for e in swaps) & set(s["undetected_ids"])
    sp_ignored = parse_spec({"nets": {"A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]}, "options": {"ignore_pins": ["R1.*"]}})
    s2 = summarise(run_mutation(sp_ignored, d, None, seed=0, cap=100))
    assert any(e["id"].startswith("pin_swap") for e in s2["equivalent_not_flagged"])


def test_polarised_capacitor_swap_is_genuine():
    d = parse_netlist(make_net({"C1": ("10u", "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm"), "C2": ("100n", "Capacitor_SMD:C_0603_1608Metric"),
                                "R1": ("1k", "R")}, {"A": [("C1", "1"), ("C2", "1"), ("R1", "1")], "B": [("C1", "2"), ("C2", "2"), ("R1", "2")]}))
    d.parts["C1"].lib, d.parts["C1"].libpart = "Device", "C_Polarized"
    _set_stock_symbol(d, "C2", "Device", "C")
    _set_stock_symbol(d, "R1", "Device", "R")
    ms = {m.description: m.classification for m in generate(d, None, seed=0, cap=100) if m.operator == "pin_swap"}
    assert any("C1." in k and v == "genuine" for k, v in ms.items())
    assert any("C2." in k and v == "equivalent" for k, v in ms.items())


# ---- Class 4: mutation validity, unit preservation, zero/ceiling values, re-parsing every operator

from circuitverify.values import normalise_quantity, parse_quantity  # noqa: E402
from helpers import serialize_board, serialize_design  # noqa: E402


def test_change_value_0r_and_4k7_reported_cases():
    """Reported cases: 0R must not become text '0RX'; 4k7 must keep the explicit ohm unit."""
    new_0r = change_value("0R")
    assert new_0r != "0RX"
    assert parse_quantity(new_0r) == (10.0, "ohm")
    assert not values_equal(new_0r, "0R")
    assert not values_equal(new_0r, "10F")

    new_4k7 = change_value("4k7")
    q = normalise_quantity(new_4k7)
    assert q is not None and q.unit == "ohm" and float(q.value) == pytest.approx(47000.0)
    assert not values_equal(new_4k7, "47kF")
    assert not values_equal(new_4k7, "4k7")


@pytest.mark.parametrize("old", [
    "0", "0.0", "0R", "0R0", "0Ω", "0nF", "0uH", "0pF",
    "4k7", "2R2", "1M5", "2G2", "4n7", "1u5", "2p2", "4m7",
    "10k", "100nF", "10kΩ", "100mR", "10uH",
    "1000000000000000", "500000G", "1000000000000000Ω", "0.000000000000001",
])
def test_change_value_preserves_unit_and_reparses_as_valid_quantity(old):
    q_old = normalise_quantity(old)
    assert q_old is not None
    new = change_value(old)
    q_new = normalise_quantity(new)
    assert q_new is not None, f"{old!r} -> {new!r} did not re-parse as a quantity"
    assert q_new.unit == q_old.unit, f"{old!r} -> {new!r} changed unit {q_old.unit!r} -> {q_new.unit!r}"
    assert q_new.value != q_old.value
    assert not values_equal(new, old)


def test_every_operator_output_reparses_cleanly_to_identical_model(mutants):
    """Every mutant across all 14 operators must serialize and re-parse without error to the exact mutant model."""
    seen_ops = set()
    for m in mutants:
        seen_ops.add(m.operator)
        if m.design is not None:
            reparsed = parse_netlist(serialize_design(m.design))
            assert reparsed == m.design
        else:
            assert m.board is not None
            reparsed = parse_pcb(serialize_board(m.board))
            assert reparsed == m.board
    assert seen_ops == set(NETLIST_OPERATORS) | set(BOARD_OPERATORS)


def test_example_mutants_all_reparse_cleanly():
    import os
    from circuitverify.netlist import load_netlist
    from circuitverify.pcb import load_pcb
    ex = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")
    d = load_netlist(os.path.join(ex, "opamp_buffer.net"))
    b = load_pcb(os.path.join(ex, "opamp_buffer.kicad_pcb"))
    for m in generate(d, b, seed=0, cap=60):
        if m.design is not None:
            rep = parse_netlist(serialize_design(m.design))
            assert rep == m.design
        else:
            rep = parse_pcb(serialize_board(m.board))
            assert rep == m.board


# ---- Classes 5 & 6: electrical equivalence and multi-source polarity classification

def test_reported_case_polarity_visible_only_in_board_footprint_is_genuine():
    """Reported case: C1 has empty netlist footprint, board has CP_Radial -> baseline passes and swap is genuine."""
    d = parse_netlist(make_net({"C1": ("10uF", "")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    b = parse_pcb('(kicad_pcb (footprint "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm" (property "Reference" "C1") '
                  '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))')
    sp = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]}})
    r = run_mutation(sp, d, b, seed=0, cap=100)
    assert r["baseline_clean"]
    pad_swaps = [m for m in r["mutants"] if m["operator"] == "pad_swap"]
    pin_swaps = [m for m in r["mutants"] if m["operator"] == "pin_swap"]
    assert len(pad_swaps) == 1 and pad_swaps[0]["classification"] == "genuine" and pad_swaps[0]["detected"]
    assert "board footprint" in pad_swaps[0]["reason"]
    # Review 7: the netlist swap of two singleton nets changes only net names (not compared): out of scope, and the
    # polarity reason is still recorded.
    assert len(pin_swaps) == 1 and pin_swaps[0]["classification"] == "ignored" and not pin_swaps[0]["detected"]
    assert "board footprint" in pin_swaps[0]["reason"]
    s = summarise(r)
    assert s["equivalent"] == []


def test_polarity_from_value_description_libsource_and_board_properties():
    # Netlist value says tantalum
    d1 = parse_netlist(make_net({"C1": ("10uF tantalum", "MyLib:Cap2")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    assert all(m.classification == "genuine" for m in generate(d1, None) if m.operator == "pin_swap")

    # Netlist libsource symbol C_Polarized + description
    txt2 = ('(export (components (comp (ref "C1") (value "10uF") (footprint "") '
            '(libsource (lib "Device") (part "C_Polarized") (description "Polarized capacitor")))) '
            '(nets (net (code "1") (name "A") (node (ref "C1") (pin "1"))) '
            '(net (code "2") (name "B") (node (ref "C1") (pin "2")))))')
    d2 = parse_netlist(txt2)
    sw2 = [m for m in generate(d2, None) if m.operator == "pin_swap"]
    assert len(sw2) == 1 and sw2[0].classification == "genuine" and "polarised" in sw2[0].reason

    # Board property Description says Electrolytic -> conflicts with stock Device:C -> genuine
    d3 = parse_netlist(make_net({"C1": ("10uF", "Capacitor_SMD:C_0603_1608Metric")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    d3.parts["C1"].lib, d3.parts["C1"].libpart = "Device", "C"
    b3 = parse_pcb('(kicad_pcb (footprint "Capacitor_SMD:C_0603_1608Metric" (property "Reference" "C1") '
                   '(property "Description" "Electrolytic cap") (pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))')
    sw3 = [m for m in generate(d3, b3) if m.operator in ("pin_swap", "pad_swap")]
    assert len(sw3) == 2 and all(m.classification == "genuine" and "conflicts" in m.reason for m in sw3)


def test_missing_or_conflicting_polarity_evidence_prefers_genuine():
    # Missing stock symbol / spec symmetric on capacitor -> genuine
    d_miss = parse_netlist(make_net({"C1": ("10uF", "")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    sw_miss = [m for m in generate(d_miss, None) if m.operator == "pin_swap"]
    assert len(sw_miss) == 1 and sw_miss[0].classification == "genuine"

    # Generic unknown footprint & symbol on capacitor without spec symmetric=true -> genuine (even with polarized=false)
    d_gen = parse_netlist(make_net({"C1": ("10uF", "MyLib:Pkg2")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    sw_gen = [m for m in generate(d_gen, None) if m.operator == "pin_swap"]
    assert len(sw_gen) == 1 and sw_gen[0].classification == "genuine"
    sp_np_only = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]}, "parts": {"C1": {"polarized": False}}})
    # Review 7: with names compared the singleton swap is in scope and genuine (without, it is out of scope).
    assert all(m.classification == "genuine"
               for m in generate(d_gen, None, spec=sp_np_only, compare_net_names=True) if m.operator == "pin_swap")

    # Spec explicitly declares symmetric: true on custom footprint -> equivalent
    sp_sym = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]}, "parts": {"C1": {"symmetric": True}}})
    sw_sym = [m for m in generate(d_gen, None, spec=sp_sym) if m.operator == "pin_swap"]
    assert len(sw_sym) == 1 and sw_sym[0].classification == "equivalent"

    # Conflict: spec says symmetric: true, board footprint says CP_Radial -> genuine
    b_pol = parse_pcb('(kicad_pcb (footprint "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm" (property "Reference" "C1") '
                      '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))')
    sw_conf = [m for m in generate(d_miss, b_pol, spec=sp_sym, compare_net_names=True) if m.operator in ("pin_swap", "pad_swap")]
    assert len(sw_conf) == 2 and all(m.classification == "genuine" and "conflicts" in m.reason for m in sw_conf)

    # Conflict: spec says polarized: true on stock Device:C -> genuine
    d_cer = parse_netlist(make_net({"C1": ("100nF", "Capacitor_SMD:C_0603_1608Metric")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    d_cer.parts["C1"].lib, d_cer.parts["C1"].libpart = "Device", "C"
    sp_p = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]}, "parts": {"C1": {"polarized": True}}})
    sw_p = [m for m in generate(d_cer, None, spec=sp_p, compare_net_names=True) if m.operator == "pin_swap"]
    assert len(sw_p) == 1 and sw_p[0].classification == "genuine" and "polarized=true" in sw_p[0].reason


@pytest.mark.parametrize("ref,lib,part,want", [
    ("D1", "Device", "D", "genuine"),
    ("LED1", "Device", "LED", "genuine"),
    ("U1", "Amplifier_Operational", "MCP6001R", "genuine"),
    ("J1", "Connector_Generic", "Conn_01x02", "genuine"),
    ("Q1", "Device", "Q_NMOS", "genuine"),
    ("R1", "Device", "R", "equivalent"),
    ("L1", "Device", "L", "equivalent"),
    ("FB1", "Device", "FerriteBead", "equivalent"),
])
def test_diodes_leds_ics_connectors_never_equivalent_while_two_terminal_r_l_fb_are(ref, lib, part, want):
    # Review 7: a stock non-polar footprint of the symbol's family is required positive evidence, so the R / L / FB
    # cases use stock footprints; the same parts on the custom footprint "L:F" are genuine.
    stock_fp = {"R": "Resistor_SMD:R_0603_1608Metric", "L": "Inductor_SMD:L_0603_1608Metric",
                "FerriteBead": "Inductor_SMD:L_0603_1608Metric"}
    for fp, expect in ((stock_fp.get(part, "L:F"), want), ("L:F", "genuine")):
        d = parse_netlist(make_net({ref: ("val", fp)}, {"A": [(ref, "1")], "B": [(ref, "2")]}))
        _set_stock_symbol(d, ref, lib, part)
        b = parse_pcb(f'(kicad_pcb (footprint "{fp}" (property "Reference" "{ref}") '
                      '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))')
        swaps = [m for m in generate(d, b) if m.operator in ("pin_swap", "pad_swap")]
        assert len(swaps) == 2 and all(m.classification == expect for m in swaps), (fp, [m.reason for m in swaps])


def test_three_terminal_resistor_or_extra_board_pad_is_genuine():
    d = parse_netlist(make_net({"R1": ("10k", "L:Pot3")}, {"A": [("R1", "1")], "B": [("R1", "2")], "C": [("R1", "3")]}))
    assert all(m.classification == "genuine" for m in generate(d, None) if m.operator == "pin_swap")

    d2 = parse_netlist(make_net({"R1": ("10k", "L:F")}, {"A": [("R1", "1")], "B": [("R1", "2")]}))
    b3 = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "R1") '
                   '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B")) (pad "3" smd rect)))')
    assert all(m.classification == "genuine" for m in generate(d2, b3) if m.operator in ("pin_swap", "pad_swap"))


# ---- Review 3: board footprint descr/tags and KiCad stock diode/LED/polarised symbols

def test_review3_board_footprint_descr_makes_swaps_genuine():
    """Codex review 3: C1 with C_Radial board footprint and (descr "Polarized electrolytic capacitor")."""
    d = parse_netlist(make_net({"C1": ("10uF", "")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    b = parse_pcb(
        '(kicad_pcb (footprint "Capacitor_THT:C_Radial" '
        '(descr "Polarized electrolytic capacitor") '
        '(property "Reference" "C1") '
        '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))'
    )
    sp = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]}})
    r = run_mutation(sp, d, b, seed=0, cap=100, compare_net_names=True)   # Review 7: names on keeps the swap in scope
    assert r["baseline_clean"]
    swaps = [m for m in r["mutants"] if m["operator"] in ("pin_swap", "pad_swap")]
    assert len(swaps) == 2
    assert all(m["classification"] == "genuine" for m in swaps)
    assert all("board descr" in m["reason"] for m in swaps)
    assert summarise(r)["equivalent"] == []


def test_board_footprint_tags_contribute_polarity_evidence():
    # Polarised tags override stock Device:C symbol -> genuine
    d = parse_netlist(make_net({"C1": ("10uF", "")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    d.parts["C1"].lib, d.parts["C1"].libpart = "Device", "C"
    b_pol = parse_pcb(
        '(kicad_pcb (footprint "Capacitor_THT:C_Radial" '
        '(tags "CP radial electrolytic") '
        '(property "Reference" "C1") '
        '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))'
    )
    swaps = [m for m in generate(d, b_pol) if m.operator in ("pin_swap", "pad_swap")]
    assert len(swaps) == 2 and all(m.classification == "genuine" and "board tags" in m.reason for m in swaps)

    # Non-polarised tags alone on an unknown symbol do NOT establish equivalence without Device:C or symmetric: true
    d_unk = parse_netlist(make_net({"C1": ("10uF", "")}, {"A": [("C1", "1")], "B": [("C1", "2")]}))
    b_np = parse_pcb(
        '(kicad_pcb (footprint "MyLib:Cap2" '
        '(tags "MLCC ceramic 0603") '
        '(property "Reference" "C1") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
    )
    swaps_np = [m for m in generate(d_unk, b_np) if m.operator in ("pin_swap", "pad_swap")]
    assert len(swaps_np) == 2 and all(m.classification == "genuine" for m in swaps_np)


@pytest.mark.parametrize("ref,lib,part", [
    ("R1", "Device", "D"),
    ("R1", "Device", "D_Small"),
    ("R1", "Device", "D_Schottky"),
    ("R1", "Device", "D_Zener"),
    ("R1", "Device", "LED"),
    ("R1", "Device", "LED_Small"),
    ("R1", "Device", "CP"),
    ("R1", "Device", "C_Polarized"),
    ("C1", "Device", "D"),
    ("L1", "Device", "LED"),
    ("FB1", "Device", "C_Polarized"),
    ("R1", "Diode", "1N4148"),
    ("R1", "LED", "LED_0603"),
])
def test_stock_diode_led_and_polarised_symbols_are_genuine_regardless_of_ref_prefix(ref, lib, part):
    """Codex review 3: e.g. two-terminal R1 with libsource Device:D must classify swaps as genuine."""
    net_txt = (
        f'(export (version "E") (components '
        f'(comp (ref "{ref}") (value "1N4148") (footprint "") (libsource (lib "{lib}") (part "{part}")))) '
        f'(nets (net (code "1") (name "A") (node (ref "{ref}") (pin "1"))) '
        f'(net (code "2") (name "B") (node (ref "{ref}") (pin "2")))))'
    )
    d = parse_netlist(net_txt)
    b = parse_pcb(
        f'(kicad_pcb (footprint "Custom:TwoPin" (property "Reference" "{ref}") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
    )
    swaps = [m for m in generate(d, b) if m.operator in ("pin_swap", "pad_swap")]
    assert len(swaps) == 2 and all(m.classification == "genuine" for m in swaps)


def test_diode_or_led_footprint_on_r_ref_is_genuine_while_device_r_stays_equivalent():
    d_r = parse_netlist(
        '(export (version "E") (components '
        '(comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603_1608Metric") (libsource (lib "Device") (part "R")))) '
        '(libparts (libpart (lib "Device") (part "R") (description "Resistor") '
        '(pins (pin (num "1") (name "") (type "passive")) (pin (num "2") (name "") (type "passive"))))) '
        '(libraries (library (logical "Device") (uri "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"))) '
        '(nets (net (code "1") (name "A") (node (ref "R1") (pin "1"))) '
        '(net (code "2") (name "B") (node (ref "R1") (pin "2")))))'
    )
    assert all(m.classification == "equivalent" for m in generate(d_r, None) if m.operator == "pin_swap")

    d_fp = parse_netlist(make_net({"R1": ("1N4148", "")}, {"A": [("R1", "1")], "B": [("R1", "2")]}))
    b_fp = parse_pcb(
        '(kicad_pcb (footprint "Diode_SMD:D_0603_1608Metric" (property "Reference" "R1") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
    )
    swaps = [m for m in generate(d_fp, b_fp) if m.operator in ("pin_swap", "pad_swap")]
    assert len(swaps) == 2 and all(m.classification == "genuine" for m in swaps)


# ---- Review 4 Class 4: positive-only equivalence allow-list, spec symmetric, compare_net_names

def _net_with_symbol(ref, val, fp, lib, libpart, nets, desc="", stock_meta=False):
    desc_sexp = f' (description "{desc}")' if desc else ""
    ls = f' (libsource (lib "{lib}") (part "{libpart}"){desc_sexp})' if (lib or libpart) else ""
    meta_sec = ""
    if stock_meta and lib == "Device" and libpart in _STOCK_DESC:
        meta_sec = (
            f' (libparts (libpart (lib "{lib}") (part "{libpart}") (description "{_STOCK_DESC[libpart]}") '
            f'(pins (pin (num "1") (name "") (type "passive")) (pin (num "2") (name "") (type "passive")))))'
            f' (libraries (library (logical "{lib}") (uri "${{KICAD10_SYMBOL_DIR}}/Device.kicad_sym")))'
        )
    net_parts = []
    for i, (n, pins) in enumerate(nets.items(), 1):
        nodes = " ".join(f'(node (ref "{r}") (pin "{p}"))' for r, p in pins)
        net_parts.append(f'(net (code "{i}") (name "{n}") {nodes})')
    return (
        f'(export (version "E") (components (comp (ref "{ref}") (value "{val}") (footprint "{fp}"){ls})){meta_sec} '
        f'(nets {" ".join(net_parts)}))'
    )


def test_review4_solar_cell_under_r1_is_genuine_and_counted_in_score():
    """Codex review 4: R1 with Device:Solar_Cell on A/B with compare_net_names=True must be genuine, not equivalent."""
    d = parse_netlist(_net_with_symbol(
        "R1", "Solar_Cell", "Custom:Solar2", "Device", "Solar_Cell",
        {"A": [("R1", "1")], "B": [("R1", "2")]}, desc="Single solar cell",
    ))
    b = parse_pcb(
        '(kicad_pcb (footprint "Custom:Solar2" (property "Reference" "R1") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
    )
    sp = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}, "parts": {"R1": {"value": "Solar_Cell"}},
                     "options": {"compare_net_names": True}})
    r = run_mutation(sp, d, b, seed=0, cap=100)
    assert r["baseline_clean"]
    swaps = [m for m in r["mutants"] if m["operator"] in ("pin_swap", "pad_swap")]
    assert len(swaps) == 2
    assert all(m["classification"] == "genuine" and m["detected"] for m in swaps)
    s = summarise(r)
    assert s["equivalent"] == []
    assert s["per_operator"]["pin_swap"]["total"] == 1 and s["per_operator"]["pin_swap"]["detected"] == 1
    assert s["per_operator"]["pad_swap"]["total"] == 1 and s["per_operator"]["pad_swap"]["detected"] == 1


@pytest.mark.parametrize("lib,part", [
    ("Device", "R"), ("Device", "R_Small"), ("Device", "R_US"), ("Device", "R_Small_US"),
    ("Device", "C"), ("Device", "C_Small"),
    ("Device", "L"), ("Device", "L_Small"),
    ("Device", "FerriteBead"), ("Device", "FerriteBead_Small"),
])
def test_review4_stock_nonpolar_allowlist_is_equivalent(lib, part):
    # Review 7: the stock footprint family is now required positive evidence (it used "Custom:TwoPin", which is now
    # genuine: a custom footprint does not establish a non-polar part).
    fp = {"R": "Resistor_SMD:R_0603_1608Metric", "C": "Capacitor_SMD:C_0603_1608Metric"}.get(part[0], "Inductor_SMD:L_0603_1608Metric")
    for footprint, want in ((fp, "equivalent"), ("Custom:TwoPin", "genuine")):
        d = parse_netlist(_net_with_symbol(
            "R1", "10k", footprint, lib, part, {"A": [("R1", "1")], "B": [("R1", "2")]}, stock_meta=True,
        ))
        b = parse_pcb(
            f'(kicad_pcb (footprint "{footprint}" (property "Reference" "R1") '
            '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
        )
        swaps = [m for m in generate(d, b) if m.operator in ("pin_swap", "pad_swap")]
        assert len(swaps) == 2 and all(m.classification == want for m in swaps), (footprint, [m.reason for m in swaps])


@pytest.mark.parametrize("lib,part", [
    (None, None),                      # missing symbol evidence
    ("Custom", "R"),                   # custom library, not stock Device
    ("Device", "Solar_Cell"),
    ("Device", "D"),
    ("Device", "LED"),
    ("Device", "C_Polarized"),
    ("Device", "Fuse"),
    ("Device", "Thermistor"),
])
def test_review4_missing_or_unknown_symbol_without_spec_symmetric_is_genuine(lib, part):
    d = parse_netlist(_net_with_symbol(
        "R1", "10k", "Resistor_SMD:R_0603_1608Metric", lib, part, {"A": [("R1", "1")], "B": [("R1", "2")]},
    ))
    swaps = [m for m in generate(d, None) if m.operator == "pin_swap"]
    assert len(swaps) == 1 and swaps[0].classification == "genuine"


def test_review4_spec_symmetric_true_and_false_override_rules():
    # Unknown symbol + spec symmetric: true -> equivalent
    d_unk = parse_netlist(_net_with_symbol(
        "X1", "10k", "Custom:TwoPin", "Custom", "MyRes", {"A": [("X1", "1")], "B": [("X1", "2")]},
    ))
    sp_sym = parse_spec({"nets": {"A": ["X1.1"], "B": ["X1.2"]}, "parts": {"X1": {"symmetric": True}}})
    assert all(m.classification == "equivalent" for m in generate(d_unk, None, spec=sp_sym) if m.operator == "pin_swap")

    # Stock Device:R + spec symmetric: false -> genuine
    d_r = parse_netlist(_net_with_symbol(
        "R1", "10k", "Resistor_SMD:R_0603_1608Metric", "Device", "R", {"A": [("R1", "1")], "B": [("R1", "2")]},
    ))
    sp_nosym = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}, "parts": {"R1": {"symmetric": False}}})
    assert all(m.classification == "genuine"
               for m in generate(d_r, None, spec=sp_nosym, compare_net_names=True) if m.operator == "pin_swap")


def test_review4_compare_net_names_makes_singleton_net_swap_genuine_even_for_device_r():
    d = parse_netlist(_net_with_symbol(
        "R1", "10k", "Resistor_SMD:R_0603_1608Metric", "Device", "R", {"A": [("R1", "1")], "B": [("R1", "2")]},
        stock_meta=True,
    ))
    b = parse_pcb(
        '(kicad_pcb (footprint "Resistor_SMD:R_0603_1608Metric" (property "Reference" "R1") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))'
    )
    sp_off = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}})
    r_off = run_mutation(sp_off, d, b, seed=0, cap=100)
    assert all(m["classification"] == "equivalent" for m in r_off["mutants"] if m["operator"] in ("pin_swap", "pad_swap"))

    # With compare_net_names=True, swapping R1.1 and R1.2 exchanges compared net names A <-> B -> genuine!
    r_on = run_mutation(sp_off, d, b, seed=0, cap=100, compare_net_names=True)
    swaps_on = [m for m in r_on["mutants"] if m["operator"] in ("pin_swap", "pad_swap")]
    assert len(swaps_on) == 2 and all(m["classification"] == "genuine" and m["detected"] for m in swaps_on)

    # On multi-pin nets, compare_net_names=True does NOT change net names when Device:R swaps -> still equivalent!
    txt_multi = (
        '(export (version "E") (components '
        '(comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603_1608Metric") (libsource (lib "Device") (part "R"))) '
        '(comp (ref "R2") (value "10k") (footprint "Resistor_SMD:R_0603_1608Metric") (libsource (lib "Device") (part "R")))) '
        '(libparts (libpart (lib "Device") (part "R") (description "Resistor") '
        '(pins (pin (num "1") (name "") (type "passive")) (pin (num "2") (name "") (type "passive"))))) '
        '(libraries (library (logical "Device") (uri "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"))) '
        '(nets (net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1"))) '
        '(net (code "2") (name "B") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))'
    )
    d_m = parse_netlist(txt_multi)
    sp_m = parse_spec({"nets": {"A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]}, "options": {"compare_net_names": True}})
    r_m = run_mutation(sp_m, d_m, None, seed=0, cap=100)
    assert all(m["classification"] == "equivalent" for m in r_m["mutants"] if m["operator"] == "pin_swap")


# ---- Review 4 Class 5: every mutation produces exactly its stated defect (shared unconnected-* & verification)

def test_review4_shared_unconnected_netlist_mutations_match_stated_defects():
    """Codex review 4: U1.1 & U1.2 on unconnected-x, U1.3 & U1.4 on A; spec names first pair X."""
    d = parse_netlist(make_net(
        {"U1": ("IC", "")},
        {"unconnected-x": [("U1", "1"), ("U1", "2")], "A": [("U1", "3"), ("U1", "4")]},
    ))
    sp = parse_spec({"nets": {"X": ["U1.1", "U1.2"], "A": ["U1.3", "U1.4"]}})
    assert check_design(sp, d) == []

    ms = generate(d, None, seed=0, cap=100, spec=sp)
    assert all(m.classification != "invalid" for m in ms)

    # Opening U1.1 must NOT make U1.2 disappear from effective connectivity
    open_1 = next(m for m in ms if m.operator == "pin_open" and "U1.1" in m.description)
    assert ("U1", "1") not in open_1.design.connected_pins()
    assert ("U1", "2") in open_1.design.connected_pins()
    assert frozenset(open_1.design.nets().values()) == frozenset({
        frozenset({("U1", "2")}),
        frozenset({("U1", "3"), ("U1", "4")}),
    })

    # Moving U1.1 to A must NOT make U1.2 disappear
    move_1 = next(m for m in ms if m.operator == "pin_moved" and "U1.1" in m.description)
    assert ("U1", "2") in move_1.design.connected_pins()
    assert frozenset(move_1.design.nets().values()) == frozenset({
        frozenset({("U1", "2")}),
        frozenset({("U1", "1"), ("U1", "3"), ("U1", "4")}),
    })

    # Splitting unconnected-x must produce TWO effective groups ({U1.1} and {U1.2}), not one!
    split_u = next(m for m in ms if m.operator == "net_split" and "split net unconnected-x:" in m.description)
    assert len(split_u.design.nets()) == 3
    assert frozenset(split_u.design.nets().values()) == frozenset({
        frozenset({("U1", "1")}),
        frozenset({("U1", "2")}),
        frozenset({("U1", "3"), ("U1", "4")}),
    })


def test_review4_part_removed_preserves_other_parts_pin_on_shared_unconnected():
    d = parse_netlist(make_net(
        {"R1": ("10k", ""), "U1": ("IC", "")},
        {"unconnected-x": [("R1", "1"), ("U1", "1")], "A": [("R1", "2"), ("U1", "2")]},
    ))
    ms = generate(d, None, seed=0, cap=100)
    rem_r1 = next(m for m in ms if m.operator == "part_removed" and m.description == "remove part R1")
    assert rem_r1.classification == "genuine"
    assert ("U1", "1") in rem_r1.design.connected_pins()
    assert frozenset(rem_r1.design.nets().values()) == frozenset({
        frozenset({("U1", "1")}),
        frozenset({("U1", "2")}),
    })


def test_review4_board_two_pad_shared_unconnected_divergent_mutants_marked_invalid():
    """On a 2-pad shared unconnected-x board net, clearing/moving/removing one pad unshares the other -> invalid."""
    d = parse_netlist(make_net(
        {"U1": ("IC", "L:F")},
        {"unconnected-x": [("U1", "1"), ("U1", "2")], "A": [("U1", "3"), ("U1", "4")]},
    ))
    b = parse_pcb(make_pcb({"U1": ("L:F", {"1": "unconnected-x", "2": "unconnected-x", "3": "A", "4": "A"})}))
    ms = generate(d, b, seed=0, cap=100)
    for op in ("pad_net_cleared", "pad_net_changed", "pad_removed"):
        u1_1 = [m for m in ms if m.operator == op and "U1.1" in m.description]
        assert len(u1_1) == 1
        assert u1_1[0].classification == "invalid" and u1_1[0].reason
        # Meanwhile pad U1.3 on ordinary net A stays genuine!
        u1_3 = [m for m in ms if m.operator == op and "U1.3" in m.description]
        assert len(u1_3) == 1 and u1_3[0].classification == "genuine"

    # With 3 pads on unconnected-x, modifying 1 pad leaves 2 shared pads -> genuine!
    d3 = parse_netlist(make_net(
        {"U1": ("IC", "L:F")},
        {"unconnected-x": [("U1", "1"), ("U1", "2"), ("U1", "3")], "A": [("U1", "4")]},
    ))
    b3 = parse_pcb(make_pcb({"U1": ("L:F", {"1": "unconnected-x", "2": "unconnected-x", "3": "unconnected-x", "4": "A"})}))
    ms3 = generate(d3, b3, seed=0, cap=100)
    for op in ("pad_net_cleared", "pad_net_changed", "pad_removed"):
        u1_1 = [m for m in ms3 if m.operator == op and "U1.1" in m.description]
        assert len(u1_1) == 1 and u1_1[0].classification == "genuine"


def test_review4_divergent_mutant_classified_invalid_and_excluded_from_score():
    from circuitverify.mutate import Mutant, classify_mutant
    d = parse_netlist(make_net({"U1": ("IC", "")}, {"A": [("U1", "1"), ("U1", "2")], "B": [("U1", "3"), ("U1", "4")]}))
    # Construct a broken pin_open mutant that opens TWO pins instead of one
    bad = d.clone()
    bad.pins[("U1", "1")] = "unconnected-1"
    bad.pins[("U1", "2")] = "unconnected-2"
    m = Mutant("pin_open-001", "pin_open", "open pin U1.1 (was on A)", design=bad,
               meta={"pin": ("U1", "1"), "src_net": "A"})
    cls, reason = classify_mutant(d, None, m)
    assert cls == "invalid" and reason


# ---- Review 5 Defect 3: equivalence requires consistent positive evidence (libraries + libparts + footprints + spec)

def _full_two_pin_net(
    ref="U1",
    lib="Device",
    part="C",
    fp="Capacitor_SMD:C_0603_1608Metric",
    val="10uF",
    lib_uri="${KICAD10_SYMBOL_DIR}/Device.kicad_sym",
    lp_desc="Unpolarized capacitor",
    lp_pins=(("1", "", "passive"), ("2", "", "passive")),
    include_libparts=True,
    include_libraries=True,
    node_pinfuncs=None,
    node_pintypes=None,
):
    parts_sec = (
        f'(components '
        f'(comp (ref "{ref}") (value "{val}") (footprint "{fp}") (libsource (lib "{lib}") (part "{part}"))) '
        f'(comp (ref "J1") (value "Conn_01x02") (footprint "Connector_PinHeader:PinHeader_1x02") '
        f'(libsource (lib "Connector_Generic") (part "Conn_01x02"))))'
    )
    lp_sec = ""
    if include_libparts:
        pins_s = " ".join(
            f'(pin (num "{num}") (name "{name}") (type "{ptype}"))'
            for num, name, ptype in lp_pins
        )
        desc_s = f' (description "{lp_desc}")' if lp_desc is not None else ""
        lp_sec = f' (libparts (libpart (lib "{lib}") (part "{part}"){desc_s} (pins {pins_s})))'
    libs_sec = ""
    if include_libraries:
        libs_sec = f' (libraries (library (logical "{lib}") (uri "{lib_uri}")))'

    def _node(r, p):
        extra = ""
        if r == ref and node_pinfuncs and p in node_pinfuncs:
            extra += f' (pinfunction "{node_pinfuncs[p]}")'
        if r == ref and node_pintypes and p in node_pintypes:
            extra += f' (pintype "{node_pintypes[p]}")'
        return f'(node (ref "{r}") (pin "{p}"){extra})'

    nets_sec = (
        f'(nets '
        f'(net (code "1") (name "A") {_node(ref, "1")} (node (ref "J1") (pin "1"))) '
        f'(net (code "2") (name "B") {_node(ref, "2")} (node (ref "J1") (pin "2"))))'
    )
    return f'(export (version "E") {parts_sec}{lp_sec}{libs_sec} {nets_sec})'


def _full_two_pin_board(ref="U1", fp="Capacitor_SMD:C_0603_1608Metric"):
    return parse_pcb(
        f'(kicad_pcb (version 20260206) (generator "pcbnew") '
        f'(footprint "{fp}" (property "Reference" "{ref}") '
        f'(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))) '
        f'(footprint "Connector_PinHeader:PinHeader_1x02" (property "Reference" "J1") '
        f'(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))'
    )


def test_review5_reported_project_local_device_c_polarized_is_genuine():
    """Codex review 5 defect 3: U1 with Device:C mapped to project-local library + libparts Polarized capacitor & +/- pins."""
    d = parse_netlist(_full_two_pin_net(
        ref="U1",
        lib="Device",
        part="C",
        lib_uri="${KIPRJMOD}/Device.kicad_sym",
        lp_desc="Polarized capacitor",
        lp_pins=(("1", "+", "passive"), ("2", "\u2212", "passive")),
    ))
    b = _full_two_pin_board(ref="U1")
    sp = parse_spec({"nets": {"A": ["U1.1", "J1.1"], "B": ["U1.2", "J1.2"]}})
    r = run_mutation(sp, d, b, seed=0, cap=100)
    assert r["baseline_clean"]
    swaps = [m for m in r["mutants"] if m["operator"] in ("pin_swap", "pad_swap") and "U1." in m["description"]]
    assert len(swaps) == 2
    assert all(m["classification"] == "genuine" and m["detected"] and m["reason"] for m in swaps)
    assert summarise(r)["equivalent"] == []


@pytest.mark.parametrize("case,kwargs,board_fp", [
    # Description only in libparts contradicts non-polar
    ("desc_only_polarized", {"lp_desc": "Polarized capacitor"}, None),
    ("desc_only_electrolytic", {"lp_desc": "Electrolytic capacitor"}, None),
    ("desc_only_tantalum", {"lp_desc": "Tantalum capacitor"}, None),
    ("desc_only_diode", {"lp_desc": "Schottky diode"}, None),
    ("desc_missing", {"lp_desc": None}, None),
    # Pin names only in libparts contradict symmetric passive
    ("pin_names_plus_ascii_minus", {"lp_pins": (("1", "+", "passive"), ("2", "-", "passive"))}, None),
    ("pin_names_plus_unicode_minus", {"lp_pins": (("1", "+", "passive"), ("2", "\u2212", "passive"))}, None),
    ("pin_names_anode_cathode", {"lp_pins": (("1", "A", "passive"), ("2", "K", "passive"))}, None),
    ("pin_names_asymmetric", {"lp_pins": (("1", "Pin_1", "passive"), ("2", "Pin_2", "passive"))}, None),
    # Pin types only in libparts contradict passive
    ("pin_types_input_output", {"lp_pins": (("1", "", "input"), ("2", "", "output"))}, None),
    # Pin count only in libparts (3-pin symbol even though only 2 pins appear in nets)
    ("pin_count_three", {"lp_pins": (("1", "", "passive"), ("2", "", "passive"), ("3", "", "passive"))}, None),
    ("pin_count_zero", {"lp_pins": ()}, None),
    # Node-level pinfunction / pintype contradicts
    ("node_pinfunction_polar", {"node_pinfuncs": {"1": "+", "2": "-"}}, None),
    ("node_pintype_power", {"node_pintypes": {"1": "power_in", "2": "passive"}}, None),
    # Project-local library mapping alone (even with clean libparts)
    ("project_local_lib_uri", {"lib_uri": "${KIPRJMOD}/Device.kicad_sym"}, None),
    ("relative_lib_uri", {"lib_uri": "./libs/Device.kicad_sym"}, None),
    ("missing_libraries_section", {"include_libraries": False}, None),
    # Missing libparts section
    ("missing_libparts_section", {"include_libparts": False}, None),
    # Polarised footprint on board only
    ("polarised_board_footprint", {"fp": ""}, "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm"),
    # Polarised footprint on netlist and board
    ("polarised_netlist_footprint", {"fp": "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm"}, "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm"),
])
def test_review5_missing_or_contradictory_evidence_makes_swap_genuine(case, kwargs, board_fp):
    d = parse_netlist(_full_two_pin_net(**kwargs))
    b = _full_two_pin_board(fp=board_fp or kwargs.get("fp") or "Capacitor_SMD:C_0603_1608Metric")
    sp = parse_spec({"nets": {"A": ["U1.1", "J1.1"], "B": ["U1.2", "J1.2"]}})
    swaps = [m for m in generate(d, b, seed=0, cap=100, spec=sp) if m.operator in ("pin_swap", "pad_swap") and "U1." in m.description]
    assert len(swaps) == 2, case
    assert all(m.classification == "genuine" and m.reason for m in swaps), (case, [(m.classification, m.reason) for m in swaps])


def test_review5_consistent_stock_device_entry_remains_equivalent():
    d = parse_netlist(_full_two_pin_net(
        ref="C1",
        lib="Device",
        part="C",
        fp="Capacitor_SMD:C_0603_1608Metric",
        val="100nF",
        lib_uri="${KICAD10_SYMBOL_DIR}/Device.kicad_sym",
        lp_desc="Unpolarized capacitor",
        lp_pins=(("1", "", "passive"), ("2", "", "passive")),
    ))
    b = _full_two_pin_board(ref="C1")
    sp = parse_spec({"nets": {"A": ["C1.1", "J1.1"], "B": ["C1.2", "J1.2"]}})
    swaps = [m for m in generate(d, b, seed=0, cap=100, spec=sp) if m.operator in ("pin_swap", "pad_swap") and "C1." in m.description]
    assert len(swaps) == 2
    assert all(m.classification == "equivalent" for m in swaps)


# ---- Review 5 Defect 4: text report wording for invalid / equivalent mutants must match JSON

def test_review5_invalid_mutant_report_matches_json_for_shared_unconnected_case(tmp_path, capsys):
    """Codex review 5 defect 4: pad_net_cleared-001 on shared unconnected-x is applied & evaluated, never 'not applied'."""
    import json
    from circuitverify.cli import main

    s_path = tmp_path / "s.yaml"
    n_path = tmp_path / "n.net"
    b_path = tmp_path / "b.kicad_pcb"
    j_path = tmp_path / "out.json"
    s_path.write_text("nets:\n  X: [U1.1, U1.2]\n  A: [U1.3, U1.4]\n")
    n_path.write_text(make_net(
        {"U1": ("IC", "L:F")},
        {"unconnected-x": [("U1", "1"), ("U1", "2")], "A": [("U1", "3"), ("U1", "4")]},
    ))
    b_path.write_text(make_pcb({"U1": ("L:F", {"1": "unconnected-x", "2": "unconnected-x", "3": "A", "4": "A"})}))

    assert main(["mutate", str(s_path), str(n_path), "--pcb", str(b_path), "--json", str(j_path)]) == 0
    text = capsys.readouterr().out
    rep = json.loads(j_path.read_text())

    pnc = next(m for m in rep["mutants"] if m["id"] == "pad_net_cleared-001")
    assert pnc["classification"] == "invalid"
    assert pnc["applied"] is True
    assert pnc["evaluated"] is True
    assert pnc["detected"] is True
    assert "pad_net_mismatch" in pnc["finding_kinds"]

    inv_entry = next(m for m in rep["summary"]["invalid"] if m["id"] == "pad_net_cleared-001")
    assert inv_entry["applied"] is True and inv_entry["detected"] is True
    assert "pad_net_mismatch" in inv_entry["finding_kinds"]

    assert "not applied" not in text.lower()
    pnc_line = next(line for line in text.splitlines() if "pad_net_cleared-001:" in line)
    assert "applied and evaluated" in pnc_line
    assert "pad_net_mismatch" in pnc_line


def test_review5_report_text_matches_json_for_not_applied_applied_invalid_and_equivalent(monkeypatch):
    from circuitverify import mutate as mod_mutate
    from circuitverify.report import mutate_report, mutate_text

    # 1) Not-applied invalid mutant (value_changed returns None) + equivalent (flagged) + equivalent (not flagged)
    d = parse_netlist(_full_two_pin_net(
        ref="C1", lib="Device", part="C", fp="Capacitor_SMD:C_0603_1608Metric", val="100nF",
        lib_uri="${KICAD10_SYMBOL_DIR}/Device.kicad_sym", lp_desc="Unpolarized capacitor",
        lp_pins=(("1", "", "passive"), ("2", "", "passive")),
    ))
    sp = parse_spec({
        "nets": {"A": ["C1.1", "J1.1"], "B": ["C1.2", "J1.2"]},
        "parts": {"C1": {"value": "100nF"}},
    })
    orig_cv = mod_mutate.change_value
    monkeypatch.setattr(mod_mutate, "change_value", lambda v: None if v == "100nF" else orig_cv(v))
    res = run_mutation(sp, d, None, seed=0, cap=100)
    s = summarise(res)
    rep = mutate_report(res, s, {"tool_version": "t", "created_utc": "u", "files": []}, {}, False, False)
    text = mutate_text(rep)

    inv_vc = next(m for m in s["invalid"] if m["id"].startswith("value_changed"))
    assert inv_vc["applied"] is False and inv_vc["evaluated"] is False and inv_vc["detected"] is False
    vc_line = next(line for line in text.splitlines() if f"{inv_vc['id']}:" in line)
    assert "not applied" in vc_line

    # Equivalent flagged matches JSON
    assert len(s["equivalent_flagged"]) == 1
    eq_id = s["equivalent_flagged"][0]["id"]
    assert eq_id in text and "false alarms" in text

    # 2) Applied & evaluated but NOT flagged invalid mutant
    res2 = {
        "baseline_clean": True, "baseline_findings": [], "seed": 0, "cap_per_operator": 60,
        "mutants": [{
            "id": "pin_open-001", "operator": "pin_open", "description": "open pin U1.1",
            "applied": True, "evaluated": True, "detected": False, "finding_kinds": [],
            "classification": "invalid", "reason": "diverged from stated fault",
        }],
    }
    s2 = summarise(res2)
    rep2 = mutate_report(res2, s2, {"tool_version": "t", "created_utc": "u", "files": []}, {}, False, False)
    text2 = mutate_text(rep2)
    assert "not applied" not in text2.lower()
    line2 = next(line for line in text2.splitlines() if "pin_open-001:" in line)
    assert "applied and evaluated, not flagged" in line2




# ---- Review 4 Class 6: generated mutations stay within supported input constraints

@pytest.mark.parametrize("old", [
    "4k" + "1" * 62,                              # reported: 64-char RKM infix (was emitting 66 chars)
    "4n" + "1" * 62,                              # 64-char capacitor RKM infix
    "2R" + "1" * 62,                              # 64-char ohm RKM infix
    "1." + "1" * 62,                              # 64-char plain decimal
    "9." + "9" * 60 + "9Ω",                       # 64-char plain decimal with 1-char unit
    "9." + "9" * 58 + "9ohm",                     # 64-char plain decimal with 3-char unit
    "999999999999999." + "9" * 47 + "Ω",          # 64-char near 1e15 ceiling
    "0." + "0" * 14 + "1" * 48,                   # 64-char near 1e-15 floor
    "0." + "0" * 14 + "1" * 47 + "F",             # 64-char near 1e-15 floor with unit
    "1." + "0" * 61 + "1",                        # 64-char high-precision decimal
    "1000000000000000",                           # exact 1e15 ceiling
    "1000000000000000F",                          # exact 1e15 ceiling with unit
    "1000000GΩ",                                  # exact 1e15 ceiling with prefix & unit
    "0.000000000000001",                          # exact 1e-15 floor
    "0.001pF",                                    # exact 1e-15 floor with prefix & unit
])
def test_review4_near_limit_quantity_mutations_stay_within_normaliser_limits(old):
    from circuitverify.values import _MAX_TEXT_LEN, mutate_quantity
    q_old = normalise_quantity(old)
    assert q_old is not None, f"fixture {old!r} should parse as a valid quantity"
    new = mutate_quantity(old)
    assert new is not None and len(new) <= _MAX_TEXT_LEN, f"{old!r} -> {new!r} (len={len(new) if new else None})"
    q_new = normalise_quantity(new)
    assert q_new is not None, f"{old!r} -> {new!r} failed to re-parse as quantity"
    assert q_new.unit == q_old.unit
    assert q_new.value != q_old.value
    assert not values_equal(new, old)


def test_review4_64_char_rkm_value_changed_mutant_is_valid_quantity_end_to_end():
    from circuitverify.values import _MAX_TEXT_LEN
    val64 = "4k" + "1" * 62
    assert len(val64) == _MAX_TEXT_LEN
    d = parse_netlist(make_net({"R1": (val64, "Resistor_SMD:R_0603_1608Metric")}, {"A": [("R1", "1")], "B": [("R1", "2")]}))
    ms = [m for m in generate(d, None, seed=0, cap=100) if m.operator == "value_changed"]
    assert len(ms) == 1
    assert ms[0].classification == "genuine"
    new_v = ms[0].design.parts["R1"].value
    assert len(new_v) <= _MAX_TEXT_LEN
    qn = normalise_quantity(new_v)
    assert qn is not None and qn.unit == "ohm" and not values_equal(new_v, val64)


def test_review4_unmutable_quantity_is_marked_invalid(monkeypatch):
    from circuitverify import mutate as mut_mod
    d = parse_netlist(make_net({"R1": ("10k", "")}, {"A": [("R1", "1")]}))
    monkeypatch.setattr(mut_mod, "mutate_quantity", lambda s: None)
    ms = [m for m in generate(d, None, seed=0, cap=100) if m.operator == "value_changed"]
    assert len(ms) == 1
    assert ms[0].classification == "invalid" and ms[0].reason
