import os

import pytest

from circuitverify.spec import SpecError, load_spec, parse_spec

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer", "spec.yaml")


def test_example_spec_loads():
    s = load_spec(EXAMPLE)
    assert set(s.nets) == {"SIG_IN", "GND", "+5V", "FILT", "INP", "VBIAS", "OUT"}
    assert s.parts["R1"] == {"value": "10k", "footprint": "Resistor_SMD:R_0603_1608Metric"}
    assert s.parts["J1"]["value"] is None
    assert not s.compare_net_names


def test_parts_only_in_nets_are_expected():
    s = parse_spec({"nets": {"A": ["X1.1", "X2.1"]}})
    assert set(s.parts) == {"X1", "X2"}


def test_numeric_yaml_values_become_strings():
    s = parse_spec({"parts": {"R1": {"value": 100}}, "nets": {"A": ["R1.1"]}})
    assert s.parts["R1"]["value"] == "100"


@pytest.mark.parametrize("bad", [
    None, [], {"nets": {}}, {"nets": {"A": "R1.1"}}, {"nets": {"A": ["R1"]}}, {"nets": {"A": ["R1.1"], "B": ["R1.1"]}},
    {"nets": {"A": ["R1.1", "R1.1"]}}, {"nets": {"A": ["R1.1"]}, "parts": {"R1": {"colour": "x"}}},
    {"nets": {"A": ["R1.1"]}, "extra": 1}, {"nets": {"A": ["R1.1"]}, "options": {"nope": 1}},
    {"nets": {"A": ["R1.1"]}, "options": {"ignore_parts": "H*"}}, {"nets": {"A": [".1"]}},
])
def test_malformed(bad):
    with pytest.raises(SpecError):
        parse_spec(bad)


