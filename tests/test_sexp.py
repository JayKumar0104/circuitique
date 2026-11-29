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


# ---- Review A1: escape handling follows KiCad's quoting (richio / dsnlexer)

@pytest.mark.parametrize("raw,want", [
    (r'"a\rb"', "a\rb"), (r'"a\tb"', "a\tb"), (r'"a\\b"', "a\\b"), (r'"a\"b"', 'a"b'),
    (r'"a\x41b"', "aAb"), (r'"a\101b"', "aAb"), (r'"a\ab"', "a\x07b"),
])
def test_unquote_kicad_escapes(raw, want):
    assert sexp.uq(sexp.parse("(a " + raw + ")")[1]) == want


def test_r_escape_is_not_the_letter_r():
    assert sexp.uq(r'"A\rB"') != sexp.uq('"ArB"')


# ---- Class 2: nesting limit, adjacent quote tokens, malformed escapes

def test_excessive_nesting_raises_parseerror():
    depth = sexp.MAX_DEPTH + 10
    with pytest.raises(sexp.ParseError, match="nesting depth"):
        sexp.parse("(" * depth + "a" + ")" * depth)


@pytest.mark.parametrize("bad", [
    '(a "b"c)',
    '(a b"c")',
    r'(a "\x")',
    r'(a "\xZZ")',
    r'(a "\400")',
    r'(a "\777")',
    r'(a "\q")',
    r'(a "\uD800")',
    r'(a "\u1234")',
    r'(a "\8")',
    r'(a "\9")',
    '(a "\\\n")',
    '(a "\ud800")',
    '(a "\udfff")',
    '(a \ud800)',
])
def test_malformed_tokens_and_escapes_raise_parseerror(bad):
    with pytest.raises(sexp.ParseError):
        sexp.parse(bad)
