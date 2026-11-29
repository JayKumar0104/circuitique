"""Known-answer tests for every finding kind, on a small synthetic design."""
import copy

import pytest

from circuitverify.check import check_board, check_design, run_checks
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.spec import parse_spec
from helpers import make_net, make_pcb

R, C = "Resistor_SMD:R_0603_1608Metric", "Capacitor_SMD:C_0603_1608Metric"
PARTS = {"R1": ("10k", R), "R2": ("1k", R), "C1": ("100nF", C), "J1": ("Conn", "H:Hdr3")}
NETS = {"/IN": [("J1", "1"), ("R1", "1")], "/MID": [("R1", "2"), ("R2", "1"), ("C1", "1")],
        "GND": [("J1", "2"), ("R2", "2"), ("C1", "2")], "unconnected-(J1-Pad3)": [("J1", "3")]}
SPEC = {"parts": {"R1": {"value": "10k", "footprint": R}, "R2": {"value": "1k"}, "C1": {"value": "100nF"}, "J1": {}},
        "nets": {"IN": ["J1.1", "R1.1"], "MID": ["R1.2", "R2.1", "C1.1"], "GND": ["J1.2", "R2.2", "C1.2"]}}


def run(parts=None, nets=None, spec=None, **kw):
    p = copy.deepcopy(PARTS if parts is None else parts)
    n = copy.deepcopy(NETS if nets is None else nets)
    s = copy.deepcopy(SPEC if spec is None else spec)
    return check_design(parse_spec(s), parse_netlist(make_net(p, n)), **kw)


def kinds(fs):
    return sorted(f.kind for f in fs)


def test_baseline_passes():
    assert run() == []


def test_missing_part():
    parts = {k: v for k, v in PARTS.items() if k != "C1"}
    nets = {k: [x for x in v if x[0] != "C1"] for k, v in NETS.items()}
    assert kinds(run(parts, nets)) == ["missing_part"]


def test_extra_part():
    parts = dict(PARTS, R9=("1k", R))
    nets = dict(NETS)
    nets["/MID"] = NETS["/MID"] + [("R9", "1")]
    nets["GND"] = NETS["GND"] + [("R9", "2")]
    assert kinds(run(parts, nets)) == ["extra_part"]


def test_ignored_extra_part():
    parts = dict(PARTS, FID1=("F", "Fid"))
    spec = copy.deepcopy(SPEC)
    spec["options"] = {"ignore_parts": ["FID*"]}
    assert run(parts, spec=spec) == []


def test_value_mismatch_and_equivalent_value_ok():
    parts = dict(PARTS, R1=("100k", R))
    assert kinds(run(parts)) == ["value_mismatch"]
    assert run(dict(PARTS, C1=("0.1uF", C))) == []


def test_value_not_checked_when_spec_has_none():
    parts = dict(PARTS, J1=("anything", "H:Hdr3"))
    assert run(parts) == []


def test_footprint_mismatch():
    assert kinds(run(dict(PARTS, R1=("10k", C)))) == ["footprint_mismatch"]


def test_footprint_without_library_prefix_in_spec():
    spec = copy.deepcopy(SPEC)
    spec["parts"]["R1"]["footprint"] = "R_0603_1608Metric"
    assert run(spec=spec) == []


def test_missing_pin_open():
    nets = copy.deepcopy(NETS)
    nets["/MID"].remove(("C1", "1"))
    nets["unconnected-(C1-Pad1)"] = [("C1", "1")]
    assert kinds(run(nets=nets)) == ["missing_pin"]


def test_extra_pin():
    nets = copy.deepcopy(NETS)
    del nets["unconnected-(J1-Pad3)"]
    nets["GND"].append(("J1", "3"))
    assert kinds(run(nets=nets)) == ["extra_pin"]


def test_moved_pin_to_another_existing_net():
    nets = copy.deepcopy(NETS)
    nets["/MID"].remove(("C1", "1"))
    nets["GND"].append(("C1", "1"))
    fs = run(nets=nets)
    assert kinds(fs) == ["moved_pin"] and fs[0].items == ["C1.1"]


def test_pin_swap_within_part_reports_both_pins_moved():
    nets = copy.deepcopy(NETS)
    nets["/MID"] = [("R1", "1"), ("R2", "1"), ("C1", "1")]
    nets["/IN"] = [("J1", "1"), ("R1", "2")]
    assert kinds(run(nets=nets)) == ["moved_pin", "moved_pin"]