def test_invalid_yaml_and_missing_file(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("nets: [unclosed")
    with pytest.raises(SpecError):
        load_spec(str(p))
    with pytest.raises(SpecError):
        load_spec(str(tmp_path / "missing.yaml"))


def test_yaml_boolean_net_name_is_rejected_while_on_is_text(tmp_path):
    from circuitverify.spec import load_spec
    p = tmp_path / "s.yaml"
    p.write_text("nets:\n  true: [R1.1, R2.1]\n")
    with pytest.raises(SpecError, match="quotes"):
        load_spec(str(p))
    p.write_text("nets:\n  'true': [R1.1, R2.1]\n")
    assert list(load_spec(str(p)).nets) == ["true"]
    p.write_text("nets:\n  ON: [R1.1, R2.1]\n")
    assert list(load_spec(str(p)).nets) == ["ON"]


def test_binary_file_is_an_error_not_a_traceback(tmp_path):
    from circuitverify.spec import load_spec
    p = tmp_path / "b.yaml"
    p.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(SpecError):
        load_spec(str(p))


# ---- Review A5: duplicate keys, key collisions and option types

def _load(tmp_path, text):
    from circuitverify.spec import load_spec
    p = tmp_path / "s.yaml"
    p.write_text(text)
    return load_spec(str(p))


@pytest.mark.parametrize("text", [
    "nets:\n  A: [R1.1, R2.1]\n  A: [R1.1]\n",                                     # reviewer's repro: last list silently won
    "nets:\n  A: [R1.1]\nnets:\n  B: [R1.1]\n",
    "parts:\n  R1: {value: 1k}\n  R1: {value: 2k}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {value: 1k, value: 2k}\nnets:\n  A: [R1.1]\n",
    "nets:\n  A: [R1.1]\noptions:\n  compare_net_names: true\n  compare_net_names: false\n",
])
def test_duplicate_yaml_keys_are_rejected(tmp_path, text):
    with pytest.raises(SpecError, match="duplicate"):
        _load(tmp_path, text)


def test_keys_that_collide_after_conversion_are_rejected(tmp_path):
    with pytest.raises(SpecError, match="same|collide|twice"):
        _load(tmp_path, "nets:\n  1: [R1.1]\n  '1': [R2.1]\n")
    with pytest.raises(SpecError, match="same|collide|twice"):
        _load(tmp_path, "parts:\n  1: {}\n  '1': {}\nnets:\n  A: [R1.1]\n")


@pytest.mark.parametrize("opt", ["compare_net_names: 'false'", "compare_net_names: 0", "compare_net_names: [true]",
                                 "compare_net_names: yes", "compare_net_names: yes_please", "ignore_parts: FID*",
                                 "ignore_pins: [true]", "ignore_pins: [null]", "ignore_parts: [[a]]"])
def test_option_types_are_validated(tmp_path, opt):
    with pytest.raises(SpecError):
        _load(tmp_path, f"nets:\n  A: [R1.1]\noptions:\n  {opt}\n")


def test_valid_boolean_option_is_accepted(tmp_path):
    assert _load(tmp_path, "nets:\n  A: [R1.1]\noptions:\n  compare_net_names: true\n").compare_net_names is True


@pytest.mark.parametrize("text", [
    "nets:\n  A: [true]\n",
    "nets:\n  A: [null]\n",
    "nets:\n  A: [[R1.1]]\n",
    "parts:\n  R1: {value: true}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {value: [1]}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {footprint: true}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {footprint: [a]}\nnets:\n  A: [R1.1]\n",
])
def test_non_text_entries_are_rejected(tmp_path, text):
    with pytest.raises(SpecError):
        _load(tmp_path, text)


def test_numeric_value_text_is_kept(tmp_path):
    assert _load(tmp_path, "parts:\n  R1: {value: 100}\nnets:\n  A: [R1.1]\n").parts["R1"]["value"] == "100"


# ---- Re-review A5: YAML merge keys can hide duplicate keys, so they are rejected

def test_merge_key_smuggling_a_duplicate_part_is_rejected(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("nets:\n  A: [U1.1, U1.2]\nparts:\n  <<: {U1: {value: 99k}, U1: {}}\n")
    with pytest.raises(SpecError):
        load_spec(str(p))


def test_any_merge_key_is_rejected(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("base: &b {value: 1k}\nnets:\n  A: [R1.1, R1.2]\nparts:\n  R1: {<<: *b}\n")
    with pytest.raises(SpecError, match="merge"):
        load_spec(str(p))


def test_merge_key_is_exit_2(tmp_path):
    from circuitverify.cli import main
    from helpers import make_net
    s = tmp_path / "s.yaml"
    s.write_text("nets:\n  A: [R1.1, R1.2]\nparts:\n  <<: {R1: {value: 99k}, R1: {}}\n")
    n = tmp_path / "n.net"; n.write_text(make_net({"R1": ("1k", "")}, {"A": [("R1", "1"), ("R1", "2")]}))
    assert main(["check", str(s), str(n)]) == 2


# ---- Class 2: wrong falsy types and oversized / non-finite YAML numerals

@pytest.mark.parametrize("text", [
    "nets:\n  A: [R1.1]\nparts:\n  R1: []\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: false\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: 0\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: ''\n",
    "nets:\n  A: [R1.1]\nparts: []\n",
    "nets:\n  A: [R1.1]\nparts: false\n",
    "nets:\n  A: [R1.1]\nparts: 0\n",
    "nets:\n  A: [R1.1]\noptions: false\n",
    "nets:\n  A: [R1.1]\noptions: []\n",
    "nets:\n  A: [R1.1]\noptions: 0\n",
    "nets:\n  A: [R1.1]\noptions: ''\n",
    "nets:\n  A: [R1.1]\nparts:\n  '': {}\n",
    "nets:\n  true: [R1.1]\n",
    "nets:\n  null: [R1.1]\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: .inf}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: -.inf}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: .nan}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: 1.0e+9999}\n",
    f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: {'1' * 4301}}}\n",
    f"nets:\n  {'1' * 4301}: [R1.1]\n",
    f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: 0x{'f' * 4301}}}\n",
])
def test_wrong_types_and_oversized_or_nonfinite_yaml_numerals_rejected(tmp_path, text):
    with pytest.raises(SpecError):
        _load(tmp_path, text)


