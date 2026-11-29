import pytest
from circuitverify import sexp


def test_simple_nesting():
    t = sexp.parse('(export (version "E") (nets (net (code "1") (name "GND"))))')
    assert t[0] == "export"
    assert sexp.find1(t, "version") == ["version", '"E"']
    net = sexp.find1(sexp.find1(t, "nets"), "net")
    assert sexp.uq(sexp.find1(net, "name")[1]) == "GND"


def test_quoted_atom_with_spaces_and_parens():
    t = sexp.parse('(a "b (c) d" e)')
    assert t == ["a", '"b (c) d"', "e"]
    assert sexp.uq(t[1]) == "b (c) d"


def test_escaped_quote_and_backslash():
    t = sexp.parse(r'(a "x\"y\\z")')
    assert sexp.uq(t[1]) == 'x"y\\z'


def test_unbalanced_open_raises_parseerror():
    with pytest.raises(sexp.ParseError):
        sexp.parse("(a (b c)")


def test_extra_close_raises_parseerror():
    with pytest.raises(sexp.ParseError):
        sexp.parse("(a b))")


def test_unterminated_string_raises_parseerror():
    with pytest.raises(sexp.ParseError):
        sexp.parse('(a "b)')


def test_empty_input_raises_parseerror():
    with pytest.raises(sexp.ParseError):
        sexp.parse("   \n")


def test_trailing_garbage_raises_parseerror():
    with pytest.raises(sexp.ParseError):
        sexp.parse("(a b) (c d)")


def test_unquote_newline_escape():
    t = sexp.parse(r'(a "x\ny")')
    assert sexp.uq(t[1]) == "x\ny"
