import os

import pytest

from circuitverify.model import LoadError
from circuitverify.pcb import load_pcb, parse_pcb
from helpers import make_pcb

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer", "opamp_buffer.kicad_pcb")
FP = {"R1": ("Resistor_SMD:R_0603_1608Metric", {"1": "/A", "2": "GND"}),
      "H1": ("MountingHole:MountingHole_3.2mm", {"": None})}


def test_new_style_net():
    b = parse_pcb(make_pcb(FP))
    assert b.pads[("R1", "1")] == ["/A"]
    assert b.footprints["R1"] == "Resistor_SMD:R_0603_1608Metric"
    assert ("H1", "") not in b.pads


def test_legacy_style_net_with_number_and_name():
    b = parse_pcb(make_pcb(FP, legacy=True))
    assert b.pads[("R1", "2")] == ["GND"]


def test_legacy_number_only_resolves_through_net_table():
    txt = '(kicad_pcb (net 0 "") (net 1 "VCC") (footprint "L:F" (fp_text reference "U1" (at 0 0)) (pad "1" smd rect (net 1))))'
    assert parse_pcb(txt).pads[("U1", "1")] == ["VCC"]


def test_pad_without_net_and_repeated_pad_numbers():
    txt = ('(kicad_pcb (footprint "L:F" (property "Reference" "U1" (at 0 0)) (pad "1" smd rect) '
           '(pad "2" smd rect (net "A")) (pad "2" smd rect (net "A"))))')
    b = parse_pcb(txt)
    assert b.pads[("U1", "1")] == [None]
    assert b.pads[("U1", "2")] == ["A", "A"]


def test_example_board_loads():
    b = load_pcb(EXAMPLE)
    assert len(b.footprints) == 11
    assert b.pads[("U1", "1")] == ["/OUT"]
    assert b.version


def test_errors(tmp_path):
    with pytest.raises(LoadError):
        parse_pcb("(export)")
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (footprint "L:F" (pad "1" smd rect)))')
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1")) (footprint "L:F" (property "Reference" "U1")))')
    with pytest.raises(LoadError):
        load_pcb(str(tmp_path / "missing.kicad_pcb"))


# ---- Review A1: malformed records are LoadErrors, not AttributeError

@pytest.mark.parametrize("txt", [
    '(kicad_pcb (footprint "L:F" (property "Reference" (oops more)) (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property (x) "U1") (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net (oops more)))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad (x y) smd rect)))',
    '(kicad_pcb (footprint (x) (property "Reference" "U1") (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "A") (net "B"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 1 "A" "extra"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (property "Reference" "U2") (pad "1" smd rect)))',
    '(kicad_pcb (net 0) (footprint "L:F" (property "Reference" "U1")))',
])
def test_malformed_board_records_raise_loaderror(txt):
    with pytest.raises(LoadError):
        parse_pcb(txt)


# ---- Review A2: legacy board net numbers and names must agree; token types are respected

LEG = '(kicad_pcb (net 0 "") (net 1 "B") (net 2 "A") (footprint "L:F" (property "Reference" "U1") {pad}))'


def test_legacy_pad_name_must_match_the_net_table():
    with pytest.raises(LoadError, match="net table"):
        parse_pcb(LEG.format(pad='(pad "1" smd rect (net 1 "A"))'))


def test_legacy_pad_number_missing_from_table():
    with pytest.raises(LoadError, match="not in the board's net table"):
        parse_pcb(LEG.format(pad='(pad "1" smd rect (net 7 "Z"))'))


def test_legacy_consistent_forms_agree():
    b = parse_pcb(LEG.format(pad='(pad "1" smd rect (net 2 "A")) (pad "2" smd rect (net 2)) (pad "3" smd rect (net 0 ""))'))
    assert b.pads == {("U1", "1"): ["A"], ("U1", "2"): ["A"], ("U1", "3"): [None]}


def test_number_only_net_not_in_table_is_an_error_not_a_name():
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 5))))')


def test_unresolved_net_zero_means_no_net_not_the_name_zero():
    b = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 0))))')
    assert b.pads[("U1", "1")] == [None]


