"""Placement conventions and tolerances per part, per group and for the project, and the convention file (B1, B2).

Every expected coordinate and angle is worked out by hand in the comments; none is copied from the tool's output.

Board frame of every test: origin at the drill origin, which is (100, 100) of the board file; y up; mm; counter-clockwise. A
board-file point (X, Y) is (X - 100, 100 - Y) in the frame.
"""
import hashlib
from pathlib import Path

import pytest
import yaml
from test_mfg_common import board, engine_status, fp, one, pad

from circuitique.verify.engines.base import Context
from circuitique.verify.engines.manufacturing import ManufacturingEngine
from circuitique.verify.evidence import assess
from circuitique.verify.model import Validity, Verdict
from circuitique.verify.project import load_project

AUX = "(aux_axis_origin 100 100)"
FRAME = {"origin": "drill_origin", "y_axis": "up", "units": "mm", "rotation": "ccw"}
HEAD = "Ref,Val,Package,PosX,PosY,Rot,Side\n"
HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
NEED = "mfg.placement_position.information_missing"


def rows(*items):
    """(ref, x, y, rotation) or (ref, x, y, rotation, side)."""
    return HEAD + "".join(f"{i[0]},v,X,{i[1]},{i[2]},{i[3]},{i[4] if len(i) > 4 else 'top'}\n" for i in items)


def header(ref="J3", x=127, y=113.4, rot=90, pins=2, name=HEADER):
    """A vertical 1xN pin header drawn as KiCad does: pin 1 is the anchor, pin n lies 2.54 (n - 1) below it (y down)."""
    pads = [pad(str(n + 1), 0, round(2.54 * n, 2), w=1.7, h=1.7, shape="rect" if n == 0 else "oval", kind="thru_hole", drill=1.0, angle=rot)
            for n in range(pins)]
    return fp(ref, x, y, rot, attr="through_hole", fab=(-1.27, -1.27, 1.27, round(2.54 * pins - 1.27, 2)), pads=pads, name=name)


def pos(tmp, section, items, *parts, convention=None, params=None):
    """mfg.placement_position on a board of ``parts``. ``convention``: text or data of asm.yaml, written beside the intent."""
    if convention is not None:
        (tmp / "asm.yaml").write_text(convention if isinstance(convention, str) else yaml.safe_dump(convention))
        section = {**section, "convention": "asm.yaml"}
    return one(tmp, "mfg.placement_position", {"placement": section}, params, placement=rows(*items), board=board(*parts, aux=AUX))


def record(r, ref):
    return next(x for x in r["scope"]["rows"] if x["ref"] == ref)


# ---- the J3 pattern: a through-hole header whose assembler counts rotation from another zero than KiCad
#
# J3 is a 1x02 vertical header. KiCad's anchor is pin 1, at board file (127, 113.4), frame (27, -13.4); KiCad's rotation is 90.
# Pin 2 lies 2.54 below pin 1 in the footprint (y down); turned 90 degrees counter-clockwise "down" becomes "right", so pin 2 is
# at file (129.54, 113.4) and the centre of the two pads at file (128.27, 113.4): frame (28.27, -13.4). The assembler's zero
# rotation for this part is KiCad's plus 270: 90 + 270 = 360, that is 0.
DEFECTIVE = ("J3", "27.000", "-13.400", "90")     # the anchor and KiCad's rotation, exported without the assembler's corrections
CORRECTED = ("J3", "28.270", "-13.400", "0")      # the pad centre and the assembler's rotation
J3_BASE = {**FRAME, "point": "anchor", "tolerance": "0.05 mm"}
J3_RULE = {"point": "pad_centre", "rotation_offset": "270", "tolerance": "2.5 mm", "source": "assembler's guide for headers"}


def test_j3_without_a_stated_zero_rotation_is_never_a_pass(tmp_path):
    # Before, an offset of 0 was assumed: the defective row passed (anchor, 90 = 90) and the corrected row failed (0 against 90).
    r, found, _ = pos(tmp_path, J3_BASE, [DEFECTIVE], header())
    assert r["verdict"] == "not_verified" and found == {(NEED, ("J3",))}
    assert r["reason"].startswith(f"J3 ({HEADER}): the assembler's zero rotation is not established; state rotation_offset for the part or "
                                  "a group, a convention-file entry, or rotation_zero: footprint")
    rec = record(r, "J3")
    assert rec["compared"] == ["position"] and rec["result"] == "not compared" and rec["error"]["position_mm"] == 0
    assert rec["expected"]["rotation"] is None and rec["convention"]["rotation_status"] == "not established"
    # stating the point alone leaves the rotation open: the anchor row is 1.27 mm from the pad centre, within 2.5 mm
    r, _, _ = pos(tmp_path, {**J3_BASE, "parts": {"J3": {"point": "pad_centre", "tolerance": "2.5 mm"}}}, [DEFECTIVE], header())
    assert r["verdict"] == "not_verified" and record(r, "J3")["error"]["position_mm"] == pytest.approx(1.27, abs=1e-6)


@pytest.mark.parametrize("where", ["parts", "group", "convention file"])
def test_j3_with_the_stated_convention(tmp_path, where):
    """Pad centre and an offset of 270, stated for the part, for its footprint family, or in an assembler's convention file."""
    conv = None
    if where == "parts":
        section = {**J3_BASE, "parts": {"J3": J3_RULE}}
    elif where == "group":
        section = {**J3_BASE, "groups": [{"match": {"footprint": "Connector_PinHeader_2.54mm:PinHeader_1x*_Vertical"}, **J3_RULE}]}
    else:       # the convention file cannot state the tolerance: that stays with the requirement's author
        section = {**J3_BASE, "parts": {"J3": {"tolerance": "2.5 mm"}}}
        conv = {"circuitique_convention": 1, "name": "assembler X", "groups": [{
            "match": {"footprint": "PinHeader_1x*_Vertical"}, "point": "pad_centre", "rotation_offset": 270, "status": "documented",
            "reference": "assembler X, placement guide, issue 3, 2026-01-15"}]}
    # defective: 90 deg against 0 deg, off by +90; its position, 1.27 mm from the pad centre, is within 2.5 mm
    r, found, _ = pos(tmp_path, section, [DEFECTIVE], header(), convention=conv)
    assert r["verdict"] == "fail" and found == {("placement.rotation", ("J3",))}
    assert "off by +90 deg" in r["reason"] and "quarter-turn" in r["reason"]
    r, found, _ = pos(tmp_path, section, [CORRECTED], header(), convention=conv)
    assert r["verdict"] == "pass" and not found and record(r, "J3")["result"] == "pass"


def test_j3_failure_messages_say_everything_needed(tmp_path):
    rule = {k: v for k, v in J3_RULE.items() if k != "tolerance"}         # 0.05 mm from the block applies
    r, found, rep = pos(tmp_path, {**J3_BASE, "source": "assembly notes", "parts": {"J3": rule}}, [DEFECTIVE], header())
    assert r["verdict"] == "fail" and found == {("placement.position", ("J3",)), ("placement.rotation", ("J3",))}
    msg = {f["kind"]: f["message"] for f in rep["findings"]}
    # (27, -13.4) against (28.27, -13.4): off by (-1.27, 0), 1.27 mm, more than 0.05 mm
    for text in ("J3: the row gives (27.0000, -13.4000) mm, 90 deg; expected (28.2700, -13.4000) mm (centre of the numbered pads, parts J3), 0 deg",
                 "off by (-1.27, +0) mm, 1.27 mm against the tolerance of 0.05 mm (placement block: assembly notes)",
                 "frame: origin drill_origin, y axis up, mm, rotation ccw", "equals the footprint anchor"):
        assert text in msg["placement.position"], text
    for text in ("J3: the row gives 90 deg at (27.0000, -13.4000) mm; expected 0 deg (KiCad 90 deg, zero-rotation offset 270 deg (parts J3))",
                 "off by +90 deg against the tolerance of 0.1 deg (the default; rotation_tolerance is not stated)",
                 "frame: origin drill_origin, y axis up, mm, rotation ccw"):
        assert text in msg["placement.rotation"], text


