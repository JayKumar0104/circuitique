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