def test_null_parts_or_options_still_treated_as_empty_mapping(tmp_path):
    sp = _load(tmp_path, "nets:\n  A: [R1.1]\nparts:\n  R1:\noptions:\n")
    assert sp.parts["R1"] == {"value": None, "footprint": None}
    assert sp.compare_net_names is False


def test_oversized_python_int_in_parse_spec_is_specerror():
    huge = 10**4301
    with pytest.raises(SpecError):
        parse_spec({"nets": {"A": ["R1.1"]}, "parts": {"R1": {"value": huge}}})
    with pytest.raises(SpecError):
        parse_spec({"nets": {huge: ["R1.1"]}})


def test_reported_malformed_specs_exit_2_without_traceback(tmp_path, capsys):
    from circuitverify.cli import main
    from helpers import make_net
    n = tmp_path / "n.net"; n.write_text(make_net({"R1": ("1k", "")}, {"A": [("R1", "1")]}))
    for body in (
        "nets:\n  A: [R1.1]\nparts:\n  R1: []\noptions: false\n",
        f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: {'9' * 4301}}}\n",
    ):
        s = tmp_path / "s.yaml"
        s.write_text(body)
        assert main(["check", str(s), str(n)]) == 2
        assert "error:" in capsys.readouterr().err


# ---- Class 6: optional polarized / polarised boolean field on spec parts

def test_spec_polarized_field_accepted_and_validated(tmp_path):
    sp = _load(tmp_path, "nets:\n  A: [C1.1, C2.1]\nparts:\n  C1: {value: 10uF, polarized: true}\n  C2: {polarised: false}\n")
    assert sp.polarized == {"C1": True, "C2": False}
    assert sp.parts["C1"] == {"value": "10uF", "footprint": None}
    for bad in (
        "nets:\n  A: [C1.1]\nparts:\n  C1: {polarized: 'true'}\n",
        "nets:\n  A: [C1.1]\nparts:\n  C1: {polarized: 1}\n",
        "nets:\n  A: [C1.1]\nparts:\n  C1: {polarized: true, polarised: false}\n",
    ):
        with pytest.raises(SpecError):
            _load(tmp_path, bad)


# ---- Review 3: YAML value precision and out-of-range exponents

def test_yaml_bare_floats_preserve_exact_decimal_precision(tmp_path):
    sp = _load(tmp_path, "nets:\n  A: [R1.1, R2.1]\nparts:\n  R1: {value: 1.0000000000000001}\n  R2: {value: 1.00000000000000000000000000001}\n")
    assert sp.parts["R1"]["value"] == "1.0000000000000001"
    assert sp.parts["R2"]["value"] == "1.00000000000000000000000000001"


def test_yaml_valid_engineering_floats_accepted(tmp_path):
    from circuitverify.values import values_equal
    sp = _load(tmp_path, "nets:\n  A: [R1.1, C1.1, R2.1]\nparts:\n  R1: {value: 4.7e+3}\n  C1: {value: 1.0e-6}\n  R2: {value: 0.0}\n")
    assert sp.parts["R1"]["value"] == "4.7e+3"
    assert sp.parts["C1"]["value"] == "1.0e-6"
    assert sp.parts["R2"]["value"] == "0.0"
    assert values_equal(sp.parts["R1"]["value"], "4700")
    assert values_equal(sp.parts["R1"]["value"], "4.7k")
    assert values_equal(sp.parts["C1"]["value"], "1uF")
    assert values_equal(sp.parts["R2"]["value"], "0")