def test_record_of_a_part(tmp_path):
    conv = {"circuitique_convention": 1, "name": "assembler X", "source": "assembler X placement guide",
            "groups": [{"match": {"footprint": "Connector_PinHeader_2.54mm:*"}, "point": "pad_centre", "rotation_offset": 270,
                        "status": "documented", "reference": "assembler X, placement guide, issue 3, 2026-01-15"}]}
    section = {**J3_BASE, "groups": [{"match": {"parts": "J*"}, "tolerance": "2.5 mm", "source": "assembler X capability sheet"}]}
    # off by (+0.5, +1.0): sqrt(0.25 + 1) = 1.118034 mm, within 2.5 mm; 359.95 deg against 0 deg: -0.05 deg, within 0.1 deg
    r, _, _ = pos(tmp_path, section, [("J3", "28.770", "-12.400", "359.95")], header(), convention=conv)
    assert r["verdict"] == "pass"
    assert record(r, "J3") == {
        "ref": "J3", "footprint": HEADER, "side": "top",
        "expected": {"x": 28.27, "y": -13.4, "rotation": 0.0}, "observed": {"x": 28.77, "y": -12.4, "rotation": 359.95},
        "error": {"position_mm": pytest.approx(1.118034, abs=1e-6), "dx_mm": 0.5, "dy_mm": 1.0, "rotation_deg": pytest.approx(-0.05, abs=1e-6)},
        "tolerance": {"position_mm": 2.5, "rotation_deg": 0.1, "from": "group 1", "source": "assembler X capability sheet",
                      "rotation_from": "default", "rotation_source": ""},
        "indistinct_from_anchor_mm": 1.27,          # the anchor (27, -13.4) is 1.27 mm from the pad centre, within 2.5 mm
        "frame": {"origin": "drill_origin", "y_axis": "up", "units": "mm", "rotation": "ccw"},
        "convention": {"point": "pad_centre", "location": "centre of the numbered pads", "point_from": "convention groups 1",
                       "point_status": "documented", "rotation_offset": 270.0, "rotation_from": "convention groups 1",
                       "rotation_status": "documented", "source": "assembler X placement guide",
                       "reference": "assembler X, placement guide, issue 3, 2026-01-15"},
        "compared": ["position", "rotation"], "result": "pass"}
    assert "placement convention documented in assembler X, placement guide, issue 3, 2026-01-15: J3" in r["caveats"]
    assert r["scope"]["convention"]["sha256"] == hashlib.sha256((tmp_path / "asm.yaml").read_bytes()).hexdigest()


# ---- one intent for surface-mount and through-hole rows

def test_smt_and_through_hole_rows_in_one_intent(tmp_path):
    """Surface-mount parts at their anchors within 0.05 mm, pin headers at their pad centres within 2.5 mm, in one requirement."""
    parts = [fp("U1", 110, 110, 0, name="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", pads=[pad("1", 0, 0)]),
             fp("R1", 115, 112, 90, name="Resistor_SMD:R_0603_1608Metric", pads=[pad("1", 0, 0)]),
             header("J3"), header("J4", 140, 120, 0, pins=3, name="Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical")]
    section = {**FRAME, "point": "anchor", "tolerance": "0.05 mm", "rotation_zero": "footprint", "source": "assembly notes",
               "groups": [{"match": {"footprint": "Connector_PinHeader_2.54mm:*"}, "point": "pad_centre", "tolerance": "2.5 mm",
                           "rotation_offset": "270", "source": "assembler capability sheet"}]}
    # anchors: U1 file (110, 110) -> (10, -10), R1 (115, 112) -> (15, -12). Pad centres: J3 (28.27, -13.4) as above; J4 at
    # (140, 120), rotation 0, pins 0, 2.54 and 5.08 below: centre 2.54 below the anchor, file (140, 122.54) -> (40, -22.54).
    # Rotations: U1 0 + 0 = 0, R1 90 + 0 = 90, J3 90 + 270 = 0 (mod 360), J4 0 + 270 = 270.
    good = [("U1", "10.03", "-10", "0"), ("R1", "15", "-12.04", "90"), ("J3", "29.27", "-13.4", "0"), ("J4", "40", "-20.54", "270")]
    # off by 0.03, 0.04, 1.0 and 2.0 mm: within 0.05, 0.05, 2.5 and 2.5 mm
    r, found, _ = pos(tmp_path, section, good, *parts)
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 4 and not found
    # the largest error, 2.0 mm, is J4's, judged against its own 2.5 mm
    assert [(m["name"], round(m["value"], 6), m["detail"]) for m in r["measurements"]][0] == (
        "largest_position_error", 2.0, "J4, tolerance 2.5 mm (group 1)")
    assert {x["ref"]: (x["tolerance"]["position_mm"], x["tolerance"]["from"], x["convention"]["location"]) for x in r["scope"]["rows"]} == {
        "U1": (0.05, "placement block", "footprint anchor"), "R1": (0.05, "placement block", "footprint anchor"),
        "J3": (2.5, "group 1", "centre of the numbered pads"), "J4": (2.5, "group 1", "centre of the numbered pads")}
    # U1 0.06 mm off fails against 0.05 mm, J4 2.54 mm off against 2.5 mm; J3 2.0 mm off still passes
    bad = [("U1", "10.06", "-10", "0"), good[1], ("J3", "28.27", "-11.4", "0"), ("J4", "40", "-20", "270")]
    r, found, rep = pos(tmp_path, section, bad, *parts)
    assert r["verdict"] == "fail" and {i for k, i in found if k == "placement.position"} == {("U1",), ("J4",)}
    msg = {f["items"][0]: f["message"] for f in rep["findings"] if f["kind"] == "placement.position"}
    assert "0.06 mm against the tolerance of 0.05 mm (placement block: assembly notes)" in msg["U1"]
    assert "2.54 mm against the tolerance of 2.5 mm (group 1: assembler capability sheet)" in msg["J4"]


def test_limits_are_the_tolerances_applied(tmp_path):
    section = {**FRAME, "point": "anchor", "tolerance": "0.05 mm", "rotation_zero": "footprint",
               "groups": [{"match": {"parts": "J*"}, "point": "pad_centre", "rotation_offset": "270", "tolerance": "2.5 mm"}]}
    parts = [fp("U1", 110, 110, 0, pads=[pad("1", 0, 0)]), header()]
    # U1 is judged against 0.05 mm, J3 against 2.5 mm: the largest is reported, with both
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("J3", "29.0", "-13.4", "0")], *parts)
    assert r["verdict"] == "pass" and r["limits"] == {"tolerance_mm": 2.5, "rotation_tolerance_deg": 0.1, "tolerances_mm": [0.05, 2.5]}
    # J3 alone: a pass resting on the group's 2.5 mm shows 2.5 mm, not the block's 0.05 mm
    assert pos(tmp_path, section, [("J3", "29.0", "-13.4", "0")], *parts)[0]["limits"] == {"tolerance_mm": 2.5, "rotation_tolerance_deg": 0.1}
    # rotation tolerances of 1 deg (J3) and 3 deg (the block), and nothing compared: the block's values
    section = {**section, "rotation_tolerance": "3", "parts": {"J3": {"rotation_tolerance": "1"}}}
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("J3", "29.0", "-13.4", "0")], *parts)
    assert r["limits"] == {"tolerance_mm": 2.5, "rotation_tolerance_deg": 3.0, "tolerances_mm": [0.05, 2.5], "rotation_tolerances_deg": [1.0, 3.0]}
    r, _, _ = pos(tmp_path, {**FRAME, "tolerance": "0.05 mm"}, [("U1", "10", "-10", "0")], *parts)       # no point, no zero rotation
    assert r["verdict"] == "not_verified" and r["limits"] == {"tolerance_mm": 0.05, "rotation_tolerance_deg": 0.1}