def test_merged_nets():
    nets = copy.deepcopy(NETS)
    nets["/MID"] = NETS["/MID"] + NETS["/IN"]
    del nets["/IN"]
    fs = run(nets=nets)
    assert kinds(fs) == ["merged_nets"] and fs[0].items == ["IN", "MID"]


def test_split_net():
    nets = copy.deepcopy(NETS)
    nets["/MID"] = [("R1", "2"), ("R2", "1")]
    nets["/MID2"] = [("C1", "1")]
    fs = run(nets=nets)
    assert kinds(fs) == ["split_net"] and fs[0].items == ["C1.1"]


def test_pin_moved_to_new_net_is_a_split():
    nets = copy.deepcopy(NETS)
    nets["/MID"].remove(("C1", "1"))
    nets["/NEWNET"] = [("C1", "1")]
    assert kinds(run(nets=nets)) == ["split_net"]


def test_net_name_comparison_off_by_default_and_on_by_flag():
    nets = {("/RENAMED" if k == "/MID" else k): v for k, v in NETS.items()}
    assert run(nets=nets) == []
    fs = run(nets=nets, compare_net_names=True)
    assert kinds(fs) == ["net_name_mismatch"] and fs[0].items == ["MID", "RENAMED"]


def test_net_names_equal_with_slash_prefix_pass_when_compared():
    assert run(compare_net_names=True) == []


def test_name_swap_is_invisible_without_name_comparison_but_seen_with_it():
    nets = copy.deepcopy(NETS)
    nets["/IN"], nets["/MID"] = NETS["/MID"], NETS["/IN"]
    # swapped names: same partition
    assert run(nets=nets) == []
    assert kinds(run(nets=nets, compare_net_names=True)) == ["net_name_mismatch", "net_name_mismatch"]


def test_ignore_pins():
    nets = copy.deepcopy(NETS)
    del nets["unconnected-(J1-Pad3)"]
    nets["GND"].append(("J1", "3"))
    spec = copy.deepcopy(SPEC)
    spec["options"] = {"ignore_pins": ["J1.3"]}
    assert run(nets=nets, spec=spec) == []


def test_missing_part_does_not_also_report_its_pins():
    parts = {k: v for k, v in PARTS.items() if k != "R2"}
    nets = {k: [x for x in v if x[0] != "R2"] for k, v in NETS.items()}
    assert kinds(run(parts, nets)) == ["missing_part"]


# ---------------- board
NL = parse_netlist(make_net(PARTS, NETS))
SP = parse_spec(SPEC)
FP = {"R1": (R, {"1": "/IN", "2": "/MID"}), "R2": (R, {"1": "/MID", "2": "GND"}), "C1": (C, {"1": "/MID", "2": "GND"}),
      "J1": ("H:Hdr3", {"1": "/IN", "2": "GND", "3": None}), "H1": ("MountingHole:M3", {"": None})}


def board(fp=None, **kw):
    return parse_pcb(make_pcb(copy.deepcopy(FP if fp is None else fp), **kw))


def test_board_baseline_passes_both_styles():
    assert check_board(SP, NL, board()) == []
    assert check_board(SP, NL, board(legacy=True)) == []


def test_pad_net_mismatch_and_unconnected_pad_with_net():
    fp = copy.deepcopy(FP)
    fp["C1"][1]["1"] = "GND"
    fs = check_board(SP, NL, board(fp))
    assert kinds(fs) == ["pad_net_mismatch"] and fs[0].items == ["C1.1"]
    fp = copy.deepcopy(FP)
    fp["J1"][1]["3"] = "GND"
    assert kinds(check_board(SP, NL, board(fp))) == ["pad_net_mismatch"]


def test_pad_with_no_net_where_netlist_has_one():
    fp = copy.deepcopy(FP)
    fp["R1"][1]["2"] = None
    assert kinds(check_board(SP, NL, board(fp))) == ["pad_net_mismatch"]


def test_pad_missing():
    fp = copy.deepcopy(FP)
    del fp["R1"][1]["2"]
    assert kinds(check_board(SP, NL, board(fp))) == ["pad_missing"]


def test_board_missing_part():
    fp = {k: v for k, v in FP.items() if k != "C1"}
    assert kinds(check_board(SP, NL, board(fp))) == ["board_missing_part"]


def test_board_extra_part_only_if_pads_are_connected():
    fp = dict(copy.deepcopy(FP), X9=(R, {"1": "GND", "2": None}))
    assert kinds(check_board(SP, NL, board(fp))) == ["board_extra_part"]
    fp = dict(copy.deepcopy(FP), FID1=("Fiducial:F", {"1": None}))
    assert check_board(SP, NL, board(fp)) == []


