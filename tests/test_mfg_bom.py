"""BOM against the netlist and against stated identities."""
import pytest
from test_mfg_common import SENSOR, netlist, one

PARTS = [("R1", "10k", "Lib:R_0603", {"MPN": "RC-10K"}, []), ("R2", "10k", "Lib:R_0603", {"MPN": "RC-10K"}, []),
         ("C1", "100nF", "Lib:C_0603", {}, []), ("R3", "100k", "Lib:R_0603", {"MPN": "RC-100K"}, ["dnp"]),
         ("H1", "Hole", "Lib:H", {}, ["exclude_from_bom", "exclude_from_pos_files"])]
NET = netlist(PARTS)
GOOD = ('"Reference","Value","Footprint","Quantity","DNP","MPN"\n"R1,R2","10k","Lib:R_0603","2","","RC-10K"\n'
        '"C1","100nF","Lib:C_0603","1","",""\n"R3","100k","Lib:R_0603","1","DNP","RC-100K"\n')


def check(tmp, bom, section=None, params=None, net=NET):
    return one(tmp, "mfg.bom_consistency", {"bom": section} if section else {}, params, bom=bom, netlist=net)


@pytest.mark.parametrize("bom", [
    GOOD, GOOD.replace("\n", "\r\n"), "﻿" + GOOD, GOOD.replace(",", ";").replace('"R1;R2"', '"R1,R2"'), GOOD.replace('"', "").replace("R1,R2", "R1-R2"),
    GOOD.replace('","', '"\t"').replace('"R1,R2"', '"R1 R2"'), GOOD + "\n\n", GOOD.replace('"10k"', '"10 k"'), GOOD.replace("100nF", "0.1uF"),
    "Designator,Comment,Package,Qty,DNP,Mfr Part Number\nR1-R2,10k,Lib:R_0603,2,no,RC-10K\nC1,100nF,Lib:C_0603,1,0,\nR3,100k,Lib:R_0603,0,yes,RC-100K\n",
    '"Reference","Value","Footprint","Quantity","MPN"\n"R1,R2","10k","Lib:R_0603","2","RC-10K"\n"C1","100nF","Lib:C_0603","1",""\n',   # DNP omitted
], ids=range(11))
def test_equivalent_spellings_pass(tmp_path, bom):
    r, found, _ = check(tmp_path, bom)
    assert r["verdict"] == "pass", r["reason"]
    assert r["scope"]["compared"] == 5 and not [f for f in found if not f[0].endswith("only_in_bom")]


@pytest.mark.parametrize("old,new,kind,items", [
    ('"C1","100nF","Lib:C_0603","1","",""\n', "", "bom.missing", ("C1",)),
    ('"R1,R2"', '"R1"', "bom.missing", ("R2",)),
    ('"C1"', '"C1,C9"', "bom.unknown_reference", ("C9",)),
    ('"C1"', '"C1,R1"', "bom.duplicate", ("R1",)),
    ('"C1","100nF"', '"C1","1uF"', "bom.value", ("C1",)),
    ('"10k"', '"100k"', "bom.value", ("R2",)),
    ("Lib:C_0603", "Lib:C_0805", "bom.footprint", ("C1",)),
    ('"2"', '"3"', "bom.quantity", ("R1", "R2")),
    ('"2"', '""', "bom.quantity", ("R1", "R2")),
    ('"DNP","RC', '"","RC', "bom.dnp_populated", ("R3",)),
    ('"1","",""', '"1","DNP",""', "bom.populated_dnp", ("C1",)),
    ('"RC-10K"', '"RC-11K"', "bom.mpn", ("R1",)),
    ('"RC-10K"', '""', "bom.mpn", ("R2",)),
    ('"C1"', '"C1,H1"', "bom.excluded_part_listed", ("H1",)),
])
def test_differences_fail_with_the_reference(tmp_path, old, new, kind, items):
    assert old in GOOD
    r, found, _ = check(tmp_path, GOOD.replace(old, new, 1))
    assert r["verdict"] == "fail" and (kind, items) in found


def test_kicad_grouping_that_merges_a_dnp_part_is_reported(tmp_path):
    """KiCad groups by value and then marks the whole row DNP (seen with 10.0.8)."""
    net = netlist([("R2", "100k", "l:R", {}, []), ("R3", "100k", "l:R", {}, ["dnp"]), ("R4", "100k", "l:R", {}, [])])
    r, found, _ = check(tmp_path, '"Refs","Value","Footprint","Qty","DNP"\n"R2-R4","100k","l:R","3","DNP"\n', net=net)
    assert r["verdict"] == "fail"
    assert {("bom.populated_dnp", ("R2",)), ("bom.populated_dnp", ("R4",))} <= found


def test_dnp_policies(tmp_path):
    without = "\n".join(GOOD.split("\n")[:3]) + "\n"
    assert check(tmp_path, GOOD, {"dnp_parts": "listed"})[0]["verdict"] == "pass"
    assert check(tmp_path, without, {"dnp_parts": "omitted"})[0]["verdict"] == "pass"
    assert ("bom.dnp_missing", ("R3",)) in check(tmp_path, without, {"dnp_parts": "listed"})[1]
    assert ("bom.dnp_listed", ("R3",)) in check(tmp_path, GOOD, {"dnp_parts": "omitted"})[1]


def test_footprint_by_name_only_when_stated(tmp_path):
    short = GOOD.replace("Lib:", "")
    assert check(tmp_path, short)[0]["verdict"] == "fail"
    assert check(tmp_path, short, {"footprint": "name"})[0]["verdict"] == "pass"