def test_a_tolerance_that_cannot_tell_the_point_from_the_anchor_is_named(tmp_path):
    """J3's anchor is 1.27 mm from its pad centre (see above): within 2.5 mm, a row at the anchor passes. Said, never judged."""
    at_anchor = ("J3", "27.000", "-13.400", "0")             # KiCad's anchor, with the assembler's rotation
    r, found, _ = pos(tmp_path, {**J3_BASE, "parts": {"J3": J3_RULE}}, [at_anchor], header())
    assert r["verdict"] == "pass" and not found and record(r, "J3")["indistinct_from_anchor_mm"] == 1.27
    assert ("J3: the footprint anchor lies 1.27 mm from the stated point, within the 2.5 mm tolerance, so a row at the anchor would pass"
            in r["caveats"])
    # with 1 mm the two are told apart: the same row fails, and nothing more is said
    r, found, _ = pos(tmp_path, {**J3_BASE, "parts": {"J3": {**J3_RULE, "tolerance": "1 mm"}}}, [at_anchor], header())
    assert r["verdict"] == "fail" and found == {("placement.position", ("J3",))} and record(r, "J3")["indistinct_from_anchor_mm"] is None
    assert not any("would pass" in c for c in r["caveats"])
    # two headers, one caveat; J5 at file (140, 120), turned 90 like J3: pad centre 1.27 to the right of its anchor (40, -20)
    section = {**J3_BASE, "groups": [{"match": {"parts": "J*"}, **J3_RULE}]}
    r, _, _ = pos(tmp_path, section, [CORRECTED, ("J5", "41.27", "-20", "0")], header(), header("J5", 140, 120))
    assert r["verdict"] == "pass" and [c for c in r["caveats"] if "would pass" in c] == [
        "J3: the footprint anchor lies 1.27 mm from the stated point, within the 2.5 mm tolerance; J5: the footprint anchor lies 1.27 mm "
        "from the stated point, within the 2.5 mm tolerance, so a row at the anchor would pass"]
    # the anchor itself as the point, or a stated point that is the anchor (U1's F.Fab box (-1, -0.5)..(1, 0.5) is centred on it)
    section = {**FRAME, "point": "body_centre", "derive_from": "fab_outline", "tolerance": "0.05", "rotation_zero": "footprint",
               "parts": {"U2": {"point": "anchor"}}}
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0")], *TWO)
    assert r["verdict"] == "pass" and not any("would pass" in c for c in r["caveats"])
    assert [x["indistinct_from_anchor_mm"] for x in r["scope"]["rows"]] == [None, None]


# ---- the point is stated where it is known; nothing gives it to the rest

# U1 (SOIC) at file (110, 110), rotation 0: anchor (10, -10), 0 + 0 = 0 deg. R1 (0603) at (115, 112), rotation 90: anchor
# (15, -12), 90 + 0 = 90 deg. J3 as above: pad centre (28.27, -13.4), 90 + 270 = 0 deg. C1 (0603 capacitor) at (120, 115),
# rotation 0: anchor (20, -15).
COVERED = [fp("U1", 110, 110, 0, name="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", pads=[pad("1", 0, 0)]),
           fp("R1", 115, 112, 90, name="Resistor_SMD:R_0603_1608Metric", pads=[pad("1", 0, 0)]), header()]
C1 = fp("C1", 120, 115, 0, name="Capacitor_SMD:C_0603_1608Metric", pads=[pad("1", 0, 0)])
ASSEMBLER = {"circuitique_convention": 1, "name": "assembler X",
             "groups": [{"match": {"footprint": "Package_SO:*"}, "point": "anchor", "rotation_offset": 0, "status": "documented",
                         "reference": "assembler X placement guide, issue 3, 2026-01-15"},
                        {"match": {"footprint": "Resistor_SMD:*"}, "point": "anchor", "rotation_offset": 0, "status": "user"}],
             "parts": {"J3": {"point": "pad_centre", "rotation_offset": 270, "status": "derived", "source": "header drawing"}}}
NO_POINT = {**FRAME, "tolerance": "0.05 mm", "groups": [{"match": {"parts": "J*"}, "tolerance": "2.5 mm"}]}     # no point in the block
ROWS3 = [("U1", "10.02", "-10", "0"), ("R1", "15", "-12.03", "90"), ("J3", "29.0", "-13.4", "0")]      # 0.02, 0.03 and 0.73 mm off


def test_groups_and_parts_give_every_point_without_a_default(tmp_path):
    r, found, _ = pos(tmp_path, NO_POINT, ROWS3, *COVERED, convention=ASSEMBLER)
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 3 and not found
    assert {x["ref"]: x["convention"]["point_from"] for x in r["scope"]["rows"]} == {
        "U1": "convention groups 1", "R1": "convention groups 2", "J3": "convention parts J3"}
    # U1 0.1 mm off (more than 0.05) and J3 31.0 - 28.27 = 2.73 mm off (more than 2.5) fail; R1 still passes
    r, found, _ = pos(tmp_path, NO_POINT, [("U1", "10.1", "-10", "0"), ROWS3[1], ("J3", "31.0", "-13.4", "0")], *COVERED, convention=ASSEMBLER)
    assert r["verdict"] == "fail" and found == {("placement.position", ("U1",)), ("placement.position", ("J3",))}


def test_a_part_no_level_gives_a_point_is_not_compared_in_position(tmp_path):
    # C1 is in no group and has no entry: its position is not compared; its rotation is, where a group states its zero rotation
    section = {**NO_POINT, "groups": [*NO_POINT["groups"], {"match": {"parts": "C*"}, "rotation_offset": "0"}]}
    r, found, _ = pos(tmp_path, section, [*ROWS3, ("C1", "99", "99", "0")], *COVERED, C1, convention=ASSEMBLER)
    assert r["verdict"] == "not_verified" and r["scope"]["compared"] == 4 and found == {(NEED, ("C1",))}
    assert r["reason"] == ("C1 (Capacitor_SMD:C_0603_1608Metric): the point the file gives for this part is not established; state point "
                           "for the part or a group, a convention-file entry, or point in the placement block")
    rec = record(r, "C1")
    assert (rec["compared"], rec["result"], rec["convention"]["point_status"], rec["expected"]["x"]) == (["rotation"], "not compared", "not established", None)
    assert [x["result"] for x in r["scope"]["rows"] if x["ref"] != "C1"] == ["pass", "pass", "pass"]
    # its rotation, 90 against 0, still fails the requirement
    r, found, _ = pos(tmp_path, section, [*ROWS3, ("C1", "99", "99", "90")], *COVERED, C1, convention=ASSEMBLER)
    assert r["verdict"] == "fail" and ("placement.rotation", ("C1",)) in found and "at a position that is not compared" in r["reason"]
    # without the C* group nothing at all is stated for C1: neither is compared, and the three others are
    r, _, rep = pos(tmp_path, NO_POINT, [*ROWS3, ("C1", "20", "-15", "0")], *COVERED, C1, convention=ASSEMBLER)
    assert r["verdict"] == "not_verified" and r["scope"]["compared"] == 3 and record(r, "C1")["compared"] == []
    msgs = [f["message"] for f in rep["findings"] if f["items"] == ["C1"]]
    assert len(msgs) == 2 and "the point the file gives" in msgs[0] and "zero rotation is not established" in msgs[1]
    assert r["reason"].endswith("(and 1 more)")


