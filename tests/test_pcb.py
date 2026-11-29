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
