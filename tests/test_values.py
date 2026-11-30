import pytest

from circuitverify.values import parse_value, values_equal


@pytest.mark.parametrize("a,b", [
    ("10k", "10k"), ("10k", "10K"), ("4k7", "4.7k"), ("100nF", "0.1uF"), ("100nF", "100n"), ("2R2", "2.2"), ("2R2", "2.2R"),
    ("1uF", "1µF"), ("10k", "10 k"), ("10kΩ", "10k"), ("1M", "1000k"), ("MCP6001R", "MCP6001R"),
])
def test_equal(a, b):
    assert values_equal(a, b)


@pytest.mark.parametrize("a,b", [
    ("10k", "100k"), ("10k", "1k"), ("100nF", "100pF"), ("1M", "1m"), ("MCP6001R", "MCP6001"), ("10k", "10k1"), ("4k7", "4.8k"),
    ("100nF", "10nF"), ("10k", " 10k "),   # Review 7: surrounding whitespace is not stripped (exact-text rule)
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


@pytest.mark.parametrize("a,b", [("2R2", "2.2R"), ("4k7", "4.7kohm"), ("4k7", "4.7k"), ("2R2", "2.2"), ("4n7", "4.7nF"), ("1u5", "1.5uF"), ("4n7", "4.7n")])
def test_infix_codes_still_equal_compatible_notation(a, b):
    assert values_equal(a, b) and values_equal(b, a)


# ---- Class 3: unified normaliser, capacitor infix (n/u/p), exact Decimal, absurd/underflow rejection

from circuitverify.values import normalise_quantity, parse_quantity  # noqa: E402


@pytest.mark.parametrize("text,want_unit", [
    ("2R2", "ohm"), ("4k7", "ohm"), ("4K7", "ohm"), ("1M5", "ohm"), ("2G2", "ohm"),
    ("0R", "ohm"), ("10R", "ohm"), ("100mR", "ohm"), ("10kΩ", "ohm"), ("10k\u2126", "ohm"), ("10kohm", "ohm"),
    ("2p2", "F"), ("4n7", "F"), ("1u5", "F"), ("1µ5", "F"), ("1μ5", "F"), ("100nF", "F"), ("10pf", "F"),
    ("10uH", "H"), ("4n7H", "H"), ("1u5H", "H"),
    ("10", None), ("10k", None), ("100n", None), ("4m7", None),
])
def test_explicit_and_implied_units(text, want_unit):
    q = normalise_quantity(text)
    assert q is not None and q.unit == want_unit


@pytest.mark.parametrize("a,b", [
    ("4n7", "4.7nH"), ("1u5", "1.5uH"), ("2p2", "2.2pH"),
    ("4n7", "4.7nΩ"), ("1u5", "1.5uohm"), ("2p2", "2.2pR"),
    ("0R", "0F"), ("0R", "0H"), ("0F", "0H"),
    ("2G2", "2.2GF"), ("2G2", "2.2GH"),
])
def test_different_explicit_or_implied_units_never_equal(a, b):
    assert not values_equal(a, b) and not values_equal(b, a)


@pytest.mark.parametrize("bad", [
    "2R2F", "2R2H", "4k7F", "4k7H", "1M5F", "4n7Ω",
    "0." + "0" * 500 + "1",          # underflows float to 0.0; must NOT equal "0"
    "0.00000000000000000001",        # 1e-20 < 1e-15 limit
    "1" + "0" * 16,                  # 1e16 > 1e15 limit
    "1" + "0" * 4301,                # oversized numeral
    "nan", "inf", "-inf", "-10k",
])
def test_contradictory_underflow_and_absurd_values_rejected_as_quantities(bad):
    assert normalise_quantity(bad) is None
    assert parse_quantity(bad) is None
    assert not values_equal(bad, "0")
    assert not values_equal(bad, "1")


def test_exact_decimal_distinguishes_close_large_integers():
    assert not values_equal("10000000000", "10000000001")
    assert values_equal("100nF", "0.1uF")
    assert values_equal("0R", "0Ω") and values_equal("0R", "0")


# ---- Review 3: explicit high-precision Decimal context

def test_high_precision_decimal_beyond_default_28_digits():
    from decimal import Decimal, localcontext
    from circuitverify.values import format_decimal
    s30 = "1.00000000000000000000000000001"
    s62 = "1." + "0" * 60 + "1"
    assert not values_equal(s30, "1")
    assert not values_equal(s30 + "k", "1k")
    assert not values_equal(s62, "1")
    assert values_equal(s30 + "k", "1000.00000000000000000000000001")
    assert format_decimal(Decimal(s30)) == s30
    assert not values_equal("1.0e-400", "0")
    # Must not depend on caller's ambient Decimal context precision
    with localcontext() as ctx:
        ctx.prec = 3
        assert not values_equal("1.0001", "1")
        assert values_equal("100nF", "0.1uF")


# ---- Review 4 Class 1: leading zeros, ratios, hex/binary text and scientific notation

@pytest.mark.parametrize("text_val,other", [
    ("010", "10"),
    ("010", "8"),
    ("007", "7"),
    ("00", "0"),
    ("04k7", "4.7k"),
    ("1:10", "70"),
    ("1:20.5", "80.5"),
    ("0x10", "16"),
    ("0b10", "2"),
    ("1_000", "1000"),
    ("0.0e-400", "0"),
    ("1.0e-400", "0"),
    ("1e3k", "1000000"),
])
def test_review4_non_quantity_forms_compare_as_exact_text(text_val, other):
    assert normalise_quantity(text_val) is None
    assert values_equal(text_val, text_val)
    assert not values_equal(text_val, other)


def test_review4_scientific_notation_and_single_zero_quantities():
    assert values_equal("4.7e+3", "4.7k")
    assert values_equal("1.0e-6", "1uF")
    assert values_equal("1.0e-6F", "1uF")
    assert not values_equal("1.0e-6F", "1uH")
    assert values_equal("0", "0.0")
    assert values_equal("0R5", "0.5Ω")
