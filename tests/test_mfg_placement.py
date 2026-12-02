"""Placement file against the board. Expected coordinates are worked out by hand (comments), not taken from the code."""
import pytest
from test_mfg_common import SENSOR, board, fp, netlist, one, pad

# rotation_zero: footprint states what the tests before B2 took for granted (the assembler's zero rotation is the footprint's);
# without it no rotation is compared (test_mfg_conventions.py).
CONV = {"origin": "drill_origin", "y_axis": "up", "units": "mm", "rotation": "ccw", "point": "anchor", "tolerance": "0.01 mm",
        "bottom": {"mirror_x": False, "rotation": "as_stored"}, "include": {"through_hole": True}, "rotation_zero": "footprint"}
HEAD = "Ref,Val,Package,PosX,PosY,Rot,Side\n"


def pos(tmp, rows, brd, conv=CONV, params=None, kind="mfg.placement_position", head=HEAD, **kw):
    text = rows if isinstance(rows, str) else head + "".join(f"{r},v,X,{x},{y},{a},{s}\n" for r, x, y, a, s in rows)
    return one(tmp, kind, {"placement": conv} if conv is not None else {}, params, placement=text, board=brd, **kw)


# Six parts, anchors at (10, 20) in the board frame of the first; the stated offset is (2, 1) in the footprint frame: 2 to the
# right and 1 DOWN. Turned 90 degrees counter-clockwise, right becomes up and down becomes right: (+1, +2 up). 180: (-2, +1 up).
# 270: right becomes down, down becomes left: (-1, -2 up). Seen from the top, a bottom part is flipped in y first: 2 right, 1 UP;
# turned by 90: right becomes up, up becomes left: (-1, +2 up).
TURNS = {"A0": (110, 110, 0, "F"), "A90": (120, 110, 90, "F"), "A180": (130, 110, 180, "F"), "A270": (140, 110, 270, "F"),
         "B0": (110, 120, 0, "B"), "B90": (120, 120, 90, "B")}
BODY = {"A0": (12, 19), "A90": (21, 22), "A180": (28, 21), "A270": (39, 18), "B0": (12, 11), "B90": (19, 12)}
ANCHOR = {"A0": (10, 20), "A90": (20, 20), "A180": (30, 20), "A270": (40, 20), "B0": (10, 10), "B90": (20, 10)}
TURN_BOARD = board(*[fp(r, x, y, a, s, fab=(-1, -1, 5, 3) if s == "F" else (-1, -3, 5, 1), pads=[
    pad("1", 0, 0, side=s), pad("2", 1, 0, side=s)]) for r, (x, y, a, s) in TURNS.items()])
OFFSET = {**CONV, "parts": {",".join(TURNS): {"point": "body_centre", "offset": ["2", "1"], "source": "drawing"}}}


def rows_of(points, f=lambda x, y: (x, y), rot=lambda r: r):
    return [(r, *f(*p), rot(TURNS[r][2]), "top" if TURNS[r][3] == "F" else "bottom") for r, p in points.items()]


def test_offsets_at_every_rotation_and_side(tmp_path):
    r, found, rep = pos(tmp_path, rows_of(BODY), TURN_BOARD, OFFSET)
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 6 and not found
    assert r["limits"] == {"tolerance_mm": 0.01, "rotation_tolerance_deg": 0.1}         # one tolerance of each: as before
    assert rep["engines"][0]["evidence"]["config"]["R"]["placement"]["origin_mm"] == [100.0, 130.0]


@pytest.mark.parametrize("ref", sorted(BODY))
def test_every_single_offset_matters(tmp_path, ref):
    r, found, _ = pos(tmp_path, rows_of({**BODY, ref: ANCHOR[ref]}), TURN_BOARD, OFFSET)
    assert r["verdict"] == "fail" and found == {("placement.position", (ref,))}
    assert "equals the footprint anchor" in r["reason"]