def test_a_point_in_the_block_still_covers_every_other_part(tmp_path):
    """The placement block's point applies to every part nothing else covers, as before (C1 at its anchor, (20, -15))."""
    section = {**FRAME, "point": "anchor", "tolerance": "0.05 mm", "rotation_zero": "footprint",
               "groups": [{"match": {"parts": "J*"}, "point": "pad_centre", "rotation_offset": "270", "tolerance": "2.5 mm"}]}
    r, found, _ = pos(tmp_path, section, [*ROWS3, ("C1", "20", "-15", "0")], *COVERED, C1)
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 4 and not found
    assert {x["ref"]: x["convention"]["point_from"] for x in r["scope"]["rows"]} == {
        "U1": "placement block", "R1": "placement block", "J3": "group 1", "C1": "placement block"}
    assert pos(tmp_path, section, [*ROWS3, ("C1", "20.06", "-15", "0")], *COVERED, C1)[1] == {("placement.position", ("C1",))}


# ---- precedence

# U1 at board file (110, 110), rotation 0, top. Its candidate points in the frame:
#   the anchor (110, 110)                                         -> (10, -10)
#   pads of 1 x 1 mm at (0, 0) and (2, 0): centre (1, 0)          -> (11, -10)
#   F.Fab (-1, -1)..(5, 3): centre (2, 1), file (112, 111)        -> (12, -11)
#   F.CrtYd (-2, -2)..(8, 2): centre (3, 0), file (113, 110)      -> (13, -10)
#   the stated offset (4, 0), file (114, 110)                     -> (14, -10)
U1 = fp("U1", 110, 110, 0, fab=(-1, -1, 5, 3), pads=[pad("1", 0, 0), pad("2", 2, 0)], extra='(fp_rect (start -2 -2) (end 8 2) (layer "F.CrtYd"))')
LEVEL_POINT = {1: (14, -10), 2: (10, -10), 3: (11, -10), 4: (13, -10), 5: (12, -11), 6: (10, -10)}
LEVEL_ROT = {1: 10, 2: 20, 3: 30, 4: 40, 5: 50, 6: 0}       # U1's KiCad rotation is 0: the expected rotation is the offset
LEVEL_FROM = {1: "parts U1", 2: "group 1", 3: "convention parts U1", 4: "convention groups 1", 5: "convention default", 6: "placement block"}
LEVEL_STATUS = {1: "user", 2: "documented", 3: "user", 4: "derived", 5: "documented", 6: "user"}


def stack(k):
    """Every level from k down states a point and a rotation offset; levels 1, 2 and 6 also tolerances."""
    section = {**FRAME, "tolerance": "0.3", "rotation_tolerance": "3"}
    if k <= 1:
        section["parts"] = {"U1": {"offset": ["4", "0"], "rotation_offset": "10", "tolerance": "0.1", "rotation_tolerance": "1"}}
    if k <= 2:
        section["groups"] = [{"match": {"parts": "U*"}, "point": "anchor", "rotation_offset": "20", "tolerance": "0.2",
                              "rotation_tolerance": "2", "status": "documented", "reference": "guide R2, 2026-01-15"}]
    if k == 6:
        return {**section, "point": "anchor", "rotation_zero": "footprint"}, None
    conv = {"circuitique_convention": 1,
            "default": {"derive_from": "fab_outline", "rotation_offset": 50, "status": "documented", "reference": "guide R5, 2026-02-01"}}
    if k <= 4:
        conv["groups"] = [{"match": {"footprint": "lib:X"}, "derive_from": "courtyard", "rotation_offset": 40, "status": "derived"}]
    if k <= 3:
        conv["parts"] = {"U1": {"point": "pad_centre", "rotation_offset": 30, "status": "user"}}
    return section, conv


@pytest.mark.parametrize("k", range(1, 7))
def test_precedence_level_by_level(tmp_path, k):
    section, conv = stack(k)
    r, found, _ = pos(tmp_path, section, [("U1", *LEVEL_POINT[k], LEVEL_ROT[k])], U1, convention=conv)
    assert r["verdict"] == "pass" and not found
    rec = record(r, "U1")
    tol = {1: (0.1, 1.0, "parts U1"), 2: (0.2, 2.0, "group 1")}.get(k, (0.3, 3.0, "placement block"))     # tolerances: levels 1, 2, 6
    assert (rec["tolerance"]["position_mm"], rec["tolerance"]["rotation_deg"], rec["tolerance"]["from"], rec["tolerance"]["rotation_from"]) == (*tol, tol[2])
    c = rec["convention"]
    assert (c["point_from"], c["rotation_from"], c["point_status"], c["rotation_status"]) == (LEVEL_FROM[k], LEVEL_FROM[k], LEVEL_STATUS[k], LEVEL_STATUS[k])
    assert (rec["expected"]["x"], rec["expected"]["y"], rec["expected"]["rotation"]) == (*LEVEL_POINT[k], LEVEL_ROT[k])
    if k < 6:       # what the next level down says is wrong here: at least 1 mm and 10 deg away
        r, found, _ = pos(tmp_path, section, [("U1", *LEVEL_POINT[k + 1], LEVEL_ROT[k + 1])], U1, convention=conv)
        assert r["verdict"] == "fail" and found == {("placement.position", ("U1",)), ("placement.rotation", ("U1",))}


def test_each_field_from_its_own_level(tmp_path):
    section = {**FRAME, "tolerance": "0.3", "rotation_tolerance": "3", "parts": {"U1": {"rotation_offset": "10"}},
               "groups": [{"match": {"parts": "U1"}, "tolerance": "0.2"}]}
    conv = {"circuitique_convention": 1, "default": {"point": "pad_centre", "status": "derived"}}
    # the pad centre (11, -10) from the convention default; 0 + 10 deg from parts U1; 0.2 mm from group 1; 3 deg from the block
    r, _, _ = pos(tmp_path, section, [("U1", "11.15", "-10", "10")], U1, convention=conv)
    rec = record(r, "U1")
    assert r["verdict"] == "pass" and (rec["convention"]["point_from"], rec["convention"]["point_status"], rec["convention"]["rotation_from"],
                                       rec["convention"]["rotation_status"], rec["tolerance"]["from"], rec["tolerance"]["rotation_from"]) == (
        "convention default", "derived", "parts U1", "user", "group 1", "placement block")
    # 0.25 mm off: within the block's 0.3 mm, not within the group's 0.2 mm
    assert pos(tmp_path, section, [("U1", "11.25", "-10", "10")], U1, convention=conv)[0]["verdict"] == "fail"


