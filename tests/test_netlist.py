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


# ---- Class 1: ambiguous and conflicting netlist net identities

def test_norm_net_is_idempotent_and_handles_slashes():
    assert norm_net("/") is None
    assert norm_net("///") is None
    assert norm_net("/unconnected-(R1-Pad1)") is None
    assert norm_net("//FILT") == "FILT"
    for s in [None, "", "/", "///", "/FILT", "//FILT", "/sheet/NET", "+5V", "unconnected-x", "/unconnected-x"]:
        assert norm_net(norm_net(s)) == norm_net(s)


@pytest.mark.parametrize("net_a,net_b", [
    ("A", "/A"),
    ("sheet/A", "/sheet/A"),
    ("/A", "//A"),
    ("unconnected-(R1-Pad1)", "unconnected-(R1-Pad1)"),
    ("unconnected-(R1-Pad1)", "/unconnected-(R1-Pad1)"),
])
def test_ambiguous_or_duplicate_netlist_names_rejected(net_a, net_b):
    txt = (f'(export (version "E") (components (comp (ref "R1") (value "1k") (footprint ""))) '
           f'(nets (net (code "1") (name "{net_a}") (node (ref "R1") (pin "1"))) '
           f'(net (code "2") (name "{net_b}") (node (ref "R1") (pin "2")))))')
    with pytest.raises(LoadError):
        parse_netlist(txt)


@pytest.mark.parametrize("code_a,code_b", [
    ('"1"', '"01"'),
    ('"1"', '1'),
    ('"-1"', '"2"'),
    ('""', '"2"'),
    ('"' + "1" * 4301 + '"', '"2"'),
])
def test_conflicting_or_invalid_netlist_codes_rejected(code_a, code_b):
    txt = (f'(export (version "E") (components (comp (ref "R1") (value "1k") (footprint ""))) '
           f'(nets (net (code {code_a}) (name "A") (node (ref "R1") (pin "1"))) '
           f'(net (code {code_b}) (name "B") (node (ref "R1") (pin "2")))))')
    with pytest.raises(LoadError):
        parse_netlist(txt)


@pytest.mark.parametrize("bad_name", ["", "/", "///"])
def test_empty_or_slash_only_netlist_names_rejected(bad_name):
    txt = (f'(export (version "E") (components (comp (ref "R1") (value "1k") (footprint ""))) '
           f'(nets (net (code "1") (name "{bad_name}") (node (ref "R1") (pin "1")))))')
    with pytest.raises(LoadError):
        parse_netlist(txt)


# ---- Class 2: unexpected entries in components/nets and syntax errors as LoadError

@pytest.mark.parametrize("txt", [
    '(export (components (component (ref "R1"))) (nets))',
    '(export (components junk) (nets))',
    '(export (components (comp (ref "R1"))) (nets (wire (name "A"))))',
    '(export (components (comp (ref "R1"))) (nets junk))',
    '(export (components',
])
def test_unexpected_section_entries_and_syntax_errors_raise_loaderror(txt):
    with pytest.raises(LoadError):
        parse_netlist(txt)


# ---- Review 4 Class 2: connection and component records must never silently disappear

@pytest.mark.parametrize("txt", [
    # Reported case: quoted "node" keyword inside net
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")) ("node" (ref "U1") (pin "2")))))',
    # Unknown record type inside net
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")) (pin (ref "U1") (pin "2")))))',
    # Bare token / empty list inside net
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")) stray)))',
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")) ())))',
    # Quoted keyword or unknown record inside node
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1") ("pintype" "passive")))))',
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1") (unknown "x")))))',
    '(export (version "E") (components (comp (ref "U1") (value "IC"))) '
    '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1") (pintype (bad))))))',
    # Quoted keyword or unknown record inside comp / fields / property / libsource
    '(export (version "E") (components (comp (ref "U1") ("value" "IC"))) (nets))',
    '(export (version "E") (components (comp (ref "U1") (bogus "x"))) (nets))',
    '(export (version "E") (components (comp (ref "U1") (fields ("field" (name "Description") "Polar")))) (nets))',
    '(export (version "E") (components (comp (ref "U1") (fields (unknown "x")))) (nets))',
    '(export (version "E") (components (comp (ref "U1") (property (name "Description") (value "x") (extra "y")))) (nets))',
    '(export (version "E") (components (comp (ref "U1") (libsource (lib "Device") (part "R") (bogus "x")))) (nets))',
    # Quoted keyword or unknown record at top-level export / design
    '(export ("nets" (net (code "1") (name "A"))) (components (comp (ref "U1"))) (nets))',
    '(export (unknown_section "x") (components (comp (ref "U1"))) (nets))',
    '(export (design ("tool" "Eeschema")) (components (comp (ref "U1"))) (nets))',
])
def test_review4_quoted_or_unknown_netlist_records_rejected(txt):
    with pytest.raises(LoadError):
        parse_netlist(txt)


def test_review4_quoted_node_record_exits_2_end_to_end(tmp_path, capsys):
    """Codex review 4: appending ("node" (ref "U1") (pin "2")) inside net A must exit 2, never PASS."""
    from circuitverify.cli import main
    s = tmp_path / "s.yaml"
    s.write_text("nets:\n  A: [U1.1]\n")
    n = tmp_path / "n.net"
    n.write_text(
        '(export (version "E") (components (comp (ref "U1") (value "IC") (footprint ""))) '
        '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")) ("node" (ref "U1") (pin "2")))))'
    )
    assert main(["check", str(s), str(n)]) == 2
    assert "error:" in capsys.readouterr().err


# ---- Review 5 Defect 1: strict allow-lists on every netlist record level (design, groups, variants, libparts, libraries)

@pytest.mark.parametrize("txt", [
    '(export (version "E") (design (Tool "Eeschema")) (components (comp (ref "R1"))) (nets))',
    '(export (version "E") (design (unknown_design_rec "x")) (components (comp (ref "R1"))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (groups (Group "g")) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (variants (Variant "v")) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (libparts (Libpart (lib "Device") (part "R"))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (libraries (Library (logical "Device") (uri "x"))) (nets))',
    '(export (version "E") (Components (comp (ref "R1"))) (components (comp (ref "R1"))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (nets (net (code "1") (name "A") (Node (ref "R1") (pin "1")))))',
    '(export (version "E") (components (comp (ref "R1"))) (libparts (libpart (lib "Device") (part "R") (Unknown "x"))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (libparts (libpart (lib "Device") (part "R") (pins (Pin (num "1"))))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (libparts (libpart (lib "Device") (part "R")) (libpart (lib "Device") (part "R"))) (nets))',
    '(export (version "E") (components (comp (ref "R1"))) (libraries (library (logical "Device") (uri "a")) (library (logical "Device") (uri "b"))) (nets))',
])
def test_review5_unknown_or_case_variant_netlist_records_rejected(txt):
    with pytest.raises(LoadError):
        parse_netlist(txt)