def test_outline_centre_only_when_stated(tmp_path):
    # F.Fab box (-1,-1)..(5,3): centre (2, 1); on the bottom KiCad stores it flipped, (-1,-3)..(5,1): centre (2, -1)
    conv = {**CONV, "point": "body_centre"}
    r, _, _ = pos(tmp_path, rows_of(BODY), TURN_BOARD, conv)
    assert r["verdict"] == "not_verified" and "has not been stated" in r["reason"] and "the F.Fab outline centre (12.0000, 19.0000)" in r["reason"]
    assert pos(tmp_path, rows_of(BODY), TURN_BOARD, {**conv, "derive_from": "fab_outline"})[0]["verdict"] == "pass"
    assert pos(tmp_path, rows_of(BODY), TURN_BOARD, {**conv, "derive_from": "courtyard"})[0]["verdict"] == "indeterminate"


def test_pad_centre(tmp_path):
    # pads at (0,0) and (1,0) of equal size: centre (0.5, 0), turned 90 degrees: (0, 0.5 up)
    b = board(fp("A0", 110, 110, 0, pads=[pad("1", 0, 0), pad("2", 1, 0)]), fp("A90", 120, 110, 90, pads=[pad("1", 0, 0, angle=90), pad("2", 1, 0, angle=90)]))
    rows = [("A0", 10.5, 20, 0, "top"), ("A90", 20, 20.5, 90, "top")]
    assert pos(tmp_path, rows, b, {**CONV, "point": "pad_centre"})[0]["verdict"] == "pass"


@pytest.mark.parametrize("change,f", [
    ({"origin": "page"}, lambda x, y: (x + 100, y - 130)),            # KiCad's default: page origin, y negated
    ({"y_axis": "down"}, lambda x, y: (x, -y)),
    ({"units": "inch"}, lambda x, y: (x / 25.4, y / 25.4)),
    ({"origin": "lower_left"}, lambda x, y: (x, y)),
    ({"origin": ["110", "120"]}, lambda x, y: (x - 10, y - 10)),      # board file (110, 120) is (10, 10) in the frame
])
def test_conventions(tmp_path, change, f):
    conv = {**OFFSET, **change}
    assert pos(tmp_path, rows_of(BODY, f), TURN_BOARD, conv)[0]["verdict"] == "pass"
    if change != {"origin": "lower_left"}:
        r, found, _ = pos(tmp_path, rows_of(BODY, f), TURN_BOARD, OFFSET)
        assert r["verdict"] == "fail" and ("placement.convention", ()) in found


def test_rotation_and_bottom_conventions(tmp_path):
    top = [r for r in TURNS if r[0] == "A"]
    cw = rows_of(BODY, rot=lambda a: (-a) % 360)
    assert pos(tmp_path, cw, TURN_BOARD, {**OFFSET, "rotation": "cw"})[0]["verdict"] == "pass"
    r, found, _ = pos(tmp_path, cw, TURN_BOARD, OFFSET)
    assert {i for k, i in found if k == "placement.rotation"} == {("A90",), ("A270",), ("B90",)} and ("placement.rotation_convention", ()) in found
    flipped = [(r, x if r in top else -x, y, a if r in top else (180 - a) % 360, s) for r, x, y, a, s in rows_of(BODY)]
    assert pos(tmp_path, flipped, TURN_BOARD, {**OFFSET, "bottom": {"mirror_x": True, "rotation": "mirrored"}})[0]["verdict"] == "pass"
    assert pos(tmp_path, flipped, TURN_BOARD, OFFSET)[0]["verdict"] == "fail"
    neg = [(r, x, y, a if r in top else (-a) % 360, s) for r, x, y, a, s in rows_of(BODY)]
    assert pos(tmp_path, neg, TURN_BOARD, {**OFFSET, "bottom": {"mirror_x": False, "rotation": "negated"}})[0]["verdict"] == "pass"


