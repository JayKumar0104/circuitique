import os

import pytest

from circuitverify.model import LoadError, norm_net
from circuitverify.netlist import load_netlist, parse_netlist
from helpers import make_net

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")


def test_norm_net():
    assert norm_net("/FILT") == "FILT"
    assert norm_net("+5V") == "+5V"
    assert norm_net("unconnected-(U1-NC-Pad4)") is None
    assert norm_net("") is None
    assert norm_net(None) is None
    assert norm_net("/sheet/NET") == "sheet/NET"


def test_parse_small():
    d = parse_netlist(make_net({"R1": ("10k", "Resistor_SMD:R_0603_1608Metric"), "R2": ("1k", "")},
                               {"/A": [("R1", "1"), ("R2", "1")], "GND": [("R1", "2")], "unconnected-(R2-Pad2)": [("R2", "2")]}))
    assert d.parts["R1"].value == "10k"
    assert d.parts["R2"].footprint is None
    assert d.tool == "Eeschema 10.0.8"
    assert d.nets() == {"A": frozenset({("R1", "1"), ("R2", "1")}), "GND": frozenset({("R1", "2")})}
    assert d.pins[("R2", "2")].startswith("unconnected-")


def test_quoted_net_name_with_space_and_parens():
    d = parse_netlist(make_net({"R1": ("1k", "")}, {"/My Net (a)": [("R1", "1")]}))
    assert d.pins[("R1", "1")] == "/My Net (a)"


def test_example_netlist_loads():
    d = load_netlist(os.path.join(EXAMPLE, "opamp_buffer.net"))
    assert len(d.parts) == 11
    assert d.parts["U1"].value == "MCP6001R"
    assert ("U1", "5") in d.connected_pins()
    assert len(d.nets()) == 7


def test_not_a_netlist():
    with pytest.raises(LoadError):
        parse_netlist("(kicad_sch (version 1))")


def test_missing_sections():
    with pytest.raises(LoadError):
        parse_netlist("(export (version E))")


def test_duplicate_ref_and_pin():
    with pytest.raises(LoadError):
        parse_netlist(make_net({"R1": ("1", "")}, {}).replace(") (nets", '(comp (ref "R1") (value "2") (footprint ""))) (nets', 1))
    with pytest.raises(LoadError):
        parse_netlist(make_net({"R1": ("1", "")}, {"A": [("R1", "1")], "B": [("R1", "1")]}))


def test_missing_file(tmp_path):
    with pytest.raises(LoadError):
        load_netlist(str(tmp_path / "nope.net"))


def test_syntax_error_reported_as_loaderror(tmp_path):
    p = tmp_path / "bad.net"
    p.write_text("(export (components")
    with pytest.raises(LoadError):
        load_netlist(str(p))


def test_same_node_twice_in_one_net_is_accepted():
    d = parse_netlist(make_net({"U1": ("x", "")}, {"A": [("U1", "1"), ("U1", "1")]}))
    assert d.nets() == {"A": frozenset({("U1", "1")})}


# ---- Review A1: malformed records are LoadErrors; undeclared refs and duplicates are rejected

BASE = make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")], "B": [("R1", "2")]})


@pytest.mark.parametrize("old,new", [
    ('(ref "R1")', "(ref (oops more))"),
    ('(value "1k")', "(value)"),
    ('(name "A")', "(name (oops more))"),
    ('(pin "1") (pintype "passive"))\n(node (ref "R2")', '(pin (x y)) (pintype "passive"))\n(node (ref "R2")'),
    ("(components", "(components (comp (ref))"),
    ('(name "B")', '(name "B" "extra")'),
])
def test_malformed_records_raise_loaderror(old, new):
    assert old in BASE
    with pytest.raises(LoadError):
        parse_netlist(BASE.replace(old, new, 1))


def test_undeclared_ref_in_net_node_is_an_error():
    with pytest.raises(LoadError, match="X9"):
        parse_netlist(make_net({"R1": ("1k", "")}, {"A": [("R1", "1"), ("X9", "1")]}))


@pytest.mark.parametrize("old,new", [
    ('(ref "R1") (value "1k")', '(ref "R1") (ref "R2") (value "1k")'),
    ('(value "1k") (footprint "")', '(value "1k") (value "2k") (footprint "")'),
    ('(name "A")', '(name "A") (name "C")'),
])
def test_duplicate_fields_are_rejected(old, new):
    assert old in BASE
    with pytest.raises(LoadError, match="more than once|duplicate"):
        parse_netlist(BASE.replace(old, new, 1))


def test_duplicate_sections_are_rejected():
    with pytest.raises(LoadError):
        parse_netlist(BASE[:-1] + " (nets))")
    with pytest.raises(LoadError):
        parse_netlist(BASE[:-1] + " (components))")


def test_escaped_r_in_a_name_is_kept_distinct():
    d = parse_netlist(BASE.replace('(name "B")', r'(name "A\rB")', 1))
    assert r"A" + "\r" + "B" in set(d.pins.values())