def test_quoted_single_token_is_a_name_even_if_numeric():
    txt = '(kicad_pcb (net 0 "") (net 1 "VCC") (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "1"))))'
    assert parse_pcb(txt).pads[("U1", "1")] == ["1"]          # the net NAMED "1", not net number 1 (VCC)


def test_unquoted_non_numeric_single_token_is_rejected():
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net GND))))')


def test_quoted_net_number_in_two_argument_form_is_rejected():
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (net 1 "A") (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "1" "A"))))')


def test_duplicate_net_table_entries_are_rejected():
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (net 1 "A") (net 1 "B"))')
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (net 1 "A") (net 2 "A"))')


def test_end_to_end_disagreeing_legacy_board_is_exit_2(tmp_path, capsys):
    """The reviewer's reproduction: table (net 1 "B"), pad (net 1 "A"), schematic net A used to PASS."""
    from circuitverify.cli import main
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1, R2.1]\n")
    from helpers import make_net
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (net 0 "") (net 1 "B") (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net 1 "A"))) '
                   '(footprint "L:F" (property "Reference" "R2") (pad "1" smd rect (net 1 "A"))))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


# ---- Re-review A1: a malformed property record may not hide beside a valid reference

@pytest.mark.parametrize("txt", [
    '(kicad_pcb (footprint "L:F" (property (Reference) "bad") (fp_text reference "U1" (at 0 0)) (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property (x) "bad") (property "Reference" "U1") (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (fp_text reference "U2" (at 0 0)) (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (fp_text reference (x) (at 0 0)) (pad "1" smd rect)))',
])
def test_malformed_or_disagreeing_reference_sources_raise_loaderror(txt):
    with pytest.raises(LoadError):
        parse_pcb(txt)


# ---- Re-review A2: (net N "NAME") needs a board net table to be checked against

def test_legacy_pad_without_a_net_table_is_rejected():
    with pytest.raises(LoadError, match="net table"):
        parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 1 "A"))))')


def test_legacy_pad_net_zero_empty_name_without_a_table_means_no_net():
    b = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 0 ""))))')
    assert b.pads[("U1", "1")] == [None]


def test_end_to_end_legacy_pad_without_table_is_exit_2(tmp_path):
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1, R2.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net 1 "A"))) '
                   '(footprint "L:F" (property "Reference" "R2") (pad "1" smd rect (net 1 "A"))))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


# ---- Re-review: oversize integer net numbers are LoadErrors, not Python's int-string limit

@pytest.mark.parametrize("pad", ['(net %s)', '(net %s "A")'])
def test_oversize_pad_net_number_is_a_loaderror(pad):
    big = "1" * 4301
    txt = '(kicad_pcb (net 1 "A") (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect %s)))' % (pad % big)
    with pytest.raises(LoadError):
        parse_pcb(txt)


def test_oversize_net_table_number_is_a_loaderror():
    with pytest.raises(LoadError):
        parse_pcb('(kicad_pcb (net %s "A"))' % ("1" * 4301))


def test_oversize_net_number_is_exit_2(tmp_path):
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1, R2.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net %s))))' % ("1" * 4301))
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


# ---- Re-review A3: board net names that normalise to one name are ambiguous, as in the netlist

def test_board_net_names_a_and_slash_a_are_rejected_in_the_table():
    txt = ('(kicad_pcb (net 0 "") (net 1 "A") (net 2 "/A") (footprint "L:F" (property "Reference" "U1") '
           '(pad "1" smd rect (net 1 "A")) (pad "2" smd rect (net 2 "/A"))))')
    with pytest.raises(LoadError, match="ambiguous board net names"):
        parse_pcb(txt)


def test_board_net_names_a_and_slash_a_are_rejected_on_pads_without_a_table():
    txt = ('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "A")) (pad "2" smd rect (net "/A"))))')
    with pytest.raises(LoadError, match="ambiguous board net names"):
        parse_pcb(txt)


def test_end_to_end_board_with_a_and_slash_a_is_exit_2(tmp_path):
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1, R2.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (net 0 "") (net 1 "A") (net 2 "/A") (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net 1 "A"))) '
                   '(footprint "L:F" (property "Reference" "R2") (pad "1" smd rect (net 2 "/A"))))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


