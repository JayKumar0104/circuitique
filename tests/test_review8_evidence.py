"""Review 8 (B): every accepted metadata copy is collected through one path, and equivalence needs EVERY copy to agree
with the stock non-polar evidence. One copy conflicting at a time, on the bundled example (netlist and board)."""
import os

import pytest
import yaml

from circuitverify.mutate import generate
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.spec import parse_spec

EX = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")


def _read(name):
    with open(os.path.join(EX, name), encoding="utf-8") as fh:
        return fh.read()


NET = _read("opamp_buffer.net")
PCB = _read("opamp_buffer.kicad_pcb")
SPEC = yaml.safe_load(_read("spec.yaml"))

EXPECTED_EQUIVALENT = sorted(
    [f"pin_swap-{n:03d}" for n in (1, 2, 3, 4, 9, 10, 11, 12)]
    + [f"pad_swap-{n:03d}" for n in (1, 2, 3, 4, 9, 10, 11, 12)]
)


def _segment(text, start_marker, end_marker):
    i = text.index(start_marker)
    j = text.index(end_marker, i + len(start_marker))
    return i, j


def _edit_c1_comp(old, new, net=NET):
    """Replace ``old`` (first occurrence) inside C1's (comp ...) record only."""
    i, j = _segment(net, '(ref "C1")', "(comp")
    seg = net[i:j]
    assert old in seg, old
    return net[:i] + seg.replace(old, new, 1) + net[j:]


def _edit_device_c_libpart(old, new, net=NET):
    """Replace ``old`` (first occurrence) inside the Device:C (libpart ...) record only."""
    i, j = _segment(net, '(lib "Device")\n\t\t\t(part "C")\n\t\t\t(description', "(libpart")
    seg = net[i:j]
    assert old in seg, old
    return net[:i] + seg.replace(old, new, 1) + net[j:]


def _edit_c1_footprint(old, new, pcb=PCB):
    """Replace ``old`` (first occurrence) inside C1's board (footprint ...) record only."""
    r = pcb.index('(property "Reference" "C1"')
    i = pcb.rindex("(footprint ", 0, r)
    j = pcb.index("\n\t(footprint ", r)
    seg = pcb[i:j]
    assert old in seg, old
    return pcb[:i] + seg.replace(old, new, 1) + pcb[j:]


def _mutants(net=NET, pcb=PCB, spec=None):
    return generate(parse_netlist(net), parse_pcb(pcb), seed=0, cap=60, spec=parse_spec(spec or SPEC))


def _c1_swaps(ms):
    out = [m for m in ms if m.operator in ("pin_swap", "pad_swap") and "C1.1" in m.description]
    assert {m.operator for m in out} == {"pin_swap", "pad_swap"}
    return out


def test_unmodified_example_keeps_the_same_sixteen_equivalents():
    ms = _mutants()
    assert sorted(m.id for m in ms if m.classification == "equivalent") == EXPECTED_EQUIVALENT
    assert sorted(m.id for m in ms if m.classification == "ignored") == ["value_changed-005", "value_changed-006"]
    assert not [m for m in ms if m.classification == "invalid"]


def test_replay_a_direct_comp_description_conflicting_with_the_other_copies():
    net = NET.replace('(ref "C1")', '(ref "C1")\n\t\t\t(description "Polarity sensitive capacitor")', 1)
    for m in _c1_swaps(_mutants(net)):
        assert m.classification == "genuine" and "netlist comp description" in m.reason, m.reason


def test_replay_b_polarised_footprint_filters():
    net = _edit_device_c_libpart('(fp "C_*")', '(fp "CP_*")', _edit_c1_comp('(value "C_*")', '(value "CP_*")'))
    ms = _mutants(net)
    for m in _c1_swaps(ms):
        assert m.classification == "genuine" and "ki_fp_filters" in m.reason and "libpart footprints" in m.reason
    # The libpart is shared by C1..C4, so every Device:C swap is now genuine; the resistors stay equivalent.
    eq = sorted(m.id for m in ms if m.classification == "equivalent")
    assert eq == sorted(f"{op}-{n:03d}" for op in ("pin_swap", "pad_swap") for n in (9, 10, 11, 12))


