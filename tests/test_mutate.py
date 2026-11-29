"""Known-answer tests for each mutation operator, on a small synthetic design."""
import copy

import pytest

from circuitverify.check import check_board, check_design
from circuitverify.model import norm_net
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


def test_pin_swap(mutants):
    for m in by_op(mutants, "pin_swap"):
        changed = [p for p in NL.pins if m.design.pins[p] != NL.pins[p]]
        assert len(changed) == 2 and changed[0][0] == changed[1][0]            # two pins of one part
        assert {m.design.pins[changed[0]], m.design.pins[changed[1]]} == {NL.pins[changed[0]], NL.pins[changed[1]]}
    # J1.1 / J1.2 swap is among them and is found as two moved pins
    m = next(m for m in by_op(mutants, "pin_swap") if "J1.1" in m.description and "J1.2" in m.description)
    assert sorted(f.kind for f in evaluate(SP, NL, BD, m)) == ["moved_pin", "moved_pin"]


def test_pin_moved(mutants):
    for m in by_op(mutants, "pin_moved"):
        changed = [p for p in NL.pins if m.design.pins[p] != NL.pins[p]]
        assert len(changed) == 1 and norm_net(m.design.pins[changed[0]]) in set(NL.nets()) - {norm_net(NL.pins[changed[0]])}
        assert evaluate(SP, NL, BD, m)


def test_pin_open(mutants):
    for m in by_op(mutants, "pin_open"):
        changed = [p for p in NL.pins if m.design.pins[p] != NL.pins[p]]
        assert len(changed) == 1 and norm_net(m.design.pins[changed[0]]) is None
        assert "missing_pin" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_nets_merged(mutants):
    for m in by_op(mutants, "nets_merged"):
        assert len(m.design.nets()) == len(NL.nets()) - 1
        assert "merged_nets" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_net_split(mutants):
    assert len(by_op(mutants, "net_split")) == 3          # IN, MID, GND have >= 2 pins
    for m in by_op(mutants, "net_split"):
        assert len(m.design.nets()) == len(NL.nets()) + 1
        assert evaluate(SP, NL, BD, m)


def test_value_changed(mutants):
    for m in by_op(mutants, "value_changed"):
        ref = next(r for r in NL.parts if NL.parts[r].value != m.design.parts[r].value)
        assert m.design.parts[ref].value != NL.parts[ref].value
    # J1 has no value in the spec: its mutant must be reported as undetected, the others detected
    det = {m.id: bool(evaluate(SP, NL, BD, m)) for m in by_op(mutants, "value_changed")}
    undetected = [m for m in by_op(mutants, "value_changed") if not det[m.id]]
    assert [u.description.split()[3] for u in undetected] == ["J1:"]


def test_footprint_changed(mutants):
    for m in by_op(mutants, "footprint_changed"):
        assert any(m.design.parts[r].footprint != NL.parts[r].footprint for r in NL.parts)
    assert "footprint_mismatch" in {f.kind for m in by_op(mutants, "footprint_changed") for f in evaluate(SP, NL, BD, m)}


def test_part_removed(mutants):
    for m in by_op(mutants, "part_removed"):
        assert len(m.design.parts) == len(NL.parts) - 1
        assert "missing_part" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_part_added(mutants):
    for m in by_op(mutants, "part_added"):
        assert len(m.design.parts) == len(NL.parts) + 1
        assert "extra_part" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_pad_net_changed(mutants):
    for m in by_op(mutants, "pad_net_changed"):
        assert m.design is None and m.board is not None
        assert "pad_net_mismatch" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_pad_net_cleared(mutants):
    for m in by_op(mutants, "pad_net_cleared"):
        assert "pad_net_mismatch" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_pad_swap(mutants):
    assert by_op(mutants, "pad_swap")
    for m in by_op(mutants, "pad_swap"):
        assert "pad_net_mismatch" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_board_footprint_removed(mutants):
    for m in by_op(mutants, "board_footprint_removed"):
        assert "board_missing_part" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_pad_removed(mutants):
    for m in by_op(mutants, "pad_removed"):
        assert "pad_missing" in {f.kind for f in evaluate(SP, NL, BD, m)}


def test_without_board_no_board_operators():
    ms = generate(NL, None, seed=0, cap=1000)
    assert not {m.operator for m in ms} & set(BOARD_OPERATORS)


def test_run_and_summary():
    r = run_mutation(SP, NL, BD, seed=0, cap=1000)
    s = summarise(r)
    assert r["baseline_clean"] and s["total"] == len(r["mutants"]) and s["total"] > 50
    # the spec states no J1 value and footprints only for R1: those four mutants cannot be seen
    assert s["undetected"] == len(s["undetected_ids"]) == 4
    assert s["per_operator"]["footprint_changed"] == {"total": 4, "detected": 1}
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
