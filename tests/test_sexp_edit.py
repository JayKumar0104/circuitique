"""The span-preserving editor: every untouched character survives, and its reading agrees with the structural reader."""
from pathlib import Path

import pytest

from circuitique.sexp import ParseError, parse, uq
from circuitique.verify.sexp_edit import Doc, like, number, numbers, parse_spans, prop, quote, set_at

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
FILES = ["opamp_buffer.kicad_sch", "opamp_buffer.kicad_pcb", "opamp_buffer.net"]


@pytest.mark.parametrize("name", FILES)
def test_same_reading_as_the_structural_parser(name):
    text = (EXAMPLE / name).read_text(encoding="utf-8")
    assert parse_spans(text).plain() == parse(text)


@pytest.mark.parametrize("name", FILES)
def test_no_edit_is_byte_identical(name):
    data = (EXAMPLE / name).read_bytes()
    assert Doc(data).data() == data


@pytest.mark.parametrize("name", FILES)
def test_spans_are_exact(name):
    d = Doc((EXAMPLE / name).read_bytes())
    for n in d.root.walk():
        s = d.span(n)
        assert s[0] == "(" and s[-1] == ")"
        assert parse(s) == n.plain()


def test_replace_touches_only_its_span():
    src = '(a  (b "x")\n\t(c 1 2)\r\n ;?\n)'
    d = Doc(src)
    d.set_text(d.root.child("b").atom(1), 'q"\\')
    assert d.text() == '(a  (b "q\\"\\\\")\n\t(c 1 2)\r\n ;?\n)'


def test_edit_order_does_not_matter():
    src = "(a (b 1) (c 2) (d 3))"
    want = "(a (b 9) (d 3) (e))"
    for order in (0, 1):
        d = Doc(src)
        ops = [lambda: d.replace(d.root.child("b").atom(1), "9"), lambda: d.delete(d.root.child("c")),
               lambda: d.append_child(d.root, " (e)")]
        for op in (ops if order else ops[::-1]):
            op()
        assert d.text() == want


def test_overlapping_edits_are_refused():
    d = Doc("(a (b (c 1)))")
    d.replace(d.root.child("b"), "(z)")
    for item in (d.root.child("b"), d.root.child("b").child("c")):
        with pytest.raises(ValueError, match="overlap"):
            d.replace(item, "x")
    with pytest.raises(ValueError, match="overlap"):
        d.insert_after(d.root.child("b").child("c"), "x")


def test_adjacent_edits_are_allowed():
    d = Doc("(a (b)(c))")
    d.replace(d.root.child("b"), "(x)")
    d.replace(d.root.child("c"), "(y)")
    d.insert_before(d.root.child("c"), " ")
    assert d.text() == "(a (x) (y))"


@pytest.mark.parametrize("src, pick, want", [
    ("(a b c)", 1, "(a c)"), ("(a b c)", 2, "(a b)"), ('(a "b""c")', None, None), ("(a (b) c)", 1, "(a c)"), ("(a (b)c)", 1, "(a c)"),
    ("(a x(b)c)", 2, "(a x c)"),
])
def test_delete_keeps_tokens_apart(src, pick, want):
    if pick is None:
        with pytest.raises(ParseError):
            Doc(src)
        return
    d = Doc(src)
    d.delete(d.root.items[pick])
    assert parse(d.data().decode()) == parse(want)


@pytest.mark.parametrize("s", ["", "a", 'say "hi"', "back\\slash", "two\nlines", "cr\r", "µΩ 5%", "a b", "(x)", "\\n"])
def test_quote_roundtrip(s):
    assert uq(quote(s)) == s
    assert Doc(f"(a {quote(s)})").root.value(1) == s


@pytest.mark.parametrize("raw, new, want", [("b", "c", "c"), ('"b"', "c", '"c"'), ("b", "c d", '"c d"'), ("b", "", '""')])
def test_like_keeps_the_quoting_style(raw, new, want):
    assert like(Doc(f"(a {raw})").root.atom(1), new) == want


def test_broken_result_is_refused():
    d = Doc("(a (b 1))")
    d.replace(d.root.child("b"), "(b")
    with pytest.raises(ParseError):
        d.data()


@pytest.mark.parametrize("bad", ["", "(", ")", "(a))", "x", '(a "b)', '(a "\\q")', '(a "b"c)', '(a b"c")', "(a) (b)", "(\ud800)",
                                 "(" * 300 + ")" * 300])
def test_malformed_input_is_rejected_like_the_structural_parser(bad):
    with pytest.raises(ParseError):
        parse(bad)
    with pytest.raises(ParseError):
        Doc(bad)


def test_non_utf8_is_rejected():
    with pytest.raises(UnicodeDecodeError):
        Doc(b"(a \xff)")


def test_properties_and_positions():
    d = Doc('(footprint "L:N" (at 1.5 -2) (property "Reference" "R1" (at 0 0 90)) (fp_text value "10k" (at 0 0)))')
    assert (prop(d.root, "Reference").text, prop(d.root, "Value").text, prop(d.root, "MPN")) == ("R1", "10k", None)
    assert numbers(d.root.child("at")) == [1.5, -2.0] and numbers(None) == []
    set_at(d, d.root.child("at"), x=3.25, rot=90)
    assert "(at 3.25 -2 90) (property" in d.text()


@pytest.mark.parametrize("v, s", [(0.1 + 0.2, "0.3"), (-0.0, "0"), (100.0, "100"), (1e-9, "0"), (-1.25, "-1.25"), (12.345678, "12.345678")])
def test_number(v, s):
    assert number(v) == s
