"""Review 7: exact-text values, fail-safe polarity classification, out-of-scope mutants, added-part references."""
import json

import pytest

from circuitverify.check import check_design
from circuitverify.cli import main
from circuitverify.mutate import change_value, generate, netlist_mutants, run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import MUTATION_SCOPE, mutate_report, mutate_text
from circuitverify.spec import parse_spec
from circuitverify.values import normalise_quantity, values_equal

LIB_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"


#---------------------------------------------------------------- B: polarity, positive evidence

def _net(ref="C1", part="C", fp="Capacitor_SMD:C_0603_1608Metric", value="100nF", lp_desc="Unpolarized capacitor",
         comp_extra="", pin_name="~"):
    return parse_netlist(
        '(export (version "E") (components '
        f'(comp (ref "{ref}") (value "{value}") (footprint "{fp}") (libsource (lib "Device") (part "{part}")){comp_extra}) '
        '(comp (ref "J1") (value "Conn") (footprint "Connector_PinHeader:PinHeader_1x02") '
        '(libsource (lib "Connector_Generic") (part "Conn_01x02")))) '
        f'(libparts (libpart (lib "Device") (part "{part}") (description "{lp_desc}") '
        f'(pins (pin (num "1") (name "{pin_name}") (type "passive")) (pin (num "2") (name "{pin_name}") (type "passive"))))) '
        f'(libraries (library (logical "Device") (uri "{LIB_URI}"))) (nets '
        f'(net (code "1") (name "A") (node (ref "{ref}") (pin "1") (pintype "passive")) (node (ref "J1") (pin "1"))) '
        f'(net (code "2") (name "B") (node (ref "{ref}") (pin "2") (pintype "passive")) (node (ref "J1") (pin "2")))))'
    )


def _board(fp_extra="", ref="C1", fp="Capacitor_SMD:C_0603_1608Metric"):
    return parse_pcb(
        '(kicad_pcb (version 20260206) (generator "pcbnew") '
        f'(footprint "{fp}" (property "Reference" "{ref}"){fp_extra} '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))) '
        '(footprint "Connector_PinHeader:PinHeader_1x02" (property "Reference" "J1") '
        '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))'
    )


def _swaps(d, b, ref="C1", spec=None):
    sp = parse_spec(spec or {"nets": {"A": [f"{ref}.1", "J1.1"], "B": [f"{ref}.2", "J1.2"]}})
    return [m for m in generate(d, b, seed=0, cap=100, spec=sp) if m.operator in ("pin_swap", "pad_swap")
            and f"{ref}." in m.description]


STOCK_DESCR = ("Capacitor SMD 0603 (1608 Metric), square (rectangular) end terminal, IPC_7351 nominal, "
               "(Body size source: IPC-SM-782 page 76, https://www.pcb-3d.com/), generated with kicad-footprint-generator")


@pytest.mark.parametrize("fp_extra", [
    "",
    f' (descr "{STOCK_DESCR}") (tags "capacitor")',
    ' (property "Description" "Unpolarized capacitor")',
])
def test_clean_stock_capacitor_control_stays_equivalent(fp_extra):
    swaps = _swaps(_net(), _board(fp_extra))
    assert len(swaps) == 2 and all(m.classification == "equivalent" for m in swaps), [m.reason for m in swaps]


def test_clean_stock_capacitor_with_kicad10_empty_pin_names_stays_equivalent():
    swaps = _swaps(_net(pin_name=""), _board())
    assert len(swaps) == 2 and all(m.classification == "equivalent" for m in swaps)


@pytest.mark.parametrize("fp_extra", [
    ' (tags "capacitor_polarized")',                    # reported
    ' (descr "Polarity sensitive capacitor")',          # reported
    ' (tags "capacitor polarized")',
    ' (tags "capacitor-polarized")',
    ' (tags "CapacitorPolarized")',
    ' (tags "capacitor_polarised")',
    ' (tags "POLARIZED")',
    ' (tags "cap pol")',
    ' (tags "C_Pol")',
    ' (tags "CPol")',
    ' (tags "CP")',
    ' (tags "cp_elec")',
    ' (tags "Al-Elec")',
    ' (tags "elec cap")',
    ' (descr "tantalum chip capacitor")',
    ' (descr "Tant 10uF")',
    ' (descr "Electrolytic capacitor, 6.3V")',
    ' (descr "aluminium electrolytic")',
    ' (descr "polarity marking on pin 1")',
    ' (descr "non-polarized? check datasheet")',         # ambiguous phrase defeats (fails safe)
    ' (descr "anode band")',
    ' (tags "LEDs")',
    ' (property "Description" "Polarized capacitor")',
])
def test_board_polarity_text_defeats_equivalence(fp_extra):
    swaps = _swaps(_net(), _board(fp_extra))
    assert len(swaps) == 2 and all(m.classification == "genuine" and m.reason for m in swaps), [m.reason for m in swaps]