def test_body_centre_from_one_level_and_how_to_find_it_from_another(tmp_path):
    section = {**FRAME, "point": "anchor", "derive_from": "fab_outline", "tolerance": "0.05", "rotation_zero": "footprint",
               "parts": {"U1": {"point": "body_centre"}}}
    # the body centre is stated for U1 and found from the F.Fab outline, as the block says: (12, -11)
    r, _, _ = pos(tmp_path, section, [("U1", "12", "-11", "0")], U1)
    assert r["verdict"] == "pass"
    assert record(r, "U1")["convention"]["point_from"] == "parts U1; derive_from fab_outline from placement block"
    # a group that gives its own parts the anchor still says, field by field, how a body centre is found: the courtyard (13, -10)
    section["groups"] = [{"match": {"parts": "U*"}, "point": "anchor", "derive_from": "courtyard"}]
    r, _, _ = pos(tmp_path, section, [("U1", "13", "-10", "0")], U1)
    assert r["verdict"] == "pass" and record(r, "U1")["convention"]["point_from"] == "parts U1; derive_from courtyard from group 1"


# ---- groups

TWO = [fp("U1", 110, 110, 0, name="lib:X"), fp("U2", 120, 110, 0, name="lib:Y")]     # anchors (10, -10) and (20, -10)
AMB = {**FRAME, "point": "anchor", "tolerance": "0.05"}


def groups(*entries, **more):
    return {**AMB, "groups": list(entries), **more}


@pytest.mark.parametrize("match,hit", [
    ({"parts": "U*"}, {"U1", "U2"}), ({"parts": ["U2", "R*"]}, {"U2"}), ({"footprint": "lib:X"}, {"U1"}), ({"footprint": "Y"}, {"U2"}),
    ({"footprint": "lib:*"}, {"U1", "U2"}), ({"parts": "U*", "footprint": "Y"}, {"U2"}), ({"parts": "U1", "footprint": "Y"}, set()),
    ({"parts": "u1"}, set()),           # references are matched with their case
])
def test_group_matching(tmp_path, match, hit):
    r, _, _ = pos(tmp_path, groups({"match": match, "rotation_offset": "90"}, rotation_zero="footprint"),
                  [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0")], *TWO)
    assert {x["ref"] for x in r["scope"]["rows"] if x["convention"]["rotation_from"] == "group 1"} == hit


def test_groups_that_disagree_leave_the_part_uncompared(tmp_path):
    section = groups({"match": {"parts": "U*"}, "rotation_offset": "90"}, {"match": {"footprint": "lib:X"}, "rotation_offset": "180"})
    # U1 is matched by both groups, 90 against 180; U2 by group 1 only: 0 + 90 = 90
    r, found, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "90")], *TWO)
    assert r["verdict"] == "not_verified" and r["scope"]["compared"] == 1 and found == {(NEED, ("U1",))}
    assert ("U1 (lib:X): group 1 (rotation_offset 90 deg) and group 2 (rotation_offset 180 deg) cover it and state rotation_offset "
            "differently, so the part is not compared; state rotation_offset for U1 under manufacturing.placement.parts") in r["reason"]
    rec = record(r, "U1")
    assert rec["result"] == "not compared" and rec["compared"] == [] and rec["clashes"] == [{"field": "rotation_offset", "entries": ["group 1", "group 2"]}]
    # the part that is not compared hides nothing else: a wrong U2 still fails
    assert pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0")], *TWO)[0]["verdict"] == "fail"


@pytest.mark.parametrize("g2", [{"rotation_offset": "90"}, {"rotation_offset": "-270"}])     # the same angle, twice: no contradiction
def test_groups_that_agree(tmp_path, g2):
    section = groups({"match": {"parts": "U*"}, "rotation_offset": "90"}, {"match": {"footprint": "lib:X"}, **g2})
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "90"), ("U2", "20", "-10", "90")], *TWO)
    assert r["verdict"] == "pass" and record(r, "U1")["convention"]["rotation_from"] == "group 1"


def test_a_part_rule_settles_what_groups_contradict(tmp_path):
    section = groups({"match": {"parts": "U*"}, "rotation_offset": "90"}, {"match": {"footprint": "lib:X"}, "rotation_offset": "180"},
                     parts={"U1": {"rotation_offset": "0"}})
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "90")], *TWO)
    assert r["verdict"] == "pass" and record(r, "U1")["convention"]["rotation_from"] == "parts U1"


@pytest.mark.parametrize("g1,g2,name", [
    ({"point": "anchor"}, {"offset": ["1", "0"]}, "point"),                              # the anchor against a body centre
    ({"derive_from": "fab_outline"}, {"offset": ["1", "0"]}, "offset or derive_from"),   # two body centres, found differently
    ({"tolerance": "0.1"}, {"tolerance": "0.2"}, "tolerance"),
    ({"rotation_tolerance": "1"}, {"rotation_tolerance": "2"}, "rotation_tolerance"),
])
def test_every_field_can_clash(tmp_path, g1, g2, name):
    # U2 has group 1 only: its anchor, or its F.Fab centre (0, 0) of the default box (-1, -0.5)..(1, 0.5), is (20, -10)
    section = groups({"match": {"parts": "U*"}, **g1}, {"match": {"footprint": "lib:X"}, **g2}, rotation_zero="footprint")
    r, found, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0")], *TWO)
    assert r["verdict"] == "not_verified" and found == {(NEED, ("U1",))} and f"state {name} differently" in r["reason"]
    assert record(r, "U1")["clashes"] == [{"field": name, "entries": ["group 1", "group 2"]}] and record(r, "U2")["result"] == "pass"


def test_convention_groups_can_clash_too(tmp_path):
    conv = {"circuitique_convention": 1, "groups": [{"match": {"parts": "U*"}, "rotation_offset": 90, "status": "user"},
                                                   {"match": {"footprint": "X"}, "rotation_offset": 180, "status": "user"}]}
    r, _, _ = pos(tmp_path, AMB, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "90")], *TWO, convention=conv)
    assert r["verdict"] == "not_verified"
    assert "convention groups 1 (rotation_offset 90 deg) and convention groups 2 (rotation_offset 180 deg) cover it" in r["reason"]


# ---- boundaries, angles, sides, units

@pytest.mark.parametrize("x,y,rot,verdict", [
    # J3's pad centre (28.27, -13.4) and 0 deg; 2.5 mm and 0.5 deg are stated for it; comparisons allow 1e-6 of numerical noise
    ("30.77", "-13.4", "0", "pass"),             # 28.27 + 2.5: exactly the tolerance
    ("30.7700005", "-13.4", "0", "pass"),        # 2.5000005: within the noise allowance
    ("30.770002", "-13.4", "0", "fail"),         # 2.500002
    ("29.77", "-11.4", "0", "pass"),             # (1.5, 2.0): sqrt(2.25 + 4) = 2.5
    ("29.77", "-11.39", "0", "fail"),            # (1.5, 2.01): sqrt(2.25 + 4.0401) = 2.508
    ("28.27", "-13.4", "0.5", "pass"), ("28.27", "-13.4", "0.500002", "fail"),
    ("28.27", "-13.4", "359.5", "pass"),         # -0.5 deg across 0
    ("28.27", "-13.4", "359.499998", "fail"),    # -0.500002 deg
])
def test_tolerance_boundaries(tmp_path, x, y, rot, verdict):
    section = {**J3_BASE, "parts": {"J3": {**J3_RULE, "rotation_tolerance": "0.5"}}}
    assert pos(tmp_path, section, [("J3", x, y, rot)], header())[0]["verdict"] == verdict


@pytest.mark.parametrize("offset,rtol,row,verdict", [
    ("0.1", "0.25", "359.9", "pass"),      # 359.9 against 0.1: -0.2 deg across 0
    ("0.1", "0.1", "359.9", "fail"),
    ("270", "0.1", "-90", "pass"),         # -90 and 270 are one angle
    ("-90", "0.1", "270", "pass"),         # 0 - 90 = -90, that is 270
    ("270", "0.1", "90", "fail"),          # 180 apart
])
def test_angles_wrap_around(tmp_path, offset, rtol, row, verdict):
    r, _, _ = pos(tmp_path, {**AMB, "parts": {"U1": {"rotation_offset": offset, "rotation_tolerance": rtol}}}, [("U1", "10", "-10", row)], TWO[0])
    assert r["verdict"] == verdict
    if verdict == "fail" and offset == "0.1":
        assert "off by -0.2 deg" in r["reason"]