def test_same_board_net_used_twice_is_fine():
    b = parse_pcb('(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "/A")) (pad "2" smd rect (net "/A"))))')
    assert b.pads[("U1", "2")] == ["/A"]


# ---- Class 1: ambiguous and conflicting board net identities

def test_legacy_net_table_declaring_a_and_slash_a_rejected_even_if_unused():
    """Reported case: legacy table has A and /A, but every numbered pad uses only A."""
    txt = ('(kicad_pcb (net 0 "") (net 1 "A") (net 2 "/A") '
           '(footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net 1 "A"))) '
           '(footprint "L:F" (property "Reference" "R2") (pad "1" smd rect (net 1 "A"))))')
    with pytest.raises(LoadError, match="ambiguous board net names"):
        parse_pcb(txt)


def test_legacy_net_table_declaring_a_and_slash_a_exits_2_end_to_end(tmp_path):
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1, R2.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", ""), "R2": ("1k", "")}, {"A": [("R1", "1"), ("R2", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (net 0 "") (net 1 "A") (net 2 "/A") '
                   '(footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net 1 "A"))) '
                   '(footprint "L:F" (property "Reference" "R2") (pad "1" smd rect (net 1 "A"))))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


@pytest.mark.parametrize("txt", [
    '(kicad_pcb (net 0 "") (net 1 "sheet/A") (net 2 "/sheet/A"))',
    '(kicad_pcb (net 0 "") (net 1 "/A") (net 2 "//A"))',
    '(kicad_pcb (net 0 "") (net 1 "A") (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "/A"))))',
    '(kicad_pcb (net 0 "") (net 1 "A") (footprint "L:F" (property "Reference" "U1") (pad "" smd rect (net "/A"))))',
    '(kicad_pcb (net 0 "VCC"))',
    '(kicad_pcb (net 1 ""))',
    '(kicad_pcb (net 1 "/"))',
    '(kicad_pcb (net -1 "A"))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net -1))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net "/"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 0 "VCC"))))',
    '(kicad_pcb (net 1 "A") (footprint "L:F" (property "Reference" "U1") (pad "1" smd rect (net 0))))',
])
def test_conflicting_and_ambiguous_board_net_identities_rejected(txt):
    with pytest.raises(LoadError):
        parse_pcb(txt)


def test_pad_reference_by_number_and_name_consistent_with_table():
    txt = ('(kicad_pcb (net 0 "") (net 1 "VCC") (net 2 "1") '
           '(footprint "L:F" (property "Reference" "U1") '
           '(pad "1" smd rect (net 1)) (pad "2" smd rect (net "VCC")) '
           '(pad "3" smd rect (net "1")) (pad "4" smd rect (net 2 "1"))))')
    b = parse_pcb(txt)
    assert b.pads == {("U1", "1"): ["VCC"], ("U1", "2"): ["VCC"], ("U1", "3"): ["1"], ("U1", "4"): ["1"]}


# ---- Class 2: quoted fp_text reference, conflicting/malformed property & fp_text records

@pytest.mark.parametrize("txt", [
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (fp_text "reference" "BAD" (at 0 0)) (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (fp_text "Reference" "BAD" (at 0 0)) (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (property "reference" "BAD") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (fp_text "reference" "R1" (at 0 0)) (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (property "Value" (nested)) (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (fp_text "user" (nested)) (pad "1" smd rect)))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (property "OnlyName") (pad "1" smd rect)))',
    '(kicad_pcb (footprint',
])
def test_quoted_and_malformed_fp_text_or_property_records_rejected(txt):
    with pytest.raises(LoadError):
        parse_pcb(txt)


def test_quoted_fp_text_reference_conflict_exits_2_end_to_end(tmp_path):
    """Reported case: matching board with extra (fp_text "reference" "BAD") beside valid Reference."""
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", "L:F")}, {"A": [("R1", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (fp_text "reference" "BAD" (at 0 0)) (pad "1" smd rect (net "A"))))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2


