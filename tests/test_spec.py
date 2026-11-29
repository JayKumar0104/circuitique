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


def test_yaml_boolean_looking_net_name_is_rejected(tmp_path):
    from circuitverify.spec import load_spec
    p = tmp_path / "s.yaml"
    p.write_text("nets:\n  ON: [R1.1, R2.1]\n")
    with pytest.raises(SpecError, match="quotes"):
        load_spec(str(p))
    p.write_text("nets:\n  'ON': [R1.1, R2.1]\n")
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
                                 "compare_net_names: yes_please", "ignore_parts: FID*", "ignore_pins: [1]", "ignore_parts: [[a]]"])
def test_option_types_are_validated(tmp_path, opt):
    with pytest.raises(SpecError):
        _load(tmp_path, f"nets:\n  A: [R1.1]\noptions:\n  {opt}\n")


def test_valid_boolean_option_is_accepted(tmp_path):
    assert _load(tmp_path, "nets:\n  A: [R1.1]\noptions:\n  compare_net_names: true\n").compare_net_names is True


@pytest.mark.parametrize("text", [
    "nets:\n  A: [1.2]\n",                         # a YAML float, silently REF '1' pin '2'
    "nets:\n  A: [[R1.1]]\n",
    "parts:\n  R1: {value: true}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {value: [1]}\nnets:\n  A: [R1.1]\n",
    "parts:\n  R1: {footprint: 5}\nnets:\n  A: [R1.1]\n",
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
    "nets:\n  2026-01-01: [R1.1]\n",
    "nets:\n  1.5: [R1.1]\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: .inf}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: -.inf}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: .nan}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: 1.0e+9999}\n",
    f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: {'1' * 4301}}}\n",
    f"nets:\n  {'1' * 4301}: [R1.1]\n",
    f"nets:\n  A: [R1.1]\nparts:\n  R1: {{value: 0x{'f' * 4301}}}\n",
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: 1000000000000000000}\n",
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
    sp = _load(tmp_path, "nets:\n  A: [R1.1, C1.1, R2.1]\nparts:\n  R1: {value: 4.7e+3}\n  C1: {value: 1.0e-6}\n  R2: {value: 0.0}\n")
    assert sp.parts["R1"]["value"] == "4700"
    assert sp.parts["C1"]["value"] == "0.000001"
    assert sp.parts["R2"]["value"] == "0"


@pytest.mark.parametrize("raw_val", [
    "1.0e-400",
    "0.0e-400",
    "1.0e-20",
    "1.0e+20",
    "1.0e+400",
    "1:20.5",
])
def test_yaml_out_of_range_or_sexagesimal_floats_rejected(tmp_path, raw_val):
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
    "nets:\n  A: [R1.1]\nparts:\n  R1: {value: 2026-02-30}\n",
])
def test_explicit_yaml_tags_and_bad_dates_exit_2_without_traceback(tmp_path, capsys, body):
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