# B1 is on the bottom at board file (120, 110), KiCad rotation a = 30; a group states the zero-rotation offset o = 270. Its anchor
# is at frame (20, -10), with x mirrored (-20, -10). The offset is added after the bottom rule (file_frame) or before it
# (part_frame, the offset turns with the part):
#   as stored:  a + o = 300 either way
#   negated:    file_frame -a + o = -30 + 270 = 240;          part_frame -(a + o) = -300, that is 60
#   mirrored:   file_frame 180 - a + o = 420, that is 60;      part_frame 180 - (a + o) = -120, that is 240
#   negated, read clockwise: file_frame -240, that is 120;     part_frame -60, that is 300
B1 = fp("B1", 120, 110, 30, side="B")


def bottom(rule, order=None, mirror=True, sense="ccw", offset="270"):
    return {**AMB, "rotation": sense, "bottom": {"mirror_x": mirror, "rotation": rule, **({"offset": order} if order else {})},
            "groups": [{"match": {"parts": "B*"}, "rotation_offset": offset}]}


@pytest.mark.parametrize("rule,order,mirror,sense,x,rot", [
    ("as_stored", None, True, "ccw", -20, 300), ("as_stored", "part_frame", True, "ccw", -20, 300), ("as_stored", "file_frame", True, "ccw", -20, 300),
    ("negated", "file_frame", True, "ccw", -20, 240), ("negated", "part_frame", True, "ccw", -20, 60),
    ("mirrored", "file_frame", True, "ccw", -20, 60), ("mirrored", "part_frame", True, "ccw", -20, 240),
    ("mirrored", "file_frame", False, "ccw", 20, 60), ("negated", "file_frame", True, "cw", -20, 120), ("negated", "part_frame", True, "cw", -20, 300),
])
def test_bottom_side_with_a_stated_offset(tmp_path, rule, order, mirror, sense, x, rot):
    section = bottom(rule, order, mirror, sense)
    r, _, _ = pos(tmp_path, section, [("B1", x, "-10", rot, "bottom")], B1)
    assert r["verdict"] == "pass", r["reason"]
    for wrong in {300, 240, 60, 120} - {rot}:         # among them the other order's angle
        r, _, _ = pos(tmp_path, section, [("B1", x, "-10", wrong, "bottom")], B1)
        assert r["verdict"] == "fail" and f"bottom: x {'mirrored' if mirror else 'not mirrored'}, rotation {rule.replace('_', ' ')}" in r["reason"]
    assert pos(tmp_path, section, [("B1", -x, "-10", rot, "bottom")], B1)[0]["verdict"] == "fail"


@pytest.mark.parametrize("rule", ["negated", "mirrored"])
def test_bottom_offset_order_must_be_stated_where_it_matters(tmp_path, rule):
    # 270 deg: the two orders give 240 and 60 (negated) or 60 and 240 (mirrored), half a turn apart; neither row is judged
    for rot in (60, 240):
        r, found, _ = pos(tmp_path, bottom(rule), [("B1", "-20", "-10", rot, "bottom")], B1)
        assert r["verdict"] == "not_verified" and found == {(NEED, ("B1",))}
        assert r["reason"] == ("B1 is on the bottom with a zero-rotation offset of 270 deg; how the offset combines with the bottom rule is "
                               "not stated (manufacturing.placement.bottom.offset: part_frame | file_frame)")
        assert record(r, "B1")["compared"] == ["position"]
    # its position is still compared: (20, -10) is not the mirrored (-20, -10)
    assert pos(tmp_path, bottom(rule), [("B1", "20", "-10", "60", "bottom")], B1)[0]["verdict"] == "fail"


# Offsets of 0 and 180 deg: the orders differ by 2 o, a whole turn, so they agree. With a = 30:
#   o = 0:     negated -30 = 330;                       mirrored 180 - 30 = 150
#   o = 180:   negated -30 + 180 = 150 = -(210) + 360;  mirrored 150 + 180 = 330 = 180 - 210 + 360
#   o = -180:  negated -30 - 180 = -210, that is 150 = -(30 - 180)
@pytest.mark.parametrize("offset,rule,rot", [("0", "negated", 330), ("0", "mirrored", 150), ("180", "negated", 150), ("180", "mirrored", 330),
                                             ("-180", "negated", 150)])
def test_offsets_of_0_and_180_need_no_order(tmp_path, offset, rule, rot):
    for order in (None, "part_frame", "file_frame"):
        r, found, _ = pos(tmp_path, bottom(rule, order, offset=offset), [("B1", "-20", "-10", rot, "bottom")], B1)
        assert r["verdict"] == "pass" and not found, (order, r["reason"])
        assert pos(tmp_path, bottom(rule, order, offset=offset), [("B1", "-20", "-10", (rot + 180) % 360, "bottom")], B1)[0]["verdict"] == "fail"


def test_the_offset_order_is_a_frame_field(tmp_path):
    """It may come from the convention file's frame, like the other bottom fields, but not from both places."""
    conv = {"circuitique_convention": 1, "frame": {"bottom": {"offset": "part_frame"}}}
    section = {**bottom("negated"), "bottom": {"mirror_x": True, "rotation": "negated"}}
    r, _, rep = pos(tmp_path, section, [("B1", "-20", "-10", "60", "bottom")], B1, convention=conv)      # part_frame: 60, as above
    assert r["verdict"] == "pass" and record(r, "B1")["frame"]["bottom"] == {"mirror_x": True, "rotation": "negated", "offset": "part_frame"}
    assert rep["engines"][0]["evidence"]["config"]["R"]["placement"]["frame_from"]["bottom: offset"] == "the convention file asm.yaml"
    section["bottom"]["offset"] = "part_frame"
    r, _, rep = pos(tmp_path, section, [("B1", "-20", "-10", "60", "bottom")], B1, convention=conv)
    assert r["verdict"] == "not_verified" and "bottom: offset is stated here and in the frame of the convention file" in engine_status(rep)[1]
    r, _, rep = pos(tmp_path, {**section, "bottom": {"mirror_x": True, "rotation": "negated", "offset": "sideways"}},
                    [("B1", "-20", "-10", "60", "bottom")], B1)
    assert engine_status(rep)[0] == "unsupported" and "is not one of part_frame, file_frame" in engine_status(rep)[1]


def test_inch_files_with_tolerances_in_mm(tmp_path):
    parts = [fp("U1", 110, 110, 0, pads=[pad("1", 0, 0)]), header()]
    section = {**FRAME, "units": "inch", "point": "anchor", "tolerance": "0.05 mm", "rotation_zero": "footprint",
               "groups": [{"match": {"parts": "J*"}, "point": "pad_centre", "rotation_offset": "270", "tolerance": "2.5 mm"}]}

    def check(du, dj):
        # U1's anchor (10, -10) mm and J3's pad centre (28.27, -13.4) mm, in inches, with x moved by du and dj inches
        return pos(tmp_path, section, [("U1", f"{10 / 25.4 + du:.9f}", f"{-10 / 25.4:.9f}", "0"),
                                       ("J3", f"{28.27 / 25.4 + dj:.9f}", f"{-13.4 / 25.4:.9f}", "0")], *parts)
    # 0.001 in = 0.0254 mm (within 0.05 mm) and 0.09 in = 2.286 mm (within 2.5 mm)
    assert check(0.001, 0.09)[0]["verdict"] == "pass"
    # 0.002 in = 0.0508 mm and 0.1 in = 2.54 mm: both too far
    r, found, _ = check(0.002, 0.1)
    assert r["verdict"] == "fail" and {i for k, i in found if k == "placement.position"} == {("U1",), ("J3",)}