def test_bottom_parts_need_a_stated_convention(tmp_path):
    conv = {k: v for k, v in OFFSET.items() if k != "bottom"}
    r, _, _ = pos(tmp_path, rows_of(BODY), TURN_BOARD, conv)
    assert r["verdict"] == "not_verified" and "bottom" in r["reason"]


@pytest.mark.parametrize("missing", ["origin", "y_axis", "units", "rotation", "tolerance"])
def test_nothing_of_the_convention_is_assumed(tmp_path, missing):
    r, _, _ = pos(tmp_path, rows_of(BODY), TURN_BOARD, {k: v for k, v in OFFSET.items() if k != missing})
    assert r["verdict"] == "not_verified" and missing in r["reason"]


def test_the_point_is_needed_only_where_nothing_states_it(tmp_path):
    """The point may be stated part by part: OFFSET states it for all six parts, so the block need not. Without those rules no
    position is compared (rotations still are: rotation_zero), and the requirement is not verified."""
    assert pos(tmp_path, rows_of(BODY), TURN_BOARD, {k: v for k, v in OFFSET.items() if k != "point"})[0]["verdict"] == "pass"
    r, found, _ = pos(tmp_path, rows_of(BODY), TURN_BOARD, {k: v for k, v in CONV.items() if k != "point"})
    assert r["verdict"] == "not_verified" and r["scope"]["compared"] == 6
    assert found == {("mfg.placement_position.information_missing", (ref,)) for ref in TURNS}
    assert "the point the file gives for this part is not established" in r["reason"]


def test_rotation_offset_is_added(tmp_path):
    b = board(fp("U1", 110, 110, 90))
    conv = {**CONV, "parts": {"U1": {"rotation_offset": "180"}}}
    assert pos(tmp_path, [("U1", 10, 20, 270, "top")], b, conv)[0]["verdict"] == "pass"
    assert pos(tmp_path, [("U1", 10, 20, -90, "top")], b, conv)[0]["verdict"] == "pass"
    r, found, _ = pos(tmp_path, [("U1", 10, 20, 90, "top")], b, conv)
    assert ("placement.rotation", ("U1",)) in found and "quarter-turn" in r["reason"]


@pytest.mark.parametrize("f,text", [
    (lambda x, y: (x * 25.4, y * 25.4), "25.4 times too large"), (lambda x, y: (x / 25.4, y / 25.4), "25.4 times too small"),
    (lambda x, y: (x, -y), "opposite y axis"), (lambda x, y: (-x, y), "mirrored x axis"), (lambda x, y: (y, x), "exchanged x and y"),
    (lambda x, y: (x + 3, y - 1.5), "constant shift of (+3.0000, -1.5000) mm"), (lambda x, y: (x + 100, y - 130), "the page as origin"),
])
def test_whole_file_diagnosis(tmp_path, f, text):
    r, found, rep = pos(tmp_path, rows_of(BODY, f), TURN_BOARD, OFFSET)
    msg = [x["message"] for x in rep["findings"] if x["kind"] == "placement.convention"]
    assert r["verdict"] == "fail" and len(msg) == 1 and text in msg[0] and "all 6 rows" in msg[0]


def test_anchor_file_is_recognised(tmp_path):
    _, _, rep = pos(tmp_path, rows_of(ANCHOR), TURN_BOARD, OFFSET)
    assert any("the footprint anchor as the reference point" in x["message"] for x in rep["findings"] if x["kind"] == "placement.convention")


def test_an_inconsistent_file_is_not_explained_away(tmp_path):
    mixed = rows_of(BODY)
    mixed[0], mixed[2] = ("A0", 13, 19, 0, "top"), ("A180", 28, 25, 180, "top")
    r, found, _ = pos(tmp_path, mixed, TURN_BOARD, OFFSET)
    assert r["verdict"] == "fail" and found == {("placement.position", ("A0",)), ("placement.position", ("A180",))}
    assert "no common cause" in r["reason"]