@pytest.mark.parametrize("raw_val", [
    "1.0e-400",
    "0.0e-400",
    "1.0e-20",
    "1.0e+20",
    "1.0e+400",
])
def test_yaml_out_of_range_scientific_floats_rejected(tmp_path, raw_val):
    with pytest.raises(SpecError):
        _load(tmp_path, f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: {raw_val}}}\n")


def test_review3_unequal_values_fail_check_end_to_end(tmp_path):
    from circuitverify.check import check_design
    from circuitverify.cli import main
    from circuitverify.netlist import parse_netlist
    from helpers import make_net

    nl_1 = parse_netlist(make_net({"R1": ("1", "")}, {"A": [("R1", "1")]}))
    # Bare 1.0000000000000001 vs "1"
    sp1 = _load(tmp_path, "nets:\n  A: [R1.1]\nparts:\n  R1: {value: 1.0000000000000001}\n")
    assert [f.kind for f in check_design(sp1, nl_1)] == ["value_mismatch"]
    # Quoted 31-char decimal vs "1"
    sp2 = _load(tmp_path, 'nets:\n  A: [R1.1]\nparts:\n  R1: {value: "1.00000000000000000000000000001"}\n')
    assert [f.kind for f in check_design(sp2, nl_1)] == ["value_mismatch"]
    # Bare 1.0e-400 vs "0" via CLI -> exit 2
    s_path = tmp_path / "underflow.yaml"
    n_path = tmp_path / "zero.net"
    s_path.write_text("nets:\n  A: [R1.1]\nparts:\n  R1: {value: 1.0e-400}\n")
    n_path.write_text(make_net({"R1": ("0", "")}, {"A": [("R1", "1")]}))
    assert main(["check", str(s_path), str(n_path)]) == 2


# ---- Review 3: explicit YAML tags rejected cleanly (exit 2, never a traceback)

@pytest.mark.parametrize("body", [
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!bool nope}\n",
    'nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!int ""}\n',
    'nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!float ""}\n',
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!timestamp nope}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!str 10k}\n",
    'nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!null ""}\n',
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !custom 10k}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: ! 10k}\n",
    "nets: !!map\n  A: [R1.1]\n",
    "nets:\n  A: !!seq [R1.1]\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!set {a}}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!binary YWJj}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: !!python/object:os.system ls}\n",
])
def test_explicit_yaml_tags_exit_2_without_traceback(tmp_path, capsys, body):
    from circuitverify.cli import main
    from helpers import make_net
    with pytest.raises(SpecError):
        _load(tmp_path, body)
    s_path = tmp_path / "tag.yaml"
    n_path = tmp_path / "n.net"
    s_path.write_text(body)
    n_path.write_text(make_net({"R1": ("10k", "")}, {"A": [("R1", "1")]}))
    assert main(["check", str(s_path), str(n_path)]) == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err


# ---- Review 4 Class 1: YAML value semantics (keep written meaning, no YAML 1.1 mangling)

@pytest.mark.parametrize("raw,expected", [
    ("1:10", "1:10"),          # reported: transformer turns ratio must NOT become sexagesimal 70
    ("1:20.5", "1:20.5"),      # sexagesimal-looking float text
    ("010", "010"),            # leading zero must NOT become octal 8
    ("007", "007"),            # leading zeros preserved
    ("0x10", "0x10"),          # hex-looking text must NOT become 16
    ("0b10", "0b10"),          # binary-looking text must NOT become 2
    ("1_000", "1_000"),        # underscore text must NOT become 1000
    ("yes", "yes"),            # YAML 1.1 boolean-looking text kept as text
    ("no", "no"),
    ("on", "on"),
    ("off", "off"),
    ("y", "y"),
    ("n", "n"),
    ("2026-01-01", "2026-01-01"),
    ("2026-02-30", "2026-02-30"),
])
def test_review4_yaml_component_values_keep_written_meaning(tmp_path, raw, expected):
    sp = _load(tmp_path, f"nets:\n  A: [T1.1]\nparts:\n  T1: {{value: {raw}}}\n")
    assert sp.parts["T1"]["value"] == expected