# ---- what an entry must and must not state

def test_an_explicit_rotation_offset_of_0_is_a_statement(tmp_path):
    section = {**AMB, "parts": {"U1": {"rotation_offset": "0"}}}
    # U1: 0 + 0 = 0 is compared and agrees; U2's zero rotation is stated nowhere
    r, found, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0")], *TWO)
    assert r["verdict"] == "not_verified" and found == {(NEED, ("U2",))}
    assert record(r, "U1")["result"] == "pass" and record(r, "U2")["compared"] == ["position"]
    assert pos(tmp_path, section, [("U1", "10", "-10", "90"), ("U2", "20", "-10", "0")], *TWO)[0]["verdict"] == "fail"


def test_rotation_zero_is_the_authors_statement(tmp_path):
    r, _, _ = pos(tmp_path, {**AMB, "rotation_zero": "footprint", "source": "assembly notes, 2026-11"}, [("U1", "10", "-10", "0")], TWO[0])
    c = record(r, "U1")["convention"]
    assert r["verdict"] == "pass"
    assert (c["rotation_offset"], c["rotation_from"], c["rotation_status"], c["source"]) == (0.0, "placement block", "user", "assembly notes, 2026-11")
    assert any(x.startswith("the placement convention of U1 rests on the requirement author's own statement (status user)") for x in r["caveats"])


def test_statuses_are_reported(tmp_path):
    parts = [TWO[0], TWO[1], fp("U3", 130, 110, 0, name="lib:Z")]
    conv = {"circuitique_convention": 1, "groups": [{"match": {"footprint": "lib:X"}, "rotation_offset": 0, "status": "documented",
                                                    "reference": "guide, issue 3, 2026-01-15"}]}
    section = {**FRAME, "tolerance": "0.05", "rotation_zero": "footprint", "parts": {"U2": {"point": "anchor", "status": "derived"}},
               "groups": [{"match": {"parts": "U1"}, "point": "anchor", "status": "documented", "reference": "drawing U1, rev B"}]}
    conv["default"] = {"point": "anchor", "status": "user"}
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("U2", "20", "-10", "0"), ("U3", "30", "-10", "0")], *parts, convention=conv)
    assert r["verdict"] == "pass"
    st = {x["ref"]: (x["convention"]["point_status"], x["convention"]["rotation_status"]) for x in r["scope"]["rows"]}
    assert st == {"U1": ("documented", "documented"), "U2": ("derived", "user"), "U3": ("user", "user")}
    assert {c for c in r["caveats"] if "convention" in c and "compares" not in c} == {
        "the placement convention of U2, U3 rests on the requirement author's own statement (status user), not on a document of the assembler",
        "the placement convention of U2 is derived (status derived), not taken from a document of the assembler",
        "placement convention documented in drawing U1, rev B: U1", "placement convention documented in guide, issue 3, 2026-01-15: U1"}


@pytest.mark.parametrize("rule", [
    {}, {"source": "drawing"}, {"status": "user"}, {"reference": "a document"}, {"status": "documented", "rotation_offset": "0"},
    {"status": "maybe", "rotation_offset": "0"}, {"point": "pad_centre", "offset": ["1", "0"]}, {"derive_from": "courtyard", "offset": ["1", "0"]},
    {"tolerance": "-1"}, {"rotation_tolerance": "1 rad"}, {"rotation_offset": "x"}, {"match": {"parts": "U1"}, "rotation_offset": "0"},
])
def test_part_rules_that_say_nothing_or_contradict_themselves(tmp_path, rule):
    r, _, rep = pos(tmp_path, {**AMB, "parts": {"U1": rule}}, [("U1", "10", "-10", "0")], TWO[0])
    assert r["verdict"] == "not_verified" and engine_status(rep)[0] == "unsupported"


@pytest.mark.parametrize("change", [
    {"groups": {"match": {"parts": "U*"}, "rotation_offset": "0"}}, {"groups": []}, {"groups": [{"rotation_offset": "0"}]},
    {"groups": [{"match": {}, "rotation_offset": "0"}]}, {"groups": [{"match": {"parts": []}, "rotation_offset": "0"}]},
    {"groups": [{"match": {"ref": "U*"}, "rotation_offset": "0"}]}, {"groups": [{"match": {"parts": "U*"}}]},
    {"groups": [{"match": {"parts": "U*"}, "status": "user"}]}, {"groups": [{"match": {"parts": ["U*", "U*"]}, "rotation_offset": "0"}]},
    {"rotation_zero": "yes"}, {"rotation_zero": True}, {"convention": ["asm.yaml"]},
])
def test_malformed_groups_and_keys(tmp_path, change):
    r, _, rep = pos(tmp_path, {**AMB, **change}, [("U1", "10", "-10", "0")], TWO[0])
    assert r["verdict"] == "not_verified" and engine_status(rep)[0] == "unsupported"


# ---- the convention file

GOOD = "groups: [{match: {parts: 'U*'}, rotation_offset: 0, status: user}]\n"
BAD_FILES = [
    ("", "needs 'circuitique_convention: 1'"), ("circuitique_convention: 2\n" + GOOD, "needs 'circuitique_convention: 1'"),
    ("circuitique_convention: 1\n", "states no convention"), ("circuitique_convention: 1\nbogus: 1\n" + GOOD, "unknown key"),
    ("- a\n- b\n", "expected a mapping"), ("circuitique_convention: 1\ngroups: [\n", "invalid YAML"),
    ("circuitique_convention: 1\ndefault: {point: anchor}\n", "missing 'status'"),
    ("circuitique_convention: 1\ndefault: {}\n", "states nothing"),
    ("circuitique_convention: 1\ndefault: {source: x, status: user}\n", "states nothing"),
    ("circuitique_convention: 1\ndefault: {point: anchor, status: documented}\n", "needs a reference"),
    ("circuitique_convention: 1\ndefault: {point: anchor, status: user, tolerance: 0.1}\n", "acceptance limit"),
    ("circuitique_convention: 1\ngroups: [{match: {parts: 'U*'}, rotation_offset: 0, rotation_tolerance: 1, status: user}]\n", "acceptance limit"),
    ("circuitique_convention: 1\ngroups: [{rotation_offset: 0, status: user}]\n", "needs match"),
    ("circuitique_convention: 1\ngroups: {a: 1}\n", "non-empty list"),
    ("circuitique_convention: 1\ndefault: {match: {parts: 'U*'}, point: anchor, status: user}\n", "unknown key"),
    ("circuitique_convention: 1\nparts: {U1: {rotation_offset: 0}}\n", "missing 'status'"),
    ("circuitique_convention: 1\nparts: {U1: {rotation_offset: 0, status: user}, 'U1,U2': {rotation_offset: 0, status: user}}\n", "stated twice"),
    ("circuitique_convention: 1\nframe: {origin: centre}\n", "expected page, drill_origin"),
    ("circuitique_convention: 1\nframe: {tilt: 3}\n", "unknown key"),
    ("circuitique_convention: 1\nframe: {bottom: {mirror_x: perhaps}}\n", "expected true or false"),
    ("circuitique_convention: 1\nname: [a]\n" + GOOD, "expected text"),
]


