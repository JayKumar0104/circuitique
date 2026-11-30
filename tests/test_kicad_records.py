"""Review 6 (D1): record allow-lists derived from KiCad's writers (docs/KICAD_RECORDS.md)."""
import pathlib
import re

import pytest

from circuitverify import netlist as nl
from circuitverify import pcb
from circuitverify.model import LoadError
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb

DOC = pathlib.Path(__file__).resolve().parents[1] / "docs" / "KICAD_RECORDS.md"

LEVELS = {
    "Board root": (pcb._BOARD_CHILDREN, frozenset()),
    "Footprint": (pcb._FOOTPRINT_CHILDREN, pcb._FOOTPRINT_BARE),
    "Pad": (pcb._PAD_CHILDREN, pcb._PAD_BARE),
    "Netlist root": (nl._EXPORT_CHILDREN, frozenset()),
    "Netlist `(design": (nl._DESIGN_CHILDREN, frozenset()),
    "Netlist `(comp": (nl._COMP_CHILDREN, frozenset()),
    "Netlist `(libsource": (nl._LIBSOURCE_CHILDREN, frozenset()),
    "Netlist `(property": (nl._PROP_CHILDREN, frozenset()),
    "Netlist `(libpart": (nl._LIBPART_CHILDREN, frozenset()),
    "Netlist libpart `(pin": (nl._LIBPIN_CHILDREN, frozenset()),
    "Netlist `(library": (nl._LIBRARY_CHILDREN, frozenset()),
    "Netlist `(net ": (nl._NET_CHILDREN, frozenset()),
    "Netlist `(node": (nl._NODE_CHILDREN, frozenset()),
}


def _doc_tables():
    tables, cur = {}, None
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            cur = tables.setdefault(line[4:], ({}, {}))
        elif cur is not None and line.startswith("| `"):
            m = re.match(r"\| `([a-z_0-9]+)` \| ([0-9. -]+) \|$", line)
            assert m, line
            cur[0][m.group(1)] = m.group(2)
        elif cur is not None and line.startswith("| bare token `"):
            m = re.match(r"\| bare token `([a-z_]+)` \| ([0-9. -]+) \|$", line)
            assert m, line
            cur[1][m.group(1)] = m.group(2)
    return tables


def test_documented_tables_equal_the_code_allow_lists():
    tables = _doc_tables()
    assert len(tables) == len(LEVELS)
    for prefix, (heads, bare) in LEVELS.items():
        (title,) = [t for t in tables if t.startswith(prefix)]
        names, bares = tables[title]
        assert set(names) == set(heads), title
        assert set(bares) == set(bare), title


BOARD = ('(kicad_pcb (version 20260206) (generator "pcbnew") {root} '
         '(footprint "L:F" (layer "F.Cu") (property "Reference" "R1") {fp} '
         '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "A") {pad}) '
         '(pad "2" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "B"))))')


def _board(root="", fp="", pad=""):
    return parse_pcb(BOARD.format(root=root, fp=fp, pad=pad))


@pytest.mark.parametrize("rec", [
    '(variants (variant (name "ALT") (description "x")))',
    '(point (at 1 2) (size 1) (layer "F.Cu") (uuid "u"))',
    '(barcode "x" (at 0 0) (layer "F.SilkS") (size 1 1) (type qr))',
])
def test_kicad10_board_root_records_accepted(rec):
    b = _board(root=rec)
    assert b.pads[("R1", "1")] == ["A"]


@pytest.mark.parametrize("rec", [
    '(variant (name "ALT") (dnp yes) (field (name "Value") (value "2k")))',
    '(stackup (layer "F.Cu") (layer "B.Cu"))',
    '(jumper_pad_groups ("1" "2"))',
    '(duplicate_pad_numbers_are_jumpers no)',
    '(units (unit (name "A") (pins "1" "2")))',
    '(point (at 0 0) (layer "F.Cu"))',
    '(barcode "x" (at 0 0) (layer "F.SilkS"))',
    '(solder_paste_margin_ratio -0.1)',
    '(locked yes) (placed yes)',
    'locked placed',
])
def test_writer_footprint_records_accepted(rec):
    assert _board(fp=rec).pads[("R1", "2")] == ["B"]