def test_review4_turns_ratio_1_to_10_fails_against_70_and_passes_against_1_to_10(tmp_path):
    """Codex review 4: bare parts: {T1: {value: 1:10}} must fail against netlist '70' and pass against '1:10'."""
    from circuitverify.check import check_design
    from circuitverify.netlist import parse_netlist
    from helpers import make_net

    sp = _load(tmp_path, "nets:\n  A: [T1.1]\nparts:\n  T1: {value: 1:10}\n")
    nl_70 = parse_netlist(make_net({"T1": ("70", "")}, {"A": [("T1", "1")]}))
    nl_ratio = parse_netlist(make_net({"T1": ("1:10", "")}, {"A": [("T1", "1")]}))
    assert [f.kind for f in check_design(sp, nl_70)] == ["value_mismatch"]
    assert check_design(sp, nl_ratio) == []


def test_review4_leading_zero_and_hex_and_yes_no_on_compare_as_exact_text(tmp_path):
    from circuitverify.check import check_design
    from circuitverify.netlist import parse_netlist
    from helpers import make_net

    sp = _load(
        tmp_path,
        "nets:\n  A: [R1.1, R2.1, R3.1, R4.1]\n"
        "parts:\n  R1: {value: 010}\n  R2: {value: 0x10}\n  R3: {value: yes}\n  R4: {value: on}\n",
    )
    nl_mangled = parse_netlist(make_net(
        {"R1": ("8", ""), "R2": ("16", ""), "R3": ("True", ""), "R4": ("True", "")},
        {"A": [("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "1")]},
    ))
    assert len(check_design(sp, nl_mangled)) == 4

    nl_decimal_10 = parse_netlist(make_net(
        {"R1": ("10", ""), "R2": ("0x10", ""), "R3": ("yes", ""), "R4": ("on", "")},
        {"A": [("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "1")]},
    ))
    assert [f.kind for f in check_design(sp, nl_decimal_10)] == ["value_mismatch"]

    nl_exact = parse_netlist(make_net(
        {"R1": ("010", ""), "R2": ("0x10", ""), "R3": ("yes", ""), "R4": ("on", "")},
        {"A": [("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "1")]},
    ))
    assert check_design(sp, nl_exact) == []


# ---- Review 4 Class 3: lone surrogates and invalid escapes rejected cleanly

@pytest.mark.parametrize("body", [
    'nets: {"\\uD800": [U1.2]}\n',
    'nets: {"\\uDFFF": [U1.2]}\n',
    'nets: {"\\U0000D800": [U1.2]}\n',
    'nets: {"A": ["U1.\\uD800"]}\n',
    'nets: {"A": [U1.1]}\nparts:\n  U1: {value: "\\uD800"}\n',
    'nets: {"A": [U1.1]}\nparts:\n  U1: {footprint: "\\uD800"}\n',
    'nets: {"A": [U1.1]}\nparts:\n  "\\uD800": {}\n',
    'nets: {"A": [U1.1]}\noptions:\n  ignore_parts: ["\\uD800*"]\n',
    'nets: {"A": [U1.1]}\noptions:\n  ignore_pins: ["\\uD800.1"]\n',
    'nets: {"A": [U1.1]}\nparts:\n  U1: {value: "\\q"}\n',
    'nets: {"A": [U1.1]}\nparts:\n  U1: {value: "\\u123"}\n',
    'nets: {"A": [U1.1]}\nparts:\n  U1: {value: "\\xZZ"}\n',
])
def test_review4_yaml_surrogates_and_invalid_escapes_rejected(tmp_path, body):
    with pytest.raises(SpecError):
        _load(tmp_path, body)


def test_review4_parse_spec_rejects_python_surrogates():
    with pytest.raises(SpecError):
        parse_spec({"nets": {"\ud800": ["U1.1"]}})
    with pytest.raises(SpecError):
        parse_spec({"nets": {"A": ["U1.1"]}, "parts": {"U1": {"value": "10k\udc00"}}})


# ---- Review 4 Class 4: optional symmetric boolean on spec parts

def test_review4_spec_symmetric_field_accepted_and_validated(tmp_path):
    sp = _load(tmp_path, "nets:\n  A: [R1.1, R2.1]\nparts:\n  R1: {value: 10k, symmetric: true}\n  R2: {symmetric: false}\n")
    assert sp.symmetric == {"R1": True, "R2": False}
    assert sp.parts["R1"] == {"value": "10k", "footprint": None}
    for bad in (
        "nets:\n  A: [R1.1]\nparts:\n  R1: {symmetric: 'true'}\n",
        "nets:\n  A: [R1.1]\nparts:\n  R1: {symmetric: 1}\n",
        "nets:\n  A: [R1.1]\nparts:\n  R1: {symmetric: true, polarized: true}\n",
        "nets:\n  A: [R1.1]\nparts:\n  R1: {symmetric: true, polarised: true}\n",
    ):
        with pytest.raises(SpecError):
            _load(tmp_path, bad)


# ---- Review 5 Defect 2: bounded YAML nesting depth, alias chains, cycles, merge keys, and safe error formatting

def _alias_chain_yaml(n: int, indent: str = "    ") -> str:
    lines = [f"{indent}- &a0 []"]
    for i in range(1, n):
        lines.append(f"{indent}- &a{i} [*a{i - 1}]")
    return "\n".join(lines) + "\n"


def test_review5_alias_chain_1050_exits_2_without_recursion_error(tmp_path, capsys):
    """Codex review 5 defect 2: 1,050-deep alias chain in options.compare_net_names must exit 2 on 3.10, 3.11, 3.13."""
    from circuitverify.cli import main
    from helpers import make_net
    body = "nets:\n  A: [U1.1]\noptions:\n  compare_net_names:\n" + _alias_chain_yaml(1050)
    with pytest.raises(SpecError, match="depth"):
        _load(tmp_path, body)
    s = tmp_path / "s.yaml"; s.write_text(body)
    n = tmp_path / "n.net"; n.write_text(make_net({"U1": ("IC", "")}, {"A": [("U1", "1")]}))
    assert main(["check", str(s), str(n)]) == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err


@pytest.mark.parametrize("section_body", [
    "nets:\n  A:\n" + _alias_chain_yaml(50),
    "nets:\n  A: [U1.1]\nparts:\n  U1:\n    polarized:\n" + _alias_chain_yaml(50, "      "),
    "nets:\n  A: [U1.1]\nparts:\n  U1:\n    symmetric:\n" + _alias_chain_yaml(50, "      "),
    "nets:\n  A: [U1.1]\nparts:\n  U1:\n    value:\n" + _alias_chain_yaml(50, "      "),
    "nets:\n  A: [U1.1]\noptions:\n  compare_net_names:\n" + _alias_chain_yaml(50),
    "nets:\n  A: [U1.1]\noptions:\n  ignore_parts:\n" + _alias_chain_yaml(50),
    "nets:\n  A: [U1.1]\noptions:\n  ignore_pins:\n" + _alias_chain_yaml(50),
    "nets:\n  A: [U1.1]\nextra:\n" + _alias_chain_yaml(50, "  "),
])
def test_review5_alias_chains_rejected_in_every_spec_section(tmp_path, section_body):
    with pytest.raises(SpecError, match="depth"):
        _load(tmp_path, section_body)


@pytest.mark.parametrize("depth", [40, 1200])
def test_review5_deep_sequences_and_mappings_rejected(tmp_path, depth):
    seq = "[" * depth + "]" * depth
    mp = "{a: " * depth + "1" + "}" * depth
    for body in (
        f"nets:\n  A: {seq}\n",
        f"nets:\n  A: [U1.1]\nparts:\n  U1: {{value: {seq}}}\n",
        f"nets:\n  A: [U1.1]\noptions:\n  compare_net_names: {seq}\n",
        f"nets:\n  A: [U1.1]\nparts:\n  U1: {mp}\n",
        f"nets:\n  A: [U1.1]\noptions:\n  compare_net_names: {mp}\n",
        f"nets: {mp}\n",
    ):
        with pytest.raises(SpecError, match="depth"):
            _load(tmp_path, body)


def test_review5_cyclic_aliases_and_billion_laughs_rejected(tmp_path):
    for body in (
        "nets:\n  A: &cyc [*cyc]\n",
        "nets:\n  A: [U1.1]\noptions:\n  compare_net_names: &cyc {x: *cyc}\n",
    ):
        with pytest.raises(SpecError, match="cyclic|depth"):
            _load(tmp_path, body)
    # Exponential alias expansion ("billion laughs")
    lines = ["nets:", "  A: [U1.1]", "options:", "  compare_net_names:", "    - &b0 [x, x]"]
    for i in range(1, 22):
        lines.append(f"    - &b{i} [*b{i - 1}, *b{i - 1}]")
    with pytest.raises(SpecError, match="size|nodes|depth"):
        _load(tmp_path, "\n".join(lines) + "\n")


@pytest.mark.parametrize("body", [
    "anchor: &m {A: [U1.1]}\nnets:\n  <<: *m\n",
    "anchor: &m {U1: {value: 1k}}\nnets:\n  A: [U1.1]\nparts:\n  <<: *m\n",
    "anchor: &m {value: 1k}\nnets:\n  A: [U1.1]\nparts:\n  U1:\n    <<: *m\n",
    "anchor: &m {compare_net_names: true}\nnets:\n  A: [U1.1]\noptions:\n  <<: *m\n",
    "anchor: &m {nets: {A: [U1.1]}}\n<<: *m\n",
])
def test_review5_merge_keys_rejected_in_every_spec_section(tmp_path, body):
    with pytest.raises(SpecError, match="merge"):
        _load(tmp_path, body)


def test_review5_parse_spec_deep_and_cyclic_python_objects_and_error_formatting():
    # Build a 1,100-deep Python list without recursion
    deep = []
    cur = deep
    for _ in range(1100):
        nxt = []
        cur.append(nxt)
        cur = nxt
    for bad in (
        {"nets": {"A": ["U1.1"]}, "options": {"compare_net_names": deep}},
        {"nets": {"A": ["U1.1"]}, "parts": {"U1": {"polarized": deep}}},
        {"nets": {"A": ["U1.1"]}, "parts": {"U1": {"symmetric": deep}}},
        {"nets": {"A": [deep]}},
    ):
        with pytest.raises(SpecError, match="depth"):
            parse_spec(bad)
    cyc = []
    cyc.append(cyc)
    with pytest.raises(SpecError, match="cyclic"):
        parse_spec({"nets": {"A": ["U1.1"]}, "options": {"compare_net_names": cyc}})
    # Moderate list in invalid option triggers safe error message (never dumps unbounded repr)
    with pytest.raises(SpecError, match="options.compare_net_names"):
        parse_spec({"nets": {"A": ["U1.1"]}, "options": {"compare_net_names": [["nested"]]}})


def test_review5_cli_recursion_error_safety_net(tmp_path, monkeypatch, capsys):
    from circuitverify import cli
    from helpers import make_net
    s = tmp_path / "s.yaml"; s.write_text("nets:\n  A: [U1.1]\n")
    n = tmp_path / "n.net"; n.write_text(make_net({"U1": ("IC", "")}, {"A": [("U1", "1")]}))
    def boom(*a, **kw):
        raise RecursionError("simulated recursion")
    monkeypatch.setattr(cli, "load_spec", boom)
    assert cli.main(["check", str(s), str(n)]) == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err