# ---- Review 3: incomplete and malformed pad records

@pytest.mark.parametrize("pad_expr", [
    '(pad)',
    '(pad "2")',
    '(pad "2" smd)',
    '(pad "2" (net "A"))',
    '(pad "2" smd (net "A"))',
    '(pad "2" "smd" rect)',
    '(pad "2" smd "rect")',
    '(pad "2" bogus rect)',
    '(pad "2" smd bogus)',
    '(pad "2" smd rect (net))',
    '(pad "2" smd rect net "A")',
    '(pad "2" smd rect ())',
    '(pad "2" smd rect ("net" "A"))',
])
def test_incomplete_or_malformed_pad_records_rejected(pad_expr):
    txt = f'(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A")) {pad_expr}))'
    with pytest.raises(LoadError):
        parse_pcb(txt)


def test_incomplete_pad_exits_2_end_to_end(tmp_path, capsys):
    """Codex review 3: adding (pad "2") with pin 2 unspecified must exit 2, never PASS."""
    from circuitverify.cli import main
    from helpers import make_net
    spec = tmp_path / "s.yaml"; spec.write_text("nets:\n  A: [R1.1]\n")
    net = tmp_path / "n.net"; net.write_text(make_net({"R1": ("1k", "L:F")}, {"A": [("R1", "1")]}))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A")) (pad "2")))')
    assert main(["check", str(spec), str(net), "--pcb", str(pcb)]) == 2
    assert "error:" in capsys.readouterr().err


def test_valid_pad_types_shapes_and_legacy_locked_accepted():
    txt = (
        '(kicad_pcb (footprint "L:F" (property "Reference" "U1") '
        '(pad "1" thru_hole circle locked (at 0 0) (net "A")) '
        '(pad "2" smd roundrect (at 1 0) (net "B")) '
        '(pad "" np_thru_hole oval (at 2 0))))'
    )
    b = parse_pcb(txt)
    assert b.pads == {("U1", "1"): ["A"], ("U1", "2"): ["B"]}


def test_footprint_descr_and_tags_parsed_and_validated():
    txt = (
        '(kicad_pcb (footprint "Capacitor_THT:C_Radial" '
        '(descr "Polarized electrolytic capacitor") '
        '(tags "CP electrolytic radial") '
        '(property "Reference" "C1") '
        '(pad "1" thru_hole circle (net "A"))))'
    )
    b = parse_pcb(txt)
    assert b.descr["C1"] == "Polarized electrolytic capacitor"
    assert b.tags["C1"] == "CP electrolytic radial"
    for bad in (
        '(kicad_pcb (footprint "L:F" (descr (nested)) (property "Reference" "C1")))',
        '(kicad_pcb (footprint "L:F" (tags (nested)) (property "Reference" "C1")))',
        '(kicad_pcb (footprint "L:F" (descr "a") (descr "b") (property "Reference" "C1")))',
    ):
        with pytest.raises(LoadError):
            parse_pcb(bad)


# ---- Review 4 Class 2: quoted keywords, unknown records, and legacy modules must never silently disappear

@pytest.mark.parametrize("txt", [
    # Quoted keywords at top level
    '(kicad_pcb ("footprint" "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb ("net" 1 "A") (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb stray_token (footprint "L:F" (property "Reference" "R1")))',
    '(kicad_pcb () (footprint "L:F" (property "Reference" "R1")))',
    # Legacy KiCad 5 (module ...) must not silently disappear
    '(kicad_pcb (module "L:F" (fp_text reference "R1") (pad "1" smd rect (net "A"))))',
    # Quoted keywords or unknown records inside footprint
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A")) ("pad" "2" smd rect (net "B"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") ("property" "Description" "Polarized") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") ("fp_text" reference "R2") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") ("descr" "Polarized") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") ("tags" "CP") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (unknown_fp_rec "x") (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") stray_fp_token (pad "1" smd rect (net "A"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") () (pad "1" smd rect (net "A"))))',
    # Unknown sub-record inside pad
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A") (bogus_pad_rec "x"))))',
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net_typo "A"))))',
    # Unnumbered pad carrying a net must not silently disappear
    '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "" smd rect (net "A"))))',
])
def test_review4_quoted_or_unknown_board_records_rejected(txt):
    with pytest.raises(LoadError):
        parse_pcb(txt)