@pytest.mark.parametrize("kw", [
    dict(value="10uF tant"),
    dict(value="CP"),
    dict(lp_desc="Polarized capacitor"),
    dict(lp_desc="Unpolarized capacitor, 16V"),          # unrecognised description word: not positive evidence
    dict(lp_desc="Mystery two-pin part"),                 # unknown description
    dict(lp_desc="capacitor_polarized"),
    dict(fp="Capacitor_SMD:CP_Elec_5x5.4"),
    dict(fp="Capacitor_Tantalum_SMD:CP_EIA-3216-18_Kemet-A"),
    dict(fp="Capacitor_THT:CP_Radial_D5.0mm_P2.00mm"),
    dict(fp="Capacitor_SMD:C_Elec_3x5.4mm"),
    dict(fp="Custom:TwoPin"),                             # custom footprint: no positive footprint evidence
    dict(fp="MyLib:C_0603_1608Metric"),                   # project library with a stock-looking name
    dict(fp="Resistor_SMD:R_0603_1608Metric"),            # footprint family inconsistent with Device:C
    dict(fp=""),                                          # no footprint: no positive footprint evidence
    dict(comp_extra=' (property (name "ki_keywords") (value "cap capacitor polarized"))'),
    dict(comp_extra=' (property (name "Description") (value "Polarity sensitive capacitor"))'),
    dict(comp_extra=' (property (name "Description") (value "Unpolarized capacitor X7R 50V"))'),
])
def test_netlist_polarity_or_missing_positive_evidence_is_genuine(kw):
    d = _net(**kw)
    fp = kw.get("fp", "Capacitor_SMD:C_0603_1608Metric") or "Capacitor_SMD:C_0603_1608Metric"
    for b in (None, _board(fp=fp)):
        swaps = _swaps(d, b)
        assert swaps and all(m.classification == "genuine" and m.reason for m in swaps), (kw, [m.reason for m in swaps])


def test_board_footprint_must_also_be_stock_family():
    swaps = _swaps(_net(), _board(fp="Custom:C_0603"))
    assert swaps and all(m.classification == "genuine" for m in swaps)


@pytest.mark.parametrize("part,fp,desc", [
    ("R", "Resistor_SMD:R_0603_1608Metric", "Resistor"),
    ("R_Small", "Resistor_SMD:R_0402_1005Metric", "Resistor, small symbol"),
    ("R_US", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", "Resistor, US symbol"),
    ("C_Small", "Capacitor_SMD:C_0805_2012Metric_Pad1.18x1.45mm_HandSolder", "Unpolarized capacitor, small symbol"),
    ("C", "Capacitor_THT:C_Disc_D5.0mm_W2.5mm_P5.00mm", "Unpolarized capacitor"),
    ("L", "Inductor_SMD:L_0805_2012Metric", "Inductor"),
    ("FerriteBead_Small", "Inductor_SMD:L_0603_1608Metric", "Ferrite bead, small symbol"),
])
def test_stock_families_with_stock_footprints_are_equivalent(part, fp, desc):
    d = _net(ref="X1", part=part, fp=fp, lp_desc=desc, value="v")
    swaps = _swaps(d, _board(ref="X1", fp=fp), ref="X1")
    assert len(swaps) == 2 and all(m.classification == "equivalent" for m in swaps), [m.reason for m in swaps]


def test_spec_symmetric_true_still_defeated_by_polarity_text():
    d = _net(fp="Custom:TwoPin")
    spec = {"nets": {"A": ["C1.1", "J1.1"], "B": ["C1.2", "J1.2"]}, "parts": {"C1": {"symmetric": True}}}
    assert all(m.classification == "equivalent" for m in _swaps(d, _board(fp="Custom:TwoPin"), spec=spec))
    assert all(m.classification == "genuine"
               for m in _swaps(d, _board(' (tags "capacitor_polarized")', fp="Custom:TwoPin"), spec=spec))