def test_board_footprint_mismatch():
    fp = copy.deepcopy(FP)
    fp["R1"] = (C, fp["R1"][1])
    assert kinds(check_board(SP, NL, board(fp))) == ["board_footprint_mismatch"]


def test_run_checks_combines():
    fp = copy.deepcopy(FP)
    fp["C1"][1]["1"] = "GND"
    nets = copy.deepcopy(NETS)
    nets["/MID"].remove(("C1", "1"))
    nets["unconnected-(C1-Pad1)"] = [("C1", "1")]
    fs = run_checks(SP, parse_netlist(make_net(PARTS, nets)), board(fp))
    assert "missing_pin" in kinds(fs) and "pad_net_mismatch" in kinds(fs)


# ---- Review A3: net identity, name normalisation, singleton merges

def _spec(nets, **opt):
    return parse_spec({"nets": nets, "options": opt} if opt else {"nets": nets})


def test_distinct_nets_a_and_slash_a_are_rejected_not_merged_by_normalisation():
    """Spec A: [U1.1, U2.1] used to PASS against two different net records named A and /A."""
    from circuitverify.model import LoadError
    parts = {"U1": ("x", ""), "U2": ("x", "")}
    with pytest.raises(LoadError, match="ambiguous"):
        parse_netlist(make_net(parts, {"A": [("U1", "1")], "/A": [("U2", "1")]}))


def test_two_net_records_with_one_name_or_one_code_are_rejected():
    from circuitverify.model import LoadError
    parts = {"U1": ("x", ""), "U2": ("x", "")}
    txt = make_net(parts, {"A": [("U1", "1")], "B": [("U2", "1")]})
    with pytest.raises(LoadError, match="more than one"):
        parse_netlist(txt.replace('(name "B")', '(name "A")'))
    with pytest.raises(LoadError, match="code"):
        parse_netlist(txt.replace('(code "2")', '(code "1")'))


def test_spec_names_are_normalised_like_netlist_names():
    nets = {"/A": [("R1", "1"), ("R2", "1")], "GND": [("R1", "2")]}
    parts = {"R1": ("1k", ""), "R2": ("1k", "")}
    spec = _spec({"/A": ["R1.1", "R2.1"], "GND": ["R1.2"]}, compare_net_names=True)
    assert check_design(spec, parse_netlist(make_net(parts, nets))) == []
    spec2 = _spec({"A": ["R1.1", "R2.1"], "GND": ["R1.2"]}, compare_net_names=True)
    assert check_design(spec2, parse_netlist(make_net(parts, nets))) == []


def test_spec_names_that_collide_after_normalisation_are_rejected():
    from circuitverify.model import LoadError
    with pytest.raises(LoadError):
        _spec({"A": ["R1.1"], "/A": ["R2.1"]})
    with pytest.raises(LoadError):
        _spec({"unconnected-x": ["R1.1"]})


def test_complete_singleton_spec_net_merged_into_a_larger_net_is_a_merge():
    parts = {"R1": ("1k", ""), "R2": ("1k", ""), "R3": ("1k", "")}
    spec = _spec({"X": ["R1.1"], "Y": ["R2.1", "R3.1"]})
    nets = {"Y": [("R1", "1"), ("R2", "1"), ("R3", "1")]}
    fs = check_design(spec, parse_netlist(make_net(parts, nets)))
    assert kinds(fs) == ["merged_nets"] and fs[0].items == ["X", "Y"]


def test_one_pin_of_a_larger_net_moving_is_still_moved_pin():
    parts = {"R1": ("1k", ""), "R2": ("1k", ""), "R3": ("1k", "")}
    spec = _spec({"X": ["R1.1", "R2.1"], "Y": ["R3.1"], "Z": ["R3.2"]})
    nets = {"X": [("R1", "1")], "Y": [("R3", "1"), ("R2", "1")], "Z": [("R3", "2")]}
    assert kinds(check_design(spec, parse_netlist(make_net(parts, nets)))) == ["moved_pin"]


def test_fragment_of_a_split_that_joins_a_larger_net_is_reported_as_moved_pins_and_fails():
    parts = {f"R{i}": ("1k", "") for i in range(1, 8)}
    spec = _spec({"S": ["R1.1", "R2.1", "R3.1", "R4.1"], "T": ["R5.1", "R6.1", "R7.1"]})
    nets = {"S": [("R1", "1"), ("R2", "1")], "T": [("R3", "1"), ("R4", "1"), ("R5", "1"), ("R6", "1"), ("R7", "1")]}
    fs = check_design(spec, parse_netlist(make_net(parts, nets)))
    assert kinds(fs) == ["moved_pin", "moved_pin"] and sorted(f.items[0] for f in fs) == ["R3.1", "R4.1"]