@pytest.mark.parametrize("text,message", BAD_FILES, ids=range(len(BAD_FILES)))
def test_malformed_convention_files_stop_the_engine(tmp_path, text, message):
    r, _, rep = pos(tmp_path, AMB, [("U1", "10", "-10", "0")], TWO[0], convention=text)
    status, why = engine_status(rep)
    assert r["verdict"] == "not_verified" and status == "unsupported" and "convention" in why and message in why, why


@pytest.mark.parametrize("path,message", [
    ("/etc/asm.yaml", "relative to the intent file"), ("..\\asm.yaml", "relative to the intent file"),
    ("../asm.yaml", "outside the project directory"), ("link.yaml", "outside the project directory"),
    ("missing.yaml", "no such file"), (".", "not a regular file"),
])
def test_where_a_convention_file_may_be(tmp_path, path, message):
    proj = tmp_path / "p"
    proj.mkdir()
    (tmp_path / "asm.yaml").write_text("circuitique_convention: 1\n" + GOOD)         # beside the project directory, not in it
    (proj / "link.yaml").symlink_to(tmp_path / "asm.yaml")
    r, _, rep = one(proj, "mfg.placement_position", {"placement": {**AMB, "convention": path}}, None,
                    placement=rows(("U1", "10", "-10", "0")), board=board(TWO[0], aux=AUX))
    status, why = engine_status(rep)
    assert r["verdict"] == "not_verified" and status == "unsupported" and message in why, why


@pytest.mark.parametrize("block,conv,message", [
    ({"origin": "drill_origin"}, {"frame": {"origin": "page"}}, "origin is stated here and in the frame of the convention file asm.yaml"),
    ({"origin": "drill_origin"}, {"frame": {"origin": "drill_origin"}}, "origin is stated here"),             # even where they agree
    ({"bottom": {"mirror_x": True}}, {"frame": {"bottom": {"mirror_x": True}}}, "bottom: mirror_x is stated here"),
    ({"point": "anchor"}, {"default": {"point": "anchor", "status": "user"}}, "point is stated here and point in the default"),
    ({"point": "anchor"}, {"default": {"offset": [1, 0], "status": "user"}}, "point is stated here and point in the default"),   # a body centre
    ({"derive_from": "fab_outline"}, {"default": {"derive_from": "courtyard", "status": "user"}},
     "derive_from is stated here and offset or derive_from in the default"),
    ({"rotation_zero": "footprint"}, {"default": {"rotation_offset": 0, "status": "user"}}, "rotation_zero is stated here and rotation_offset"),
])
def test_block_and_convention_file_may_not_both_state_a_field(tmp_path, block, conv, message):
    r, _, rep = pos(tmp_path, {**FRAME, "tolerance": "0.05", **block}, [("U1", "10", "-10", "0")], TWO[0],
                    convention={"circuitique_convention": 1, **conv})
    status, why = engine_status(rep)
    assert r["verdict"] == "not_verified" and status == "unsupported" and message in why, why


def test_frame_and_defaults_from_the_convention_file(tmp_path):
    conv = {"circuitique_convention": 1, "name": "assembler X", "frame": {**FRAME, "bottom": {"mirror_x": True}},
            "default": {"point": "anchor", "rotation_offset": 0, "status": "user"}}
    section = {"tolerance": "0.05", "bottom": {"rotation": "as_stored"}}
    # U1 at (10, -10), 0 deg; B1 on the bottom at file (120, 110), 30 deg: x mirrored (-20, -10), 30 + 0 deg as stored
    r, _, rep = pos(tmp_path, section, [("U1", "10", "-10", "0"), ("B1", "-20", "-10", "30", "bottom")], TWO[0], fp("B1", 120, 110, 30, side="B"),
                    convention=conv)
    assert r["verdict"] == "pass", r["reason"]
    cfg = rep["engines"][0]["evidence"]["config"]["R"]["placement"]
    label = "the convention file asm.yaml (assembler X)"
    assert cfg["frame_from"] == {"origin": label, "y_axis": label, "units": label, "rotation": label, "bottom: mirror_x": label,
                                 "bottom: rotation": "placement block"}
    assert record(r, "B1")["convention"]["point_from"] == "convention default"
    # nothing gives the units: the requirement says where they may come from
    del conv["frame"]["units"]
    r, _, _ = pos(tmp_path, section, [("U1", "10", "-10", "0")], TWO[0], convention=conv)
    assert r["verdict"] == "not_verified" and "needs units (the frame may also come from the convention file asm.yaml" in r["reason"]


def test_the_convention_file_is_part_of_the_evidence(tmp_path):
    conv = "circuitique_convention: 1\n" + GOOD
    r, _, rep = pos(tmp_path, AMB, [("U1", "10", "-10", "0")], TWO[0], convention=conv)
    ev = rep["engines"][0]["evidence"]
    assert r["verdict"] == "pass" and ev["extra_inputs"] == {"asm.yaml": hashlib.sha256(conv.encode()).hexdigest()}
    p = load_project(str(tmp_path / "project.yaml"))
    assert assess(p, ev, ev["engine_version"], code=ev["code"]) == (Validity.VALID, [])
    (tmp_path / "asm.yaml").write_text(conv.replace("rotation_offset: 0", "rotation_offset: 90"))
    assert assess(p, ev, ev["engine_version"], code=ev["code"]) == (Validity.STALE, ["asm.yaml changed"])
    (tmp_path / "asm.yaml").unlink()
    assert assess(p, ev, ev["engine_version"], code=ev["code"]) == (Validity.STALE, ["asm.yaml no longer exists"])


def test_coverage_copies_carry_the_convention_file(tmp_path, monkeypatch):
    """A coverage campaign makes every mutant in a copy of the project tree; the convention file has to be in it, and a copy whose
    convention file differs must not reuse the unmutated result."""
    from circuitique.verify.coverage import input_key
    from circuitique.verify.mutators import Bench
    monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", str(tmp_path / "no-kicad-cli"))       # nothing here is exported by KiCad
    proj = tmp_path / "proj"
    for d in ("intent", "conventions", "fab"):
        (proj / d).mkdir(parents=True)
    conv = "circuitique_convention: 1\n" + GOOD
    (proj / "conventions" / "asm.yaml").write_text(conv)
    (proj / "intent" / "req.yaml").write_text("circuitique_intent: 1\n" + yaml.safe_dump(
        {"manufacturing": {"placement": {**AMB, "convention": "../conventions/asm.yaml"}},
         "requirements": [{"id": "P", "kind": "mfg.placement_position"}]}))
    (proj / "b.kicad_pcb").write_text(board(TWO[0], aux=AUX))
    (proj / "fab" / "pos.csv").write_text(rows(("U1", "10", "-10", "0")))
    (proj / "project.yaml").write_text("circuitique_project: 1\nname: t\nintent: intent/req.yaml\nartifacts: {board: b.kicad_pcb, placement: fab/pos.csv}\n")
    bench = Bench(load_project(str(proj / "project.yaml")), str(tmp_path / "work"))
    copy = Path(bench.base.root)
    assert (copy / "conventions" / "asm.yaml").read_text() == conv
    res = ManufacturingEngine().run(Context(bench.base.project), bench.base.project.intent.requirements)
    assert res.results[0].verdict is Verdict.PASS
    assert res.extra_inputs == {"conventions/asm.yaml": hashlib.sha256(conv.encode()).hexdigest()}
    key = input_key(bench.base.project, res)
    (copy / "conventions" / "asm.yaml").write_text(conv + "# changed\n")
    assert key is not None and input_key(bench.base.project, res) != key
