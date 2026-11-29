import pytest

from circuitverify.values import parse_value, values_equal


@pytest.mark.parametrize("a,b", [
    ("10k", "10k"), ("10k", "10K"), ("4k7", "4.7k"), ("100nF", "0.1uF"), ("100nF", "100n"), ("2R2", "2.2"), ("2R2", "2.2R"),
    ("1uF", "1µF"), ("10k", " 10k "), ("10kΩ", "10k"), ("1M", "1000k"), ("MCP6001R", "MCP6001R"),
])
def test_equal(a, b):
    assert values_equal(a, b)


@pytest.mark.parametrize("a,b", [
    ("10k", "100k"), ("10k", "1k"), ("100nF", "100pF"), ("1M", "1m"), ("MCP6001R", "MCP6001"), ("10k", "10k1"), ("4k7", "4.8k"),
    ("100nF", "10nF"),
])
def test_not_equal(a, b):
    assert not values_equal(a, b)


def test_parse_value():
    assert parse_value("4k7") == pytest.approx(4700)
    assert parse_value("1uF") == pytest.approx(1e-6)
    assert parse_value("abc") is None


# ---- Review A4: explicit units must match; non-finite / absurd numbers are not numbers

@pytest.mark.parametrize("a,b", [("4.7kF", "4.7kΩ"), ("4.7kF", "4.7kohm"), ("10uF", "10uH"), ("10R", "10F"), ("1H", "1F"), ("4.7kΩ", "4.7kF")])
def test_explicit_different_units_are_not_equal(a, b):
    assert not values_equal(a, b)


@pytest.mark.parametrize("a,b", [("4.7kΩ", "4.7k"), ("10R", "10Ω"), ("10R", "10ohm"), ("100nF", "100n"), ("100nF", "0.1uF"), ("1uH", "1µH")])
def test_one_sided_or_matching_units_still_match(a, b):
    assert values_equal(a, b)


def test_huge_and_nonfinite_numbers_are_text_not_numbers():
    huge = "1" + "0" * 319
    assert parse_value(huge) is None
    assert not values_equal(huge, "1")
    assert not values_equal(huge + "k", "1")
    assert not values_equal("1" + "0" * 40, "1" + "0" * 41)     # beyond any component value: compared as text
    assert values_equal(huge, huge)                               # identical text is still equal
    assert parse_value("nan") is None and parse_value("inf") is None


# ---- Re-review A4: an R / k / K / M / G infix code implies ohms

@pytest.mark.parametrize("a,b", [("2R2", "2.2F"), ("4k7", "4.7kF"), ("4k7", "4.7kH"), ("1M5", "1.5MF"), ("2R2", "2.2H")])
def test_resistor_infix_code_does_not_equal_another_unit(a, b):
    assert not values_equal(a, b) and not values_equal(b, a)


@pytest.mark.parametrize("a,b", [("2R2", "2.2R"), ("4k7", "4.7kohm"), ("4k7", "4.7k"), ("2R2", "2.2"), ("4n7", "4.7nF"), ("1u5", "1.5uF"), ("4n7", "4.7nH")])
def test_infix_codes_still_equal_compatible_notation(a, b):
    assert values_equal(a, b) and values_equal(b, a)