@pytest.mark.parametrize("bom", [
    "", "   \n", "Reference\nR1\n", GOOD.encode("utf-16"), GOOD.replace('"1","",""', '"1",""'), GOOD + '"R9","x"\n', GOOD.replace('"RC-100K"', '"RC"x"'),
    GOOD.replace('"DNP",', '"Reference",', 1), GOOD.replace('"Quantity"', '"Count of"'), GOOD.replace('"R1,R2"', '"R2-R1"'),
    GOOD[:-9], "a|b|c\nR1|10k|x\n", GOOD.replace('"1","",""', '"1","maybe",""'), GOOD.replace('"C1",', '"",'), GOOD.split("\n")[0] + "\n",
    GOOD.replace("\n", "\r"),
], ids=range(16))
def test_unreadable_boms_never_pass(tmp_path, bom):
    assert check(tmp_path, bom)[0]["verdict"] in ("not_verified", "indeterminate", "fail")


def test_unreadable_is_not_called_a_difference(tmp_path):
    assert check(tmp_path, GOOD.replace('"1","",""', '"1",""'))[0]["verdict"] == "not_verified"
    assert check(tmp_path, GOOD.replace('"1","",""', '"1","maybe",""'))[0]["verdict"] == "indeterminate"


def test_columns_can_be_named(tmp_path):
    odd = GOOD.replace('"Value"', '"Wert"')
    assert "no value column" in check(tmp_path, odd)[0]["reason"]
    assert check(tmp_path, odd, {"columns": {"value": "Wert"}})[0]["verdict"] == "pass"
    assert check(tmp_path, GOOD, {"columns": {"value": "Wert"}})[0]["verdict"] == "not_verified"


def test_compare_limits_are_caveats(tmp_path):
    r, _, _ = check(tmp_path, GOOD.replace('"2"', '"5"'), params={"compare": ["value", "footprint"]})
    assert r["verdict"] == "pass" and any("not compared" in c and "quantity" in c for c in r["caveats"])


def test_empty_netlist_does_not_pass(tmp_path):
    assert check(tmp_path, GOOD.split("\n")[0] + "\n", net=netlist([]))[0]["verdict"] == "not_verified"


def intent(tmp, parts, bom=GOOD, params=None):
    return one(tmp, "mfg.bom_intent", {"parts": parts} if parts else {}, params, bom=bom, netlist=NET)


def test_stated_identity(tmp_path):
    r, _, _ = intent(tmp_path, {"R1-R2": {"mpn": "RC-10K", "populated": True, "value": "10 k"}, "R3": {"populated": False}})
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 3
    assert any("no part number is stated" in c and "C1" in c for c in r["caveats"])
    assert intent(tmp_path, {"R1": {"mpn": ["ALT", "RC-10K"]}})[0]["verdict"] == "pass"


@pytest.mark.parametrize("parts,kind,items", [
    ({"R1": {"mpn": "RC-12K"}}, "bom_intent.mpn", ("R1",)), ({"C1": {"mpn": "X"}}, "bom_intent.mpn", ("C1",)),
    ({"R1": {"populated": False}}, "bom_intent.populated", ("R1",)), ({"R3": {"populated": True}}, "bom_intent.not_populated", ("R3",)),
    ({"U9": {"mpn": "X"}}, "bom_intent.missing", ("U9",)), ({"C1": {"value": "1uF"}}, "bom_intent.value", ("C1",)),
    ({"C1": {"footprint": "Lib:C_0805"}}, "bom_intent.footprint", ("C1",)),
])
def test_stated_identity_violated(tmp_path, parts, kind, items):
    r, found, _ = intent(tmp_path, parts)
    assert r["verdict"] == "fail" and (kind, items) in found


def test_intent_gaps_are_not_verified(tmp_path):
    assert intent(tmp_path, {})[0]["verdict"] == "not_verified"
    assert intent(tmp_path, {"R1": {"manufacturer": "Y"}})[0]["verdict"] == "not_verified"          # no such column
    assert intent(tmp_path, {"R1": {"mpn": "RC-10K"}}, params={"complete": True})[0]["verdict"] == "not_verified"
    assert intent(tmp_path, {"R1": {"mpn": "RC-10K"}}, params={"parts": ["R2"]})[0]["verdict"] == "not_verified"


@pytest.mark.skipif(not (SENSOR / "fab/bom.csv").exists(), reason="example not present")
def test_sensor_frontend_bom(tmp_path):
    bom, net = (SENSOR / "fab/bom.csv").read_text(), (SENSOR / "sensor_frontend.net").read_text()
    r, found, _ = check(tmp_path, bom, {"dnp_parts": "listed"}, net=net)
    # DESCRIPTION.md section 3: 18 electrical parts (R6 not fitted), H1 H2 FID1 FID2 not in the BOM
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 22 and r["scope"]["dnp"] == ["R6"]
    assert r["scope"]["excluded"] == ["FID1", "FID2", "H1", "H2"] and not found
    for old, new, kind, items in (('"R1,R2,R3"', '"R1,R2"', "bom.missing", ("R3",)), ('"DNP","RC', '"","RC', "bom.dnp_populated", ("R6",)),
                                  ('"22uF"', '"2.2uF"', "bom.value", ("C2",)), ("MCP6001T-I/OT", "MCP6001RT-I/OT", "bom.mpn", ("U1",)),
                                  ('"KEMET"', '"Kemet"', "bom.manufacturer", ("C2",)), ("D_SMA", "D_SMB", "bom.footprint", ("D1",))):
        assert old in bom
        r, found, _ = check(tmp_path, bom.replace(old, new), net=net)
        assert r["verdict"] == "fail" and (kind, items) in found