@pytest.mark.parametrize("delta,verdict", [(0.0, "pass"), (0.0099, "pass"), (0.01, "pass"), (0.0101, "fail")])
def test_tolerance_is_a_distance(tmp_path, delta, verdict):
    assert pos(tmp_path, [("U1", 10 + delta, 20, 0, "top")], board(fp("U1", 110, 110)))[0]["verdict"] == verdict


def test_offset_that_contradicts_the_outline_is_noted_only(tmp_path):
    conv = {**CONV, "parts": {"U1": {"offset": ["1", "0"]}}}
    r, _, _ = pos(tmp_path, [("U1", 11, 20, 0, "top")], board(fp("U1", 110, 110)), conv)
    assert r["verdict"] == "pass" and any("confirm the offset" in c for c in r["caveats"])


B1 = board(fp("U1", 110, 110), fp("U2", 120, 110))


@pytest.mark.parametrize("rows,verdict", [
    ([("U1", 10, 20, 0, "top")], "not_verified"),                                   # U2 has no row
    ([("U1", 10, 20, 0, "top"), ("U2", "", 20, 0, "top")], "indeterminate"),
    ([("U1", 10, 20, 0, "top"), ("U2", "1e9", 20, 0, "top")], "indeterminate"),
    ([("U1", 10, 20, 0, "top"), ("U2", "20in", 20, 0, "top")], "indeterminate"),    # a unit that contradicts the statement
    ([("U1", 10, 20, 0, "top"), ("U2", "nan", 20, 0, "top")], "indeterminate"),
    ([("U1", 10, 20, 0, "top"), ("U2", "20mm", "20mm", 0, "top")], "pass"),
    ([("U1", 10, 20, 0, "top"), ("U2", 20, 20, 0, "top"), ("U7", 1, 1, 0, "top")], "fail"),
    ([], "not_verified"), ("", "not_verified"), (HEAD + '"U1","1,5k "x"",p,10,20,0,top\n', "not_verified"),
    (HEAD + "U1,v,p,10,20,0\n", "not_verified"), ("Ref,X,Y\nU1,10,20\n", "not_verified"), ("\x00", "not_verified"),
], ids=range(13))
def test_incomplete_or_damaged_files(tmp_path, rows, verdict):
    assert pos(tmp_path, rows, B1)[0]["verdict"] == verdict


def test_stated_part_that_does_not_exist(tmp_path):
    r, found, _ = pos(tmp_path, [("U1", 10, 20, 0, "top"), ("U2", 20, 20, 0, "top")], B1, {**CONV, "parts": {"J9": {"offset": ["1", "0"]}}})
    assert r["verdict"] == "fail" and ("placement.stated_part_absent", ("J9",)) in found


def test_named_origin_must_exist(tmp_path):
    b = board(fp("U1", 110, 110), aux="")
    assert pos(tmp_path, [("U1", 10, 20, 0, "top")], b)[0]["verdict"] == "not_verified"
    assert pos(tmp_path, [("U1", 10, 20, 0, "top")], b, {**CONV, "origin": "lower_left"})[0]["verdict"] == "pass"
    b = board(fp("U1", 110, 110), outline="")
    assert pos(tmp_path, [("U1", 10, 20, 0, "top")], b, {**CONV, "origin": "lower_left"})[0]["verdict"] == "not_verified"


# ---- rows

ROW_BOARD = board(fp("U1", 110, 110), fp("J1", 120, 110, attr="through_hole"), fp("R1", 125, 110, attr="smd dnp"),
                  fp("F1", 130, 110, attr="smd exclude_from_bom"), fp("H1", 135, 110, attr="exclude_from_pos_files exclude_from_bom"),
                  fp("U2", 140, 110, side="B"))
ROW_NET = netlist([("U1", "v", "l:f", {}, []), ("J1", "v", "l:f", {}, []), ("R1", "v", "l:f", {}, ["dnp"]), ("F1", "v", "l:f", {}, ["exclude_from_bom"]),
                   ("H1", "v", "l:f", {}, ["exclude_from_bom", "exclude_from_pos_files"]), ("U2", "v", "l:f", {}, [])])