NETLIST_COMP_CONFLICTS = [
    # (old, new) inside C1's comp record; each leaves every other copy at its stock value
    ('(ref "C1")', '(ref "C1")\n\t\t\t(description "Capacitor")'),            # stock vocabulary, but disagrees
    ('(name "Description")\n\t\t\t\t)', '(name "Description") "Polarized capacitor")'),
    ('(name "Description")\n\t\t\t\t)', '(name "Description") "Unpolarized capacitor, small symbol")'),
    ('(description "Unpolarized capacitor")', '(description "Polarized capacitor")'),     # libsource
    ('(description "Unpolarized capacitor")', '(description "Capacitor")'),               # libsource, disagrees
    ('(value "cap capacitor")', '(value "cap capacitor elec")'),                          # ki_keywords
    ('(value "cap capacitor")', '(value "cap capacitor ceramic")'),                       # unlisted keyword word
    ('(value "C_*")', '(value "CP_*")'),                                                  # ki_fp_filters alone
    ('(value "C_*")', '(value "C_0603*")'),                                               # unlisted filter, no polarity word
    ('(value "C_*")', '(value "C_* CP_*")'),
    ('"Capacitor_SMD:C_0603_1608Metric")', '"Capacitor_SMD:CP_Elec_4x5.4")'),             # fields/Footprint
    ('"Capacitor_SMD:C_0603_1608Metric")', '"Capacitor_SMD:C_0805_2012Metric")'),         # fields/Footprint, disagrees
    ('(datasheet "~")', '(datasheet "tantalum_chip_datasheet")'),
    ('(name "Datasheet") "~")', '(name "Datasheet") "electrolytic_datasheet")'),
    ('(fields', '(fields\n\t\t\t\t(field\n\t\t\t\t\t(name "Polarity") "marked")'),          # user field
    ('(property', '(property\n\t\t\t\t(name "ki_description")\n\t\t\t\t(value "Polarized capacitor"))\n\t\t\t(property'),
    ('(property', '(property\n\t\t\t\t(name "ki_description")\n\t\t\t\t(value "Capacitor"))\n\t\t\t(property'),
]


@pytest.mark.parametrize("old,new", NETLIST_COMP_CONFLICTS)
def test_one_conflicting_netlist_comp_copy_makes_c1_swaps_genuine(old, new):
    ms = _mutants(_edit_c1_comp(old, new))
    for m in _c1_swaps(ms):
        assert m.classification == "genuine" and m.reason, (old, new, m.reason)
    # other parts are unaffected
    assert sum(m.classification == "equivalent" for m in ms) == len(EXPECTED_EQUIVALENT) - 2


LIBPART_CONFLICTS = [
    ('(description "Unpolarized capacitor")', '(description "Capacitor")'),
    ('(name "Description") "Unpolarized capacitor")', '(name "Description") "Polarized capacitor")'),
    ('(name "Description") "Unpolarized capacitor")', '(name "Description") "Capacitor")'),
    ('(fp "C_*")', '(fp "CP_*")'),
    ('(fp "C_*")', '(fp "Capacitor*")'),
    ('(name "Reference") "C")', '(name "Reference") "CP")'),
    ('(name "Reference") "C")', '(name "Reference") "Q")'),                             # not the stock prefix
    ('(name "Value") "C")', '(name "Value") "C_Polarized")'),
    ('(name "Value") "C")', '(name "Value") "C2")'),                                     # not the symbol name
    ('(name "Footprint")\n\t\t\t\t)', '(name "Footprint") "Capacitor_SMD:CP_Elec_4x5.4")'),
    ('(name "Datasheet")\n\t\t\t\t)', '(name "Datasheet") "tantalum_datasheet")'),
    ('(description "Unpolarized capacitor")', '(description "Unpolarized capacitor")\n\t\t\t(docs "electrolytic_datasheet")'),
    ('(fields', '(fields\n\t\t\t\t(field\n\t\t\t\t\t(name "Polarity") "anode marked")'),
]


@pytest.mark.parametrize("old,new", LIBPART_CONFLICTS)
def test_one_conflicting_libpart_copy_makes_every_device_c_swap_genuine(old, new):
    ms = _mutants(_edit_device_c_libpart(old, new))
    for m in _c1_swaps(ms):
        assert m.classification == "genuine" and m.reason, (old, new, m.reason)
    assert all(m.classification == "genuine" for m in ms
               if m.operator in ("pin_swap", "pad_swap") and m.description.split()[2].startswith("C"))


