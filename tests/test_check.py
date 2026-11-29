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