ROWS = [("U1", 1, 1, 0, "top"), ("J1", 1, 1, 0, "top"), ("U2", 1, 1, 0, "bottom")]
INC = {"include": {"through_hole": True, "not_in_bom": False}}


def rows_check(tmp, rows, conv=INC, brd=ROW_BOARD, net=ROW_NET, **kw):
    return pos(tmp, rows, brd, conv, kind="mfg.placement_rows", netlist=net, **kw) if net else pos(tmp, rows, brd, conv, kind="mfg.placement_rows", **kw)


def test_rows_agree(tmp_path):
    r, found, _ = rows_check(tmp_path, ROWS)
    assert r["verdict"] == "pass" and r["scope"]["expected"] == ["J1", "U1", "U2"] and not found
    for a in ("T", "F.Cu", "TOP", "TopLayer"):
        assert rows_check(tmp_path, [(r_, x, y, t, a if s == "top" else "B") for r_, x, y, t, s in ROWS])[0]["verdict"] == "pass"


@pytest.mark.parametrize("rows,kind,items", [
    (ROWS[1:], "placement.missing", ("U1",)), (ROWS[:1] + ROWS[2:], "placement.missing", ("J1",)), (ROWS + ROWS[:1], "placement.duplicate", ("U1",)),
    (ROWS + [("R1", 1, 1, 0, "top")], "placement.unexpected", ("R1",)), (ROWS + [("F1", 1, 1, 0, "top")], "placement.unexpected", ("F1",)),
    (ROWS + [("H1", 1, 1, 0, "top")], "placement.unexpected", ("H1",)), (ROWS + [("X9", 1, 1, 0, "top")], "placement.unknown_reference", ("X9",)),
    (ROWS[:2] + [("U2", 1, 1, 0, "top")], "placement.side", ("U2",)),
])
def test_row_differences(tmp_path, rows, kind, items):
    r, found, _ = rows_check(tmp_path, rows)
    assert r["verdict"] == "fail" and (kind, items) in found


def test_row_rules_are_explicit(tmp_path):
    r, _, _ = rows_check(tmp_path, ROWS, {"include": {"not_in_bom": False}})
    assert r["verdict"] == "not_verified" and "through hole" in r["reason"] and "J1" in r["reason"]
    assert "not in bom" in rows_check(tmp_path, ROWS, {"include": {"through_hole": True}})[0]["reason"]
    smd = [ROWS[0], ROWS[2]]
    assert rows_check(tmp_path, smd, {"include": {"through_hole": False, "not_in_bom": False}})[0]["verdict"] == "pass"
    assert rows_check(tmp_path, ROWS + [("F1", 1, 1, 0, "top")], {"include": {"through_hole": True, "not_in_bom": True}})[0]["verdict"] == "pass"
    assert rows_check(tmp_path, ROWS + [("R1", 1, 1, 0, "top")], {"include": {**INC["include"], "dnp": True}})[0]["verdict"] == "pass"
    assert rows_check(tmp_path, ROWS[:2], {"include": {**INC["include"], "exclude": ["U2*"]}})[0]["verdict"] == "pass"
    assert rows_check(tmp_path, ROWS[:1], {"include": {**INC["include"], "only": ["U1"]}})[0]["verdict"] == "pass"


def test_rows_side_must_be_readable(tmp_path):
    assert rows_check(tmp_path, [(r, x, y, a, "left") for r, x, y, a, _ in ROWS])[0]["verdict"] == "indeterminate"
    text = "Ref,PosX,PosY,Rot\n" + "".join(f"{r},{x},{y},{a}\n" for r, x, y, a, _ in ROWS)
    assert rows_check(tmp_path, text)[0]["verdict"] == "not_verified"
    assert ("placement.side", ("U2",)) in rows_check(tmp_path, text, {**INC, "single_side": "top"})[1]