BOARD_CONFLICTS = [
    ('(property "Description" ""', '(property "Description" "Polarized capacitor"'),
    ('(property "Description" ""', '(property "Description" "Capacitor"'),                     # disagrees
    ('(property "Datasheet" ""', '(property "Datasheet" "tantalum_datasheet"'),
    ('(property "KiLib_Generator" "SMD_2terminal_chip_molded"', '(property "KiLib_Generator" "CP_Elec"'),
    ('(attr smd)', '(attr smd)\n\t\t(property "Footprint" "Capacitor_SMD:C_0805_2012Metric")'),  # disagrees
    ('(attr smd)', '(attr smd)\n\t\t(property "Polarity" "marked")'),
    ('(attr smd)', '(attr smd)\n\t\t(descr "Polarity sensitive capacitor")'),
    ('(attr smd)', '(attr smd)\n\t\t(tags "capacitor_polarized")'),
    ('(attr smd)', '(attr smd)\n\t\t(fp_text user "polarity mark" (at 0 0) (layer "F.SilkS"))'),
    ('(attr smd)', '(attr smd)\n\t\t(fp_text value "10uF tant" (at 0 0) (layer "F.Fab"))'),
]


@pytest.mark.parametrize("old,new", BOARD_CONFLICTS)
def test_one_conflicting_board_copy_makes_c1_swaps_genuine(old, new):
    ms = _mutants(pcb=_edit_c1_footprint(old, new))
    for m in _c1_swaps(ms):
        assert m.classification == "genuine" and m.reason, (old, new, m.reason)
    assert sum(m.classification == "equivalent" for m in ms) == len(EXPECTED_EQUIVALENT) - 2


@pytest.mark.parametrize("attrs", [
    {"value": "10nF", "footprint": "Capacitor_SMD:C_0805_2012Metric"},    # differs from the netlist footprint
    {"value": "10nF", "footprint": "CP_Elec_4x5.4"},
    {"value": "10nF tant", "footprint": "Capacitor_SMD:C_0603_1608Metric"},
])
def test_one_conflicting_spec_copy_makes_c1_swaps_genuine(attrs):
    spec = dict(SPEC, parts=dict(SPEC["parts"], C1=attrs))
    for m in _c1_swaps(_mutants(spec=spec)):
        assert m.classification == "genuine" and m.reason, (attrs, m.reason)


def test_spec_footprint_without_library_is_consistent():
    spec = dict(SPEC, parts=dict(SPEC["parts"], C1={"value": "10nF", "footprint": "C_0603_1608Metric"}))
    assert all(m.classification == "equivalent" for m in _c1_swaps(_mutants(spec=spec)))


@pytest.mark.parametrize("old,new", [
    ('(ref "C1")', '(ref "C1")\n\t\t\t(description "Unpolarized capacitor")'),              # identical copy
    ('(name "Description")\n\t\t\t\t)', '(name "Description") "Unpolarized capacitor")'),
    ('(fields', '(fields\n\t\t\t\t(field\n\t\t\t\t\t(name "MPN") "GRM188R71H103KA01D")'),   # unrelated user field
])
def test_consistent_extra_copies_keep_equivalence(old, new):
    assert all(m.classification == "equivalent" for m in _c1_swaps(_mutants(_edit_c1_comp(old, new))))


def test_symmetric_true_is_overridden_by_a_polarity_indicator_in_any_copy():
    spec = dict(SPEC, parts=dict(SPEC["parts"], C1=dict(SPEC["parts"]["C1"], symmetric=True)))
    net = _edit_c1_comp('(value "C_*")', '(value "CP_*")')
    for m in _c1_swaps(_mutants(net, spec=spec)):
        assert m.classification == "genuine" and "conflicts" in m.reason


def test_symmetric_true_does_not_require_stock_copy_agreement():
    """symmetric: true is the declaration for non-stock parts: copies need not match the stock forms, only be free of
    polarity indicators."""
    spec = dict(SPEC, parts=dict(SPEC["parts"], C1=dict(SPEC["parts"]["C1"], symmetric=True)))
    net = _edit_c1_comp('(value "C_*")', '(value "C_0603*")')
    assert all(m.classification == "equivalent" for m in _c1_swaps(_mutants(net, spec=spec)))


def test_repeated_direct_comp_description_is_rejected():
    from circuitverify.model import LoadError
    net = NET.replace('(ref "C1")', '(ref "C1")\n\t\t\t(description "a")\n\t\t\t(description "b")', 1)
    with pytest.raises(LoadError):
        parse_netlist(net)