def test_review4_quoted_pad_in_board_exits_2_end_to_end(tmp_path, capsys):
    from circuitverify.cli import main
    from helpers import make_net
    s = tmp_path / "s.yaml"; s.write_text("nets:\n  A: [R1.1]\n")
    n = tmp_path / "n.net"; n.write_text(make_net({"R1": ("1k", "L:F")}, {"A": [("R1", "1")]}))
    b = tmp_path / "b.kicad_pcb"
    b.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A")) ("pad" "2" smd rect (net "B"))))')
    assert main(["check", str(s), str(n), "--pcb", str(b)]) == 2
    assert "error:" in capsys.readouterr().err


# ---- Review 5 Defect 1: board root allow-list (exact, case-sensitive)

@pytest.mark.parametrize("bad_rec,expected_name", [
    ('(Footprint "L:F" (property "Reference" "R999") (pad "1" smd rect (net "GND")))', "Footprint"),
    ('(FOOTPRINT "L:F" (property "Reference" "R999") (pad "1" smd rect (net "GND")))', "FOOTPRINT"),
    ('(Net 1 "A")', "Net"),
    ('(NET 1 "A")', "NET"),
    ('(Version 20260206)', "Version"),
    ('(unknown_board_record "x")', "unknown_board_record"),
    ('(fp "L:F")', "fp"),
])
def test_review5_unknown_or_case_variant_board_root_records_rejected(bad_rec, expected_name):
    txt = f'(kicad_pcb (version 20260206) (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A"))) {bad_rec})'
    with pytest.raises(LoadError, match=expected_name):
        parse_pcb(txt)


def test_review5_capitalized_footprint_in_bundled_board_exits_2(tmp_path, capsys):
    """Codex review 5 defect 1: appending (Footprint ...) inside the bundled board root must exit 2, never PASS."""
    from circuitverify.cli import main
    ex_dir = os.path.dirname(EXAMPLE)
    spec = os.path.join(ex_dir, "spec.yaml")
    net = os.path.join(ex_dir, "opamp_buffer.net")
    raw_pcb = open(EXAMPLE, encoding="utf-8").read()
    idx = raw_pcb.rindex(")")
    bad_pcb = tmp_path / "bad.kicad_pcb"
    bad_pcb.write_text(
        raw_pcb[:idx] + '\n\t(Footprint "L:F" (property "Reference" "R999") (pad "1" smd rect (net "GND")))\n)\n',
        encoding="utf-8",
    )
    assert main(["check", spec, net, "--pcb", str(bad_pcb)]) == 2
    err = capsys.readouterr().err
    assert "Footprint" in err


def test_review5_case_variants_inside_footprint_and_pad_rejected():
    for txt in (
        '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (Pad "1" smd rect (net "A"))))',
        '(kicad_pcb (footprint "L:F" (Property "Reference" "R1") (pad "1" smd rect (net "A"))))',
        '(kicad_pcb (footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (Net "A"))))',
    ):
        with pytest.raises(LoadError):
            parse_pcb(txt)


def test_review5_legitimate_kicad_root_metadata_records_accepted():
    txt = (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0") '
        '(general (thickness 1.6)) (paper "A4") (title_block (title "T")) '
        '(layers (0 "F.Cu" signal)) (setup (pad_to_mask_clearance 0)) '
        '(property "Sheet" "1") (embedded_fonts no) (embedded_files) '
        '(gr_line (start 0 0) (end 10 0)) (gr_text "hi") (gr_rect) (gr_circle) (gr_arc) (gr_poly) (gr_curve) '
        '(segment (start 0 0) (end 1 1)) (arc) (via) (zone) (group) (dimension) (target) (image) (table) (generated) '
        '(footprint "L:F" (property "Reference" "R1") (pad "1" smd rect (net "A"))))'
    )
    b = parse_pcb(txt)
    assert b.pads == {("R1", "1"): ["A"]}