def test_population_disagreement_between_schematic_and_board(tmp_path):
    net = ROW_NET.replace('(property (name "dnp"))', "")
    assert ("placement.population_disagrees", ("R1",)) in rows_check(tmp_path, ROWS, net=net)[1]
    extra = netlist([(r, "v", "l:f", {}, f) for r, f in (("U1", []), ("J1", []), ("R1", ["dnp"]), ("F1", ["exclude_from_bom"]), ("U2", []), ("U5", []),
                                                         ("H1", ["exclude_from_bom", "exclude_from_pos_files"]))])
    assert ("placement.not_on_board", ("U5",)) in rows_check(tmp_path, ROWS, net=extra)[1]


def test_rows_without_a_netlist_say_so(tmp_path):
    r, _, _ = rows_check(tmp_path, ROWS, net=None)
    assert r["verdict"] == "pass" and any("no netlist" in c for c in r["caveats"])


def test_no_rows_expected_is_not_a_pass(tmp_path):
    assert rows_check(tmp_path, [("H1", 1, 1, 0, "top")], brd=board(fp("H1", 1, 1, attr="exclude_from_pos_files")), net=None)[0]["verdict"] == "fail"
    b = board(fp("R1", 1, 1, attr="smd dnp"))
    assert rows_check(tmp_path, HEAD, brd=b, net=None)[0]["verdict"] == "not_verified"


# ---- the example

# As examples/sensor_frontend/requirements.yaml states it: no zero-rotation convention (DESCRIPTION.md section 5 gives none).
SENSOR_CONV = {"origin": "lower_left", "y_axis": "up", "units": "mm", "rotation": "ccw", "point": "anchor", "tolerance": "0.01",
               "include": {"through_hole": True, "not_in_bom": False},
               "parts": {"J1": {"offset": ["2.54", "-0.30"]}, "J2": {"offset": ["0", "2.54"]}, "J3": {"offset": ["4.86", "2.54"]}}}
SENSOR_ZERO = {**SENSOR_CONV, "rotation_zero": "footprint"}      # what these tests assumed before B2
present = pytest.mark.skipif(not (SENSOR / "fab/assembly_pos.csv").exists(), reason="example not present")


def sensor(tmp, name="assembly_pos.csv", edit=lambda s: s, kind="mfg.placement_position", conv=SENSOR_ZERO):
    return one(tmp, kind, {"placement": conv}, None, placement=edit((SENSOR / "fab" / name).read_text()),
               board=(SENSOR / "sensor_frontend.kicad_pcb").read_text(), netlist=(SENSOR / "sensor_frontend.net").read_text())


@present
def test_sensor_frontend_assembly_file(tmp_path):
    for kind in ("mfg.placement_position", "mfg.placement_rows"):
        r, found, _ = sensor(tmp_path, kind=kind)
        assert r["verdict"] == "pass" and r["scope"]["compared"] == 17 and not found


@present
def test_sensor_frontend_as_its_intent_states_it(tmp_path):
    """The example's own intent states no zero rotation. Every position is compared and agrees; no rotation is compared, so the
    position requirement (M-POS) is not verified, where it passed on an assumed offset of 0 before. The rows check is unaffected."""
    refs = {x.split(",")[0].strip('"') for x in (SENSOR / "fab/assembly_pos.csv").read_text().splitlines()[1:] if x}
    assert len(refs) == 17
    r, found, _ = sensor(tmp_path, conv=SENSOR_CONV)
    assert r["verdict"] == "not_verified" and r["scope"]["compared"] == 17
    assert found == {("mfg.placement_position.information_missing", (ref,)) for ref in refs}
    assert "zero rotation is not established" in r["reason"] and "(and 16 more)" in r["reason"]
    rows = r["scope"]["rows"]
    assert {x["ref"] for x in rows} == refs and all(x["compared"] == ["position"] and x["result"] == "not compared" for x in rows)
    assert all(x["error"]["position_mm"] <= 0.01 and x["convention"]["rotation_status"] == "not established" for x in rows)
    assert sensor(tmp_path, kind="mfg.placement_rows", conv=SENSOR_CONV)[0]["verdict"] == "pass"