@pytest.mark.parametrize("rec", [
    "(die_delay 10)", "(die_length 1)", "(backdrill (size 0.3) (layers \"In1.Cu\" \"B.Cu\"))",
    "(tertiary_drill (size 0.3))", "(front_post_machining counterbore (size 1) (depth 0.2))",
    "(back_post_machining countersink (size 1) (angle 90))", "(tenting (front yes) (back yes))",
    "(padstack (mode front_inner_back))", "(teardrops (enabled yes))", "locked",
])
def test_writer_pad_records_accepted(rec):
    assert _board(pad=rec).pads[("R1", "1")] == ["A"]


@pytest.mark.parametrize("where,rec", [
    ("root", "(Variants)"), ("root", '("variants")'), ("root", "(VARIANTS)"), ("root", "(host pcbnew 5)"),
    ("root", "(page A4)"), ("root", "(net_class Default)"), ("root", "(rule_area)"), ("root", "(gr_bbox)"),
    ("fp", "(Variant (name \"x\"))"), ("fp", "(Stackup)"), ("fp", "(Jumper_pad_groups)"), ("fp", "(teardrops)"),
    ("fp", "(allow_soldermask_bridges)"), ("fp", "(rule_area)"),
    ("pad", "(Die_delay 10)"), ("pad", '("die_delay" 10)'), ("pad", "(copper_clearance 1)"), ("pad", "(custom)"),
    ("pad", "(solder_paste_ratio 0.1)"), ("pad", "(locked yes)"), ("pad", "(die_dleay 1)"),
])
def test_unknown_case_variant_quoted_and_removed_records_exit_2(where, rec):
    with pytest.raises(LoadError):
        _board(**{where: rec})


NET = ('(export (version "E") (design (source "x.kicad_sch") (tool "Eeschema 10.0.8") {design}) (components '
       '(comp (ref "R1") (value "1k") (footprint "L:F") (libsource (lib "L") (part "P")) {comp})) '
       '(nets (net (code "1") (name "A") (node (ref "R1") (pin "1"))) (net (code "2") (name "B") (node (ref "R1") (pin "2")))))')


@pytest.mark.parametrize("design,comp", [
    ('(textvar (name "V") "1")', ""),
    ("", '(component_classes (class "X"))'),
    ("", '(duplicate_pin_numbers_are_jumpers "1")'),
    ("", '(jumper_pin_groups (group (pin "1") (pin "2")))'),
    ("", '(variants (variant (name "ALT") (property (name "dnp") (value "1"))))'),
    ("", '(units (unit (name "A") (pins (pin (num "1")))))'),
])
def test_writer_netlist_records_accepted(design, comp):
    d = parse_netlist(NET.format(design=design, comp=comp))
    assert d.pins[("R1", "1")] == "A"


@pytest.mark.parametrize("design,comp", [
    ("(comment (number 1))", ""), ("(title_block)", ""), ("(TextVar)", ""),
    ("", '(tstamp "x")'), ("", "(dnp)"), ("", "(exclude_from_bom)"), ("", "(exclude_from_board)"),
    ("", "(Component_classes)"), ("", '("variants")'),
])
def test_netlist_removed_case_variant_and_quoted_records_exit_2(design, comp):
    with pytest.raises(LoadError):
        parse_netlist(NET.format(design=design, comp=comp))


@pytest.mark.parametrize("rec", ['(docs "x")', "(aliases)"])
def test_netlist_libsource_removed_records_exit_2(rec):
    text = NET.format(design="", comp="").replace('(part "P"))', f'(part "P") {rec})')
    with pytest.raises(LoadError):
        parse_netlist(text)


def test_libpart_aliases_rejected():
    text = NET.format(design="", comp="").replace(
        "(components", '(libparts (libpart (lib "L") (part "P") (aliases (alias "Q")))) (components')
    with pytest.raises(LoadError):
        parse_netlist(text)