def test_board_pad_names_are_normalised_like_netlist_names():
    fp = {"R1": (R, {"1": "/A", "2": "GND"}), "R2": (R, {"1": "/A", "2": "GND"})}   # board "/A", netlist "A" in the spec
    nets = {"/A": [("R1", "1"), ("R2", "1")], "GND": [("R1", "2"), ("R2", "2")]}
    d = parse_netlist(make_net({"R1": ("1k", R), "R2": ("1k", R)}, nets))
    assert check_board(_spec({"A": ["R1.1", "R2.1"], "GND": ["R1.2", "R2.2"]}), d, parse_pcb(make_pcb(fp))) == []


# ---- Review 3: shared unconnected-* nets hide shorts

def test_shared_unconnected_net_in_netlist_fails_check():
    """Codex review 3: U1.2 and U1.3 sharing /unconnected-(U1-Pad2) is a real short, not two opens."""
    parts = {"U1": ("IC", "")}
    spec = _spec({"A": ["U1.1"]})
    nets = {"A": [("U1", "1")], "/unconnected-(U1-Pad2)": [("U1", "2"), ("U1", "3")]}
    d = parse_netlist(make_net(parts, nets))
    fs = check_design(spec, d)
    assert kinds(fs) == ["extra_pin", "extra_pin"]
    assert sorted(f.items[0] for f in fs) == ["U1.2", "U1.3"]
    assert "unconnected-(U1-Pad2)" in d.nets()


def test_shared_unconnected_net_across_parts_and_without_slash():
    parts = {"U1": ("IC", ""), "U2": ("IC", "")}
    spec = _spec({"A": ["U1.1", "U2.1"]})
    nets = {"A": [("U1", "1"), ("U2", "1")], "unconnected-(U1-Pad2)": [("U1", "2"), ("U2", "2")]}
    fs = check_design(spec, parse_netlist(make_net(parts, nets)))
    assert kinds(fs) == ["extra_pin", "extra_pin"]
    assert sorted(f.items[0] for f in fs) == ["U1.2", "U2.2"]


def test_shared_unconnected_net_merging_two_spec_nets_reports_merged_nets():
    parts = {"U1": ("IC", "")}
    spec = _spec({"A": ["U1.1"], "B": ["U1.2"]})
    nets = {"/unconnected-(U1-Pad1)": [("U1", "1"), ("U1", "2")]}
    fs = check_design(spec, parse_netlist(make_net(parts, nets)))
    assert kinds(fs) == ["merged_nets"]


def test_singleton_and_stacked_unconnected_net_still_passes():
    parts = {"U1": ("IC", "")}
    spec = _spec({"A": ["U1.1"]})
    nets = {
        "A": [("U1", "1")],
        "/unconnected-(U1-Pad2)": [("U1", "2"), ("U1", "2")],   # same terminal listed twice
        "/unconnected-(U1-Pad3)": [("U1", "3")],
    }
    d = parse_netlist(make_net(parts, nets))
    assert check_design(spec, d) == []
    assert list(d.nets()) == ["A"]


@pytest.mark.parametrize("legacy", [False, True])
def test_shared_unconnected_net_on_board_fails_check(legacy):
    """Codex review 3: board pads 2 and 3 sharing unconnected-(U1-Pad2) while netlist leaves them open."""
    parts = {"U1": ("IC", "Package_SO:SOIC-8")}
    spec = _spec({"A": ["U1.1"]})
    d_open = parse_netlist(make_net(parts, {"A": [("U1", "1")]}))
    d_single = parse_netlist(make_net(parts, {
        "A": [("U1", "1")],
        "/unconnected-(U1-Pad2)": [("U1", "2")],
        "/unconnected-(U1-Pad3)": [("U1", "3")],
    }))
    b = parse_pcb(make_pcb({
        "U1": ("Package_SO:SOIC-8", {"1": "A", "2": "unconnected-(U1-Pad2)", "3": "unconnected-(U1-Pad2)"}),
    }, legacy=legacy))
    for d in (d_open, d_single):
        fs = run_checks(spec, d, b)
        assert kinds(fs) == ["pad_net_mismatch", "pad_net_mismatch"]
        assert sorted(f.items[0] for f in fs) == ["U1.2", "U1.3"]