@present
def test_sensor_frontend_kicad_export_has_anchors(tmp_path):
    """KiCad's own export gives pin 1 of the through-hole connectors, which is not what the assembler asked for."""
    r, found, rep = sensor(tmp_path, "pos.csv")
    assert r["verdict"] == "fail"
    assert {i for k, i in found if k == "placement.position"} == {("J1",), ("J2",), ("J3",)}
    assert all("footprint anchor" in x["message"] for x in rep["findings"] if x["kind"] == "placement.position")
    r, found, _ = sensor(tmp_path, "pos.csv", kind="mfg.placement_rows")
    assert found == {("placement.unexpected", (x,)) for x in ("FID1", "FID2", "R6")}


@present
@pytest.mark.parametrize("old,new,kind,ref", [
    ("4.9000,18.4600", "4.6000,21.0000", "placement.position", "J1"), ("58.8600,19.4600", "56.7700,19.4600", "placement.position", "J3"),
    ("14.5000,18.7000,180.00", "14.5000,18.7000,0.00", "placement.rotation", "D1"), ("33.6000,19.0000,270", "33.6000,19.0000,90", "placement.rotation", "C2"),
    ("35.0000,8.0000", "35.0000,-8.0000", "placement.position", "U1"),
])
def test_sensor_frontend_row_mutations(tmp_path, old, new, kind, ref):
    assert old in (SENSOR / "fab/assembly_pos.csv").read_text()
    r, found, _ = sensor(tmp_path, edit=lambda s: s.replace(old, new))
    assert r["verdict"] == "fail" and found == {(kind, (ref,))}
    # under the example's own intent a wrong position still fails; a wrong rotation is not judged, and the result is not a pass
    r, found, _ = sensor(tmp_path, edit=lambda s: s.replace(old, new), conv=SENSOR_CONV)
    assert r["verdict"] == ("fail" if kind == "placement.position" else "not_verified")
    assert (kind, (ref,)) in found if kind == "placement.position" else not any(k == "placement.rotation" for k, _ in found)


@present
def test_sensor_frontend_body_centres_as_tabulated(tmp_path):
    """DESCRIPTION.md section 5 tabulates J1 (4.90, 18.46), J2 (14.54, 3.50) and J3 (58.86, 19.46)."""
    rows = {x.split(",")[0]: x.split(",") for x in (SENSOR / "fab/assembly_pos.csv").read_text().replace('"TerminalBlock_Phoenix_MKDS-1,5', '"T').split("\n") if x}
    assert [(float(rows[r][3]), float(rows[r][4])) for r in ("J1", "J2", "J3")] == [(4.90, 18.46), (14.54, 3.50), (58.86, 19.46)]


def test_rows_value_and_package(tmp_path):
    head = HEAD + "".join(f"{r},{{v}},{{p}},{x},{y},{a},{s}\n" for r, x, y, a, s in ROWS)
    for v, p, want in (("v", "X", "pass"), ("v", "lib:X", "pass"), ("10k", "X", "fail"), ("v", "SOT-23", "fail")):
        r, found, _ = rows_check(tmp_path, head.format(v=v, p=p))
        assert r["verdict"] == want, found


@pytest.mark.parametrize("name,cell,want", [("DNP", "", "pass"), ("DNP", "DNP", "indeterminate"), ("Populate", "no", "indeterminate"), ("Feeder", "3", "pass")])
def test_rows_other_columns(tmp_path, name, cell, want):
    text = HEAD.strip() + f",{name}\n" + "".join(f"{r},v,X,{x},{y},{a},{s},{cell}\n" for r, x, y, a, s in ROWS)
    r, _, _ = rows_check(tmp_path, text)
    assert r["verdict"] == want
    if cell == "3":
        assert any("Feeder" in c and "not compared" in c for c in r["caveats"])
