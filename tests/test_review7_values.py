"""Review 7: exact-text values, fail-safe polarity classification, out-of-scope mutants, added-part references."""
import json

import pytest

from circuitverify.check import check_design
from circuitverify.cli import main
from circuitverify.mutate import change_value, generate, netlist_mutants, run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import MUTATION_SCOPE, mutate_report, mutate_text
from circuitverify.spec import parse_spec
from circuitverify.values import normalise_quantity, values_equal

LIB_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"


#---------------------------------------------------------------- A: exact-text values

@pytest.mark.parametrize("spec_val,net_val", [
    ("ACME-01 ", "ACME-01"),          # trailing space (the reported case)
    (" ACME-01", "ACME-01"),          # leading space
    ("ACME-01", "ACME-01 "),          # trailing space on the netlist side
    ("ACME 01", "ACME  01"),          # internal whitespace run
    ("ACME\t01", "ACME 01"),          # tab vs space
    ("ACME 01", "ACME 01"),      # non-breaking space vs space
    ("ACME-01\t", "ACME-01"),         # trailing tab
    ("acme-01", "ACME-01"),           # case
    ("\u2126", "\u03a9"),                       # U+2126 OHM SIGN vs U+03A9: no Unicode normalisation of text
])
def test_text_values_are_compared_exactly(spec_val, net_val):
    assert not values_equal(spec_val, net_val)
    assert not values_equal(net_val, spec_val)


@pytest.mark.parametrize("a,b", [
    ("ACME-01", "ACME-01"), ("MCP6001R", "MCP6001R"), ("", ""), (" ", " "), ("a\tb", "a\tb"),
])
def test_identical_text_is_equal(a, b):
    assert values_equal(a, b)


@pytest.mark.parametrize("a,b,eq", [
    ("10k", "10000", True),
    ("10 k", "10k", True),           # one ASCII space between number and prefix is allowed
    ("100 nF", "100nF", True),       # ... and between number and unit / prefix and unit
    ("100n F", "100nF", True),
    ("10 k Ω", "10kΩ", True),
    (" 10k", "10k", False),          # surrounding whitespace makes it text, compared exactly
    ("10k ", "10k", False),
    ("10k\t", "10k", False),
    ("10  k", "10k", False),         # more than one space is text
    ("10\tk", "10k", False),         # tab is not a separator
    ("10 k", "10k", False),     # non-breaking space is not a separator
    ("10\nk", "10k", False),
])
def test_quantity_whitespace_rule(a, b, eq):
    assert values_equal(a, b) is eq
    assert values_equal(b, a) is eq


@pytest.mark.parametrize("s", [" 10k", "10k ", "10\tk", "10 k", "10  k", " 10k"])
def test_whitespace_variants_are_not_quantities(s):
    assert normalise_quantity(s) is None


def test_change_value_does_not_strip_text():
    assert change_value("ACME ") == "ACME"
    assert change_value(" ") == " X"
    assert not values_equal(change_value("A\t"), "A\t")


def _one_part_net(value):
    return parse_netlist(
        '(export (version "E") (components '
        f'(comp (ref "U1") (value "{value}") (footprint "P:Q") (libsource (lib "L") (part "P")))) '
        '(nets (net (code "1") (name "A") (node (ref "U1") (pin "1")))))'
    )


def test_review7_a_reported_case_fails(tmp_path):
    d = _one_part_net("ACME-01")
    sp = parse_spec({"parts": {"U1": {"value": "ACME-01 "}}, "nets": {"A": ["U1.1"]}})
    fs = check_design(sp, d)
    assert [f.kind for f in fs] == ["value_mismatch"]
    spec = tmp_path / "s.yaml"
    spec.write_text('parts: {U1: {value: "ACME-01 "}}\nnets: {A: [U1.1]}\n', encoding="utf-8")
    net = tmp_path / "n.net"
    net.write_text('(export (version "E") (components (comp (ref "U1") (value "ACME-01") (footprint "P:Q") '
                   '(libsource (lib "L") (part "P")))) (nets (net (code "1") (name "A") (node (ref "U1") (pin "1")))))',
                   encoding="utf-8")
    assert main(["check", str(spec), str(net)]) == 1
    spec.write_text('parts: {U1: {value: "ACME-01"}}\nnets: {A: [U1.1]}\n', encoding="utf-8")
    assert main(["check", str(spec), str(net)]) == 0
    # A plain YAML scalar is stripped by YAML itself (YAML decoding, before CircuitVerify sees it).
    spec.write_text("parts: {U1: {value: ACME-01   }}\nnets: {A: [U1.1]}\n", encoding="utf-8")
    assert main(["check", str(spec), str(net)]) == 0