def test_shared_unconnected_net_on_board_across_footprints_fails():
    parts = {"U1": ("IC", "Package_SO:SOIC-8"), "U2": ("IC", "Package_SO:SOIC-8")}
    spec = _spec({"A": ["U1.1", "U2.1"]})
    d = parse_netlist(make_net(parts, {"A": [("U1", "1"), ("U2", "1")]}))
    b = parse_pcb(make_pcb({
        "U1": ("Package_SO:SOIC-8", {"1": "A", "2": "unconnected-(U1-Pad2)"}),
        "U2": ("Package_SO:SOIC-8", {"1": "A", "2": "unconnected-(U1-Pad2)"}),
    }))
    fs = run_checks(spec, d, b)
    assert kinds(fs) == ["pad_net_mismatch", "pad_net_mismatch"]
    assert sorted(f.items[0] for f in fs) == ["U1.2", "U2.2"]


def test_duplicate_physical_pads_same_number_on_singleton_unconnected_net_pass():
    parts = {"U1": ("IC", "Package_SO:SOIC-8")}
    spec = _spec({"A": ["U1.1"]})
    d = parse_netlist(make_net(parts, {"A": [("U1", "1")], "unconnected-(U1-Pad2)": [("U1", "2")]}))
    pcb_txt = (
        '(kicad_pcb (version 20260206) (generator "pcbnew")'
        '(footprint "Package_SO:SOIC-8" (layer "F.Cu") (property "Reference" "U1" (at 0 0 0))'
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "A"))'
        '(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net "unconnected-(U1-Pad2)"))'
        '(pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net "unconnected-(U1-Pad2)"))'
        '))'
    )
    assert run_checks(spec, d, parse_pcb(pcb_txt)) == []


def test_shared_unconnected_net_missing_pad_on_board_reports_pad_missing():
    parts = {"U1": ("IC", "Package_SO:SOIC-8")}
    spec = _spec({"A": ["U1.1"]})
    d = parse_netlist(make_net(parts, {"A": [("U1", "1")], "/unconnected-(U1-Pad2)": [("U1", "2"), ("U1", "3")]}))
    b = parse_pcb(make_pcb({"U1": ("Package_SO:SOIC-8", {"1": "A", "2": "unconnected-(U1-Pad2)"})}))
    fs = check_board(spec, d, b)
    assert "pad_missing" in kinds(fs)


# ---- Review A4: the board footprint / ignore_parts exemptions are stated and tested

def _board_case(footprints, parts=None, spec=None):
    parts = parts or {"R1": ("10k", R), "U1": ("x", "L:F")}
    nets = {"A": [("R1", "1"), ("U1", "1")]}
    d = parse_netlist(make_net(parts, nets))
    return check_board(parse_spec(spec or {"nets": {"A": ["R1.1", "U1.1"]}}), d, parse_pcb(make_pcb(footprints)))


def test_board_footprint_is_not_compared_when_the_netlist_has_none():
    fps = {"R1": (R, {"1": "A"}), "U1": ("Anything:Else", {"1": "A"})}
    assert _board_case(fps, parts={"R1": ("10k", R), "U1": ("x", "")}) == []        # netlist footprint empty: not compared
    assert kinds(_board_case(fps)) == ["board_footprint_mismatch"]                    # netlist has one: compared


def test_ignore_parts_does_not_hide_an_explicitly_specified_part_missing_from_the_board():
    spec = {"parts": {"U1": {}}, "nets": {"A": ["R1.1", "U1.1"]}, "options": {"ignore_parts": ["U*"]}}
    assert kinds(_board_case({"R1": (R, {"1": "A"})}, spec=spec)) == ["board_missing_part"]
    # ... but an ignored part that the spec does not name may be absent from the board
    spec2 = {"nets": {"A": ["R1.1"]}, "options": {"ignore_parts": ["U*"]}}
    d = parse_netlist(make_net({"R1": ("10k", R), "U1": ("x", "")}, {"A": [("R1", "1")]}))
    assert check_board(parse_spec(spec2), d, parse_pcb(make_pcb({"R1": (R, {"1": "A"})}))) == []


def test_board_only_footprint_without_connected_pads_is_omitted_but_with_connected_pads_is_reported():
    fps = {"R1": (R, {"1": "A"}), "U1": ("L:F", {"1": "A"})}
    assert _board_case(dict(fps, H1=("MountingHole:H", {"": None, "1": None}))) == []
    assert kinds(_board_case(dict(fps, H2=("Misc:X", {"1": "A"})))) == ["board_extra_part"]
