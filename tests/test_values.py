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
