"""Orientation, overhang, board size and keep-out areas. Expected numbers are worked out by hand in the comments."""
import math

import pytest
from test_mfg_common import SENSOR, board, engine_status, fp, one, pad, rect_edges, run

from circuitique.model import LoadError
from circuitique.verify.mfg.board_geometry import build_outline, load_geometry
from circuitique.verify.mfg.geometry import arc3, bbox, circle_points, rotate, shape_distance

# The board is 100..150 x 100..130 (file frame, y down): 50 x 30 mm.


@pytest.mark.parametrize("deg,want", [(0, (2, 1)), (90, (1, -2)), (180, (-2, -1)), (270, (-1, 2)), (-90, (-1, 2)), (360, (2, 1))])
def test_rotation_is_counter_clockwise_on_screen(deg, want):
    assert rotate(2, 1, deg) == want


def test_rotation_by_30_degrees():
    x, y = rotate(2, 0, 30)          # to the right, turned 30 degrees up: (2 cos 30, -2 sin 30)
    assert (x, y) == pytest.approx((math.sqrt(3), -1))


@pytest.mark.parametrize("p,q,d", [
    ([(0, 0)], [(3, 4)], 5), ([(0, 0), (2, 0)], [(1, 1)], 1), ([(0, 0), (2, 0), (2, 2), (0, 2)], [(1, 0.5)], -0.5),
    ([(0, 0), (2, 0), (2, 2), (0, 2)], [(5, 1)], 3), ([(0, 0), (2, 0), (2, 2), (0, 2)], [(1.5, 1.5), (4, 1.5), (4, 4), (1.5, 4)], -0.5),
    ([(0, 0), (2, 0), (2, 2), (0, 2)], [(2, 0), (4, 0), (4, 2), (2, 2)], 0), ([(0, 0), (4, 4)], [(0, 4), (4, 0)], -2 * math.sqrt(2)),
    ([(0, 0), (2, 0), (2, 2), (0, 2)], [(5, 6)], 5),
])
def test_signed_distance(p, q, d):
    assert shape_distance(p, q) == pytest.approx(d, abs=1e-9) and shape_distance(q, p) == pytest.approx(d, abs=1e-9)


def test_arcs_have_exact_extremes():
    assert bbox(circle_points((1, 2), 3)) == pytest.approx((-2, -1, 4, 5), abs=1e-9)
    assert bbox(arc3((0, 1), (1 - math.sqrt(0.5), 1 - math.sqrt(0.5)), (1, 0))) == pytest.approx((0, 0, 1, 1), abs=1e-9)    # a quarter turn
    assert bbox(arc3((-1, 0), (0, -1), (1, 0))) == pytest.approx((-1, -1, 1, 0), abs=1e-9)                                # a half turn, upwards


def test_bodies_follow_rotation_and_side():
    # box (-1,-2)..(5,4) turned 90 degrees ccw: x from y = -2..4, y from -x = -5..1
    g = load_geometry(board(fp("A", 110, 110, 90, fab=(-1, -2, 5, 4))).encode(), "b")
    assert bbox(g.footprints["A"].box_points("Fab")) == (108, 105, 114, 111)


# ---- edge

def edge(tmp, items, bodies=None, params=None, **kw):
    return one(tmp, "mfg.edge", {"bodies": bodies} if bodies else {}, params, board=board(*items, **kw))


def rect(*v, **kw):
    return {"rect": list(v), "source": "drawing", **kw}


@pytest.mark.parametrize("x,y,rot,edge_,amount", [
    (101, 115, 0, "left", 1.0),      # body x -2..4: 99..105
    (148, 115, 0, "right", 2.0),     # 146..152
    (101, 115, 180, "left", 3.0),    # x -4..2: 97..103
    (125, 102, 90, "top", 2.0),      # turned ccw, x -2..4 becomes y -4..2: 98..104
    (125, 102, 270, "top", 0.0),     # y -2..4: 100..106: flush
    (125, 127, 270, "bottom", 1.0),  # 125..131
])
def test_overhang_by_hand(tmp_path, x, y, rot, edge_, amount):
    b = {"J1": rect(-2, -1, 4, 1)}
    r, found, rep = edge(tmp_path, [fp("J1", x, y, rot)], b)
    assert r["verdict"] == ("fail" if amount else "pass") and (("edge.overhang", ("J1", edge_)) in found) == bool(amount)
    if amount:
        assert [m["value"] for m in r["measurements"] if m["name"] == "overhang J1"] == [pytest.approx(amount)]
        allowed = {"J1": {**b["J1"], "max_overhang": {edge_: amount}}}
        r, _, _ = edge(tmp_path, [fp("J1", x, y, rot)], allowed)
        assert r["verdict"] == "pass" and any("support" in c for c in r["caveats"])
        assert edge(tmp_path, [fp("J1", x, y, rot)], {"J1": {**b["J1"], "max_overhang": {edge_: amount - 0.01}}})[0]["verdict"] == "fail"
        other = "right" if edge_ != "right" else "left"
        assert edge(tmp_path, [fp("J1", x, y, rot)], {"J1": {**b["J1"], "max_overhang": {other: 9}}})[0]["verdict"] == "fail"


def test_bottom_side_body_is_mirrored(tmp_path):
    # rect y -1..3 is flipped to -3..1 on the bottom; at y = 102 that is 99..103
    assert edge(tmp_path, [fp("J1", 125, 102, side="F")], {"J1": rect(-1, -1, 1, 3)})[0]["verdict"] == "pass"
    r, found, _ = edge(tmp_path, [fp("J1", 125, 102, side="B")], {"J1": rect(-1, -1, 1, 3)})
    assert r["verdict"] == "fail" and ("edge.overhang", ("J1", "top")) in found


def test_turned_by_45_degrees(tmp_path):
    # a 2 x 2 square turned by 45 degrees reaches sqrt(2) from its centre
    r, _, _ = edge(tmp_path, [fp("J1", 101, 115, 45)], {"J1": rect(-1, -1, 1, 1)})
    assert [m["value"] for m in r["measurements"]] == [pytest.approx(math.sqrt(2) - 1, abs=1e-5)]
    assert edge(tmp_path, [fp("J1", 101.5, 115, 45)], {"J1": rect(-1, -1, 1, 1)})[0]["verdict"] == "pass"


def test_wholly_outside_is_seen(tmp_path):
    """KiCad's DRC reports nothing about a connector that lies outside the board (executed with 10.0.8)."""
    r, found, _ = edge(tmp_path, [fp("J1", 170, 115)], {"J1": rect(-1, -1, 1, 1)})
    assert r["verdict"] == "fail" and [m["value"] for m in r["measurements"]] == [21.0]


def test_derived_bodies(tmp_path):
    items = [fp("J1", 101, 115, fab=(-2, -1, 2, 1)), fp("R1", 120, 115)]
    assert edge(tmp_path, items)[0]["verdict"] == "not_verified"                              # nothing stated
    r, found, _ = edge(tmp_path, items, None, {"others": "fab"})
    assert found == {("edge.overhang", ("J1", "left"))} and any("real part was not consulted" in c for c in r["caveats"])
    assert edge(tmp_path, items[1:] + [fp("U1", 130, 115, fab=None)], None, {"others": "fab"})[0]["verdict"] == "indeterminate"
    r, _, _ = edge(tmp_path, items[1:] + [fp("H1", 130, 115, fab=None, attr="exclude_from_pos_files")], None, {"others": "fab"})
    assert r["verdict"] == "pass" and any("H1" in c for c in r["caveats"])


def test_requirement_naming_an_absent_part(tmp_path):
    r, found, _ = edge(tmp_path, [fp("J1", 120, 115)], None, {"others": "fab", "parts": ["J1", "J9"]})
    assert r["verdict"] == "fail" and found == {("body.absent", ("J9",))}


def test_clearance(tmp_path):
    # body 4 x 2 at x = 103: 101..105, so 1 mm from the left edge
    b = {"J1": rect(-2, -1, 2, 1)}
    assert edge(tmp_path, [fp("J1", 103, 115)], b, {"clearance": "1"})[0]["verdict"] == "pass"
    r, found, _ = edge(tmp_path, [fp("J1", 103, 115)], b, {"clearance": "1.01"})
    assert r["verdict"] == "fail" and found == {("edge.clearance", ("J1",))}


def test_several_bodies_of_one_part(tmp_path):
    two = [rect(-1, -1, 1, 1, name="plastic", max_overhang={"right": 0.5}), rect(-1, -0.2, 5, 0.2, name="pins", max_overhang={"right": 4})]
    assert edge(tmp_path, [fp("J3", 149, 115)], {"J3": two})[0]["verdict"] == "pass"       # 150 and 154: 0 and 4 mm
    r, _, _ = edge(tmp_path, [fp("J3", 149.6, 115)], {"J3": two})                           # 150.6 and 154.6
    assert r["verdict"] == "fail" and "plastic reaches 0.6000" in r["reason"]


def test_stated_part_not_on_board(tmp_path):
    r, found, _ = edge(tmp_path, [fp("R1", 120, 115)], {"J9": rect(-1, -1, 1, 1)})
    assert r["verdict"] == "fail" and ("body.absent", ("J9",)) in found


L_SHAPE = [(100, 100), (150, 100), (150, 130), (120, 130), (120, 115), (100, 115)]


def lines(pts):
    return "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))' for a, b in zip(pts, pts[1:] + pts[:1]))


def test_notches_are_not_hidden_by_the_bounding_box(tmp_path):
    assert edge(tmp_path, [fp("J1", 110, 120)], {"J1": rect(-1, -1, 1, 1)}, outline=lines(L_SHAPE))[0]["verdict"] == "fail"
    # corners all on the board, but the body bridges a slot cut into the edge
    slot = [(100, 100), (120, 100), (120, 110), (122, 110), (122, 100), (150, 100), (150, 130), (100, 130)]
    assert edge(tmp_path, [fp("J1", 121, 105)], {"J1": rect(-3, -1, 3, 1)}, outline=lines(slot))[0]["verdict"] == "fail"
    r, _, _ = edge(tmp_path, [fp("J1", 121, 105)], {"J1": rect(-3, -1, 3, 1, max_overhang={"top": 1})}, outline=lines(slot))
    assert r["verdict"] == "indeterminate"


def test_cutouts(tmp_path):
    hole = rect_edges(100, 100, 150, 130) + '(gr_circle (center 125 115) (end 127 115) (layer "Edge.Cuts"))'
    for x, want in ((125, "fail"), (127.5, "fail"), (135, "pass")):
        assert edge(tmp_path, [fp("J1", x, 115)], {"J1": rect(-1, -1, 1, 1)}, outline=hole)[0]["verdict"] == want
    assert edge(tmp_path, [fp("J1", 125, 115)], {"J1": rect(-5, -5, 5, 5)}, outline=hole)[0]["verdict"] == "fail"
    assert edge(tmp_path, [fp("J1", 125, 115)], {"J1": rect(-1, -1, 1, 1, cutouts="allowed")}, outline=hole)[0]["verdict"] == "pass"


def test_curved_outline_near_the_limit_is_not_decided(tmp_path):
    disc = '(gr_circle (center 125 115) (end 145 115) (layer "Edge.Cuts"))'               # radius 20: right end at x = 145
    for half, want in ((19.9, "pass"), (20.5, "fail"), (20.0005, "indeterminate")):
        assert edge(tmp_path, [fp("J1", 125, 115)], {"J1": rect(0, -0.0001, half, 0.0001)}, outline=disc)[0]["verdict"] == want, half


BAD_OUTLINES = [
    "", lines(L_SHAPE)[: lines(L_SHAPE).rindex("(gr_line")], rect_edges(100, 100, 150, 130) + rect_edges(200, 100, 210, 110),
    rect_edges(100, 100, 150, 130) + '(gr_line (start 100 100) (end 120 120) (layer "Edge.Cuts"))',
    rect_edges(100, 100, 150, 130) + '(gr_text "x" (at 1 1) (layer "Edge.Cuts"))', lines([(100, 100), (150, 130), (150, 100), (100, 130)]),
    '(gr_curve (pts (xy 0 0) (xy 1 1) (xy 2 2) (xy 3 3)) (layer "Edge.Cuts"))',
    '(gr_rect (start 100 100) (end 150 130) (radius 2) (layer "Edge.Cuts"))',
    '(gr_arc (start 1 1) (end 2 2) (angle 90) (layer "Edge.Cuts"))', '(gr_arc (start 1 1) (mid 2 2) (end 3 3) (layer "Edge.Cuts"))',
    rect_edges(100, 100, 150, 130) + rect_edges(110, 110, 120, 120) + rect_edges(112, 112, 114, 114),
]


@pytest.mark.parametrize("outline", BAD_OUTLINES, ids=range(len(BAD_OUTLINES)))
def test_unusable_outlines_decide_nothing(tmp_path, outline):
    sec = {"bodies": {"J1": rect(-1, -1, 1, 1)}, "keepouts": {"a": {"edge": "left", "width": 1}}}
    res, _, _ = run(tmp_path, {"manufacturing": sec, "requirements": [
        {"id": "E", "kind": "mfg.edge"}, {"id": "S", "kind": "mfg.board_size", "width": 50, "height": 30, "tolerance": 100},
        {"id": "K", "kind": "mfg.keepout"}]}, board=board(fp("J1", 120, 115), outline=outline))
    assert {k: v["verdict"] for k, v in res.items()} == {"E": "indeterminate", "S": "indeterminate", "K": "indeterminate"}


@pytest.mark.parametrize("outline", [
    rect_edges(100, 100, 150, 130), '(gr_rect (start 100 100) (end 150 130) (layer "Edge.Cuts"))',
    '(gr_poly (pts (xy 100 100) (xy 150 100) (xy 150 130) (xy 100 130)) (layer "Edge.Cuts"))',
    lines([(100, 100), (150, 100), (150, 130), (100, 130)]).replace("(start 150 100) (end 150 130)", "(start 150 130) (end 150 100)"),
    rect_edges(100, 100, 150, 130).replace("(end 150 100)", "(end 150.001 100)"),                       # 1 um gap: joined
])
def test_board_size_of_each_outline_form(tmp_path, outline):
    p = {"width": 50, "height": 30, "tolerance": "0.01", "rectangular": True}
    r, _, _ = one(tmp_path, "mfg.board_size", {}, p, board=board(outline=outline))
    assert r["verdict"] == "pass", r["reason"]
    assert [round(m["value"], 2) for m in r["measurements"]] == [50, 30]


def test_board_size_differences(tmp_path):
    def size(outline, **p):
        return one(tmp_path, "mfg.board_size", {}, {"width": 50, "height": 30, "tolerance": "0.1", **p}, board=board(outline=outline))
    assert ("board_size", ("width",)) in size(rect_edges(100, 100, 155, 130))[1]
    assert ("board_size", ("height",)) in size(rect_edges(100, 100, 150, 129.8))[1]
    assert size(rect_edges(100, 100, 150.1, 130))[0]["verdict"] == "pass"
    assert ("board_size", ("width",)) in size(rect_edges(100, 100, 150.11, 130))[1]
    assert size(lines(L_SHAPE))[0]["verdict"] == "pass"
    assert ("board_size.shape", ("outline",)) in size(lines(L_SHAPE), rectangular=True)[1]


# ---- orientation: either. Stated 50 x 30 unless said otherwise; the outlines are drawn in the board file.

def size_of(tmp, outline, width=50, height=30, **p):
    return one(tmp, "mfg.board_size", {}, {"width": width, "height": height, "tolerance": "0.1", **p}, board=board(outline=outline))


def test_board_drawn_a_quarter_turn_from_the_stated_size(tmp_path):
    tall = rect_edges(100, 100, 130, 150)          # 30 along x, 50 along y
    r, found, _ = size_of(tmp_path, tall)          # as drawn: 30 against 50, 50 against 30
    assert r["verdict"] == "fail" and found == {("board_size", ("width",)), ("board_size", ("height",))}
    r, found, _ = size_of(tmp_path, tall, orientation="either")
    assert r["verdict"] == "pass" and not found and (r["scope"]["assignment"], r["scope"]["closer"]) == ("exchanged", None)
    assert r["reason"].endswith("; width and height fit exchanged (the board is drawn a quarter turn from the stated orientation)")
    # the stated width is compared with the y extent (50), the height with the x extent (30)
    assert [(m["name"], m["value"]) for m in r["measurements"]] == [("width", 50), ("height", 30)]
    assert ("width and height may be exchanged; this compares the outline's extents, not its shape, and does not cover a board drawn "
            "at another angle") in r["caveats"]


def test_board_as_drawn_under_either_and_as_drawn_stated(tmp_path):
    wide = rect_edges(100, 100, 150, 130)          # 50 x 30, as stated
    r, _, _ = size_of(tmp_path, wide, orientation="either")
    assert r["verdict"] == "pass" and r["scope"]["assignment"] == "as drawn" and r["reason"].endswith("; width and height fit as drawn")
    r, _, _ = size_of(tmp_path, wide, orientation="as_drawn")      # the default, stated: today's result, nothing added
    assert r["verdict"] == "pass" and "assignment" not in r["scope"] and r["reason"] == "2 item(s) compared, no differences"


def test_square_and_nearly_square_boards_fit_both_ways(tmp_path):
    r, _, _ = size_of(tmp_path, rect_edges(100, 100, 140, 140), 40, 40, orientation="either")
    assert r["verdict"] == "pass" and r["scope"]["assignment"] == "both"
    # drawn 40 x 40.05, stated 40.05 x 40: as drawn 0.05 and 0.05 off, exchanged 0 and 0 off; both within 0.1
    r, _, _ = size_of(tmp_path, rect_edges(100, 100, 140, 140.05), 40.05, 40, orientation="either")
    assert r["verdict"] == "pass" and r["scope"]["assignment"] == "both" and r["reason"].endswith("both as drawn and exchanged")


@pytest.mark.parametrize("x2,y2,verdict", [
    (130, 150.1, "pass"),        # exchanged: the y extent 50.1 against the width 50, 0.1 off: the tolerance
    (130, 150.11, "fail"),       # 0.11 off
    (130.1, 150, "pass"),        # the x extent 30.1 against the height 30
    (130.11, 150, "fail"),
])
def test_either_tolerance_boundaries(tmp_path, x2, y2, verdict):
    assert size_of(tmp_path, rect_edges(100, 100, x2, y2), orientation="either")[0]["verdict"] == verdict


def test_wrong_size_fails_under_both_assignments(tmp_path):
    # drawn 30 x 60. As drawn: 30 against 50 and 60 against 30, at most 30 off. Exchanged: 60 against 50 and 30 against 30, at
    # most 10 off: the closer one, and its width is wrong.
    r, found, _ = size_of(tmp_path, rect_edges(100, 100, 130, 160), orientation="either")
    assert r["verdict"] == "fail" and found == {("board_size", ("width",))}
    assert (r["scope"]["assignment"], r["scope"]["closer"]) == (None, "exchanged")
    assert "the board width is 60.0000 mm (its y extent; exchanged is the closer of the two assignments), required 50 +/- 0.1 mm" in r["reason"]
    # drawn 52 x 30: as drawn is the closer (2 off against 22), its width is wrong
    r, found, _ = size_of(tmp_path, rect_edges(100, 100, 152, 130), orientation="either")
    assert r["verdict"] == "fail" and found == {("board_size", ("width",))} and r["scope"]["closer"] == "as drawn"
    assert "the board width is 52.0000 mm (its x extent; as drawn is the closer" in r["reason"]
    assert size_of(tmp_path, rect_edges(100, 100, 130, 160))[0]["verdict"] == "fail"


def test_either_compares_extents_only(tmp_path):
    # the L-shaped outline spans 100..150 x 100..130, 50 x 30: stated as 30 x 50 it fits exchanged; its shape is still no rectangle
    r, _, _ = size_of(tmp_path, lines(L_SHAPE), 30, 50, orientation="either")
    assert r["verdict"] == "pass" and r["scope"]["assignment"] == "exchanged"
    assert "only the extents are compared, not the shape of the outline" in r["caveats"]
    r, found, _ = size_of(tmp_path, lines(L_SHAPE), 30, 50, orientation="either", rectangular=True)
    assert r["verdict"] == "fail" and found == {("board_size.shape", ("outline",))}
    assert size_of(tmp_path, "", orientation="either")[0]["verdict"] == "indeterminate"        # no usable outline: nothing decided


@pytest.mark.parametrize("value", ["rotated", "As_Drawn", "either way", True, ["either"]])
def test_orientation_values_are_checked(tmp_path, value):
    r, _, rep = size_of(tmp_path, rect_edges(100, 100, 150, 130), orientation=value)
    assert r["verdict"] == "not_verified" and engine_status(rep)[0] == "unsupported" and "orientation" in engine_status(rep)[1]


def test_rounded_corner_outline(tmp_path):
    k = 2 * (1 - math.sqrt(0.5))                # middle of a 2 mm corner arc
    out = lines([(102, 100), (150, 100), (150, 130), (100, 130), (100, 102)]).rsplit("(gr_line", 1)[0] + \
        f'(gr_arc (start 100 102) (mid {100 + k} {100 + k}) (end 102 100) (layer "Edge.Cuts"))'
    g = load_geometry(board(outline=out).encode(), "b")
    assert not g.outline.problems and g.outline.curved and g.outline.box == (100, 100, 150, 130)
    # a body whose corner is at the board's bounding-box corner is over the rounded corner: 2 sqrt 2 - 2 from the arc
    r, _, _ = edge(tmp_path, [fp("J1", 101, 101)], {"J1": rect(-1, -1, 1, 1)}, outline=out)
    assert r["verdict"] == "fail" and r["measurements"][0]["value"] == pytest.approx((2 * math.sqrt(2) - 2) / math.sqrt(2), abs=1e-3)


def test_outline_in_a_footprint(tmp_path):
    f = fp("U1", 125, 115, 90, extra='(fp_rect (start -1 -2) (end 1 2) (layer "Edge.Cuts"))')
    g = load_geometry(board(f).encode(), "b")
    assert bbox(g.outline.holes[0]) == pytest.approx((123, 114, 127, 116))


def test_outline_chaining_needs_no_order():
    assert not build_outline([([(0, 0), (1, 0)], False, False), ([(0, 1), (0, 0)], False, False), ([(1, 0), (0, 1)], False, False)]).problems


# ---- orientation

def orient(tmp, items, o, params=None, **sec):
    return one(tmp, "mfg.orientation", {"orientation": o, **sec}, params, board=board(*items))


# pads at (-2, 0) and (2, 0); pad 1 is left of the body at 0 degrees, below it at 90 (left turns down), right at 180, above at 270
@pytest.mark.parametrize("rot,want", [(0, "left"), (90, "down"), (180, "right"), (270, "up"), (45, "down_left")])
def test_pin_direction(tmp_path, rot, want):
    d = fp("D1", 120, 115, rot, pads=[pad("1", -2, 0), pad("2", 2, 0)])
    for direction in ("left", "down", "right", "up", "down_left"):
        r, found, _ = orient(tmp_path, [d], {"D1": {"pin": 1, "direction": direction}})
        near = {"down_left": ("left", "down"), "left": ("down_left",), "down": ("down_left",)}
        if direction == want:
            assert r["verdict"] == "pass"
        elif direction in near.get(want, ()):
            assert r["verdict"] == "indeterminate"       # 45 degrees off: not decided by a four-way direction
        else:
            assert r["verdict"] == "fail" and ("orientation.pin", ("D1",)) in found


def test_bottom_side_directions_are_seen_from_the_top(tmp_path):
    # flipped left-right at rotation 0 KiCad stores rotation 180 with y negated: pad 1 (stored at x = -2) is then on the right
    d = fp("D1", 120, 115, 180, side="B", pads=[pad("1", -2, 0, side="B"), pad("2", 2, 0, side="B")])
    assert orient(tmp_path, [d], {"D1": {"pin": 1, "direction": "right", "side": "bottom"}})[0]["verdict"] == "pass"
    assert ("orientation.side", ("D1",)) in orient(tmp_path, [d], {"D1": {"pin": 1, "direction": "right", "side": "top"}})[1]


def test_orientation_gaps(tmp_path):
    d = fp("D1", 120, 115, pads=[pad("1", -2, 0), pad("2", 2, 0)])
    r, _, _ = orient(tmp_path, [d], {"D1": {"note": "confirm"}})
    assert r["verdict"] == "not_verified" and "no expected direction is stated" in r["reason"]
    assert orient(tmp_path, [d], {})[0]["verdict"] == "not_verified"
    assert orient(tmp_path, [d], {"D1": {"pin": 1, "direction": "left"}}, {"parts": ["D1", "J1"]})[0]["verdict"] == "not_verified"
    assert ("orientation.absent", ("D9",)) in orient(tmp_path, [d], {"D9": {"rotation": 0}})[1]
    assert ("orientation.no_pin", ("D1.A",)) in orient(tmp_path, [d], {"D1": {"pin": "A", "direction": "left"}})[1]
    two = fp("D1", 120, 115, pads=[pad("1", -2, 0), pad("1", 2, 0)])
    assert orient(tmp_path, [two], {"D1": {"pin": 1, "direction": "left"}})[0]["verdict"] == "indeterminate"
    mid = fp("D1", 120, 115, pads=[pad("1", 0, 0)])
    assert orient(tmp_path, [mid], {"D1": {"pin": 1, "direction": "left"}})[0]["verdict"] == "indeterminate"
    bare = fp("D1", 120, 115, fab=None, pads=[pad("1", -2, 0)])
    assert orient(tmp_path, [bare], {"D1": {"pin": 1, "direction": "left"}})[0]["verdict"] == "indeterminate"


def test_orientation_reference_and_rotation(tmp_path):
    # a right-angle header: pads in a column at x = 0, body far to the right
    j = fp("J3", 120, 115, fab=(0, -1, 10, 6), pads=[pad("1", 0, 0), pad("2", 0, 2.5), pad("3", 0, 5)])
    ok = {"pin": 1, "direction": "up", "relative_to": "pads", "body_direction": "right", "rotation": 0}
    assert orient(tmp_path, [j], {"J3": ok})[0]["verdict"] == "pass"
    assert ("orientation.body", ("J3",)) in orient(tmp_path, [j], {"J3": {**ok, "body_direction": "left"}})[1]
    assert ("orientation.rotation", ("J3",)) in orient(tmp_path, [j], {"J3": {"rotation": 180}})[1]
    assert orient(tmp_path, [j], {"J3": {"rotation": 360}})[0]["verdict"] == "pass"


def test_stated_position(tmp_path):
    j = fp("J3", 120, 115)
    at = {"J3": {"at": [20, 15], "at_tolerance": "0.01"}}
    assert orient(tmp_path, [j], at)[0]["verdict"] == "not_verified"                                            # no frame
    frame = {"origin": "lower_left", "y_axis": "up"}
    assert orient(tmp_path, [j], at, board_frame=frame)[0]["verdict"] == "pass"
    assert ("orientation.position", ("J3",)) in orient(tmp_path, [fp("J3", 120.02, 115)], at, board_frame=frame)[1]


# ---- keep-out

def keep(tmp, items, area, sec=None, params=None, **kw):
    return one(tmp, "mfg.keepout", {"keepouts": {"rail": area}, "bodies": {"J1": rect(-2, -1, 2, 1)}, "board_frame": {
        "origin": "lower_left", "y_axis": "up"}, **(sec or {})}, params, board=board(*items, **kw))


@pytest.mark.parametrize("x,y,verdict", [(107, 115, "pass"), (106.99, 115, "fail"), (143, 115, "pass"), (143.01, 115, "pass")])
def test_strip_along_an_edge(tmp_path, x, y, verdict):
    """5 mm from the left edge: the body (4 mm wide) must stay right of x = 105."""
    assert keep(tmp_path, [fp("J1", x, y)], {"edge": "left", "width": 5, "items": ["bodies"]})[0]["verdict"] == verdict


@pytest.mark.parametrize("edge_,x,y", [("right", 143.1, 115), ("top", 125, 105.9), ("bottom", 125, 124.1), ("left", 95, 115)])
def test_strips_on_every_side(tmp_path, edge_, x, y):
    r, found, _ = keep(tmp_path, [fp("J1", x, y)], {"edge": edge_, "width": 5, "items": ["bodies"]})
    assert r["verdict"] == "fail" and found == {("keepout", ("J1", "rail", "bodies"))}


def test_rectangle_in_the_board_frame(tmp_path):
    # (20..30, 0..5) up from the lower edge is file y 125..130
    a = {"rect": [20, 0, 30, 5], "items": ["bodies"]}
    assert keep(tmp_path, [fp("J1", 125, 125)], a)[0]["verdict"] == "fail"
    assert keep(tmp_path, [fp("J1", 125, 124)], a)[0]["verdict"] == "pass"           # touches the border only
    assert keep(tmp_path, [fp("J1", 125, 102)], a)[0]["verdict"] == "pass"
    assert keep(tmp_path, [fp("J1", 125, 125)], a, {"board_frame": None})[0]["verdict"] == "not_verified"
    assert keep(tmp_path, [fp("J1", 125, 125)], {**a, "allow": ["J1"]}, None, None)[0]["verdict"] == "not_verified"   # nothing left to compare


@pytest.mark.parametrize("p,verdict", [
    (pad("1", 0, 0, 1, 1, "circle"), "pass"),                         # 2.5 mm from the line, radius 0.5, distance 2: touches
    (pad("1", 0, 0, 1.02, 1.02, "circle"), "fail"),
    (pad("1", 0, 0, 3, 1, "oval"), "fail"), (pad("1", 0, 0, 1, 3, "oval"), "pass"), (pad("1", 0, 0, 1, 1, "rect", angle=45), "fail"),
    (pad("1", 0, 0, 1, 1, "roundrect", angle=45, extra="(roundrect_rratio 0.5)"), "pass"), (pad("1", 0, 0, 1.4, 1.4, "custom"), "indeterminate"),
    (pad("1", 0, 0, 1, 1, "circle", kind="thru_hole", drill=0.5), "pass"), (pad("1", 0, 0, 1, 1, "circle", kind="np_thru_hole", drill=1.2), "fail"),
])
def test_pads_and_holes_near_a_line(tmp_path, p, verdict):
    """A break line at x = 20 of the board frame with 2 mm on each side; the pad is at x = 22.5."""
    a = {"line": [20, 0, 20, 30], "distance": 2, "items": ["pads", "drills"]}
    assert keep(tmp_path, [fp("J1", 122.5, 115, pads=[p])], a)[0]["verdict"] == verdict


def test_vias_count_as_drills(tmp_path):
    via = '(via (at 102 115) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
    r, found, _ = keep(tmp_path, [fp("J1", 125, 115), via], {"edge": "left", "width": 5})
    assert r["verdict"] == "fail" and found == {("keepout", ("via", "rail", "drills"))}


def test_keepout_needs_bodies_and_areas(tmp_path):
    assert keep(tmp_path, [fp("J1", 125, 115)], {"edge": "left", "width": 5}, {"bodies": None})[0]["verdict"] == "not_verified"
    assert keep(tmp_path, [fp("J1", 125, 115)], {"edge": "left", "width": 5}, None, {"areas": ["other"]})[0]["verdict"] == "not_verified"


@pytest.mark.parametrize("text", [
    board(fp("J1", "x", 1)), board(fp("J1", 1, 1, side="In1")), board(fp("J1", "1e9", 1)), board(fp("J1", "nan", 1)),
    board(fp("J1", 1, 1, pads=['(pad "1" smd rect (at 0 0) (layers "F.Cu"))'])), board(fp("J1", 1, 1), fp("J1", 2, 2)),
])
def test_malformed_geometry_is_an_error(text):
    with pytest.raises(LoadError):
        load_geometry(text.encode(), "b")


# ---- the example

present = pytest.mark.skipif(not (SENSOR / "sensor_frontend.kicad_pcb").exists(), reason="example not present")
S_BODIES = {"J1": rect(-2.54, -5.20, 7.62, 4.60, max_overhang={"left": 0.2}),
            "J3": [rect(1.5, -1.27, 4.04, 6.35, name="plastic", max_overhang={"right": 2.2}),
                   rect(-0.32, -1.27, 10.04, 6.35, name="pins", max_overhang={"right": 8.2})]}
S_ORIENT = {"J1": {"pin": 1, "direction": "up", "rotation": 270, "side": "top", "at": [4.6, 21], "at_tolerance": 0.01},
            "J2": {"pin": 1, "direction": "left", "at": [12, 3.5], "at_tolerance": 0.01},
            "J3": {"pin": 1, "direction": "up", "relative_to": "pads", "body_direction": "right", "at": [54, 22], "at_tolerance": 0.01}}


def sensor(tmp, edit=lambda s: s):
    return run(tmp, {"manufacturing": {"bodies": S_BODIES, "orientation": S_ORIENT, "board_frame": {"origin": "drill_origin", "y_axis": "up"}}, "requirements": [
        {"id": "E", "kind": "mfg.edge", "others": "fab"}, {"id": "O", "kind": "mfg.orientation"},
        {"id": "S", "kind": "mfg.board_size", "width": 56, "height": 32, "tolerance": 0.05, "rectangular": True}]},
        board=edit((SENSOR / "sensor_frontend.kicad_pcb").read_text()))


@present
def test_sensor_frontend_geometry(tmp_path):
    res, found, _ = sensor(tmp_path)
    assert {k: v["verdict"] for k, v in res.items()} == {"E": "pass", "O": "pass", "S": "pass"} and not found
    got = {m["name"]: m["value"] for m in res["E"]["measurements"]}
    # DESCRIPTION.md section 5: plastic 2.04 mm and pins 8.04 mm past the right edge, J1 flush with the left edge
    assert (got["overhang J3 plastic"], got["overhang J3 pins"], got["smallest_edge_clearance"]) == (2.04, 8.04, 0.0)
    assert any("support" in c for c in res["E"]["caveats"])


@present
@pytest.mark.parametrize("old,new,key,want", [
    ("(at 154 110)", "(at 154.2 110)", "E", ("edge.overhang", ("J3", "right"))), ("(at 104.6 111 -90)", "(at 104.3 111 -90)", "E", ("edge.overhang", ("J1", "left"))),
    ("(at 104.6 111 -90)", "(at 104.6 111 90)", "O", ("orientation.rotation", ("J1",))), ("(at 154 110)", "(at 154 110 180)", "O", ("orientation.body", ("J3",))),
    ("(at 112 128.5 90)", "(at 112 128.5 -90)", "O", ("orientation.pin", ("J2",))), ("(end 156 100)", "(end 157 100)", "S", None),
    ("(at 138.6 105 180)", "(at 138.6 99.5 180)", "E", ("edge.overhang", ("D2", "top"))),
])
def test_sensor_frontend_board_mutations(tmp_path, old, new, key, want):
    text = (SENSOR / "sensor_frontend.kicad_pcb").read_text()
    assert text.count(old) == 1
    res, found, _ = sensor(tmp_path, lambda s: s.replace(old, new))
    assert res[key]["verdict"] == ("fail" if want else "indeterminate")
    assert want is None or want in found


# Positions as KiCad 10.0.8 itself plotted them (Gerber and Excellon, drill origin at (100, 132)) for a board on which its own Python
# API had turned and flipped parts of the example: a check on the geometry that does not come from this code.
KICAD_PLOTTED = [
    ("U2", 126, 111, 135, "B", -3.15, 2.3, (29.853732, 20.398959)), ("U2", 126, 111, 135, "B", -3.149999, 0, (28.227386, 18.772614)),
    ("U2", 126, 111, 135, "B", -3.15, -2.3, (26.601041, 17.146268)), ("D1", 114.5, 113.3, 150, "B", -2, 0, (16.232051, 17.7)),
    ("D1", 114.5, 113.3, 150, "B", 2, 0, (12.767949, 19.7)), ("J2", 112, 128.5, 90, "B", 0, -2.54, (9.46, 3.5)),
    ("J1", 104.6, 111, -90, "B", 5.08, 0, (4.6, 15.92)),
]


@pytest.mark.parametrize("ref,x,y,rot,side,px,py,want", KICAD_PLOTTED)
def test_pad_positions_equal_what_kicad_plots(ref, x, y, rot, side, px, py, want):
    g = load_geometry(board(fp(ref, x, y, rot, side, pads=[pad("1", px, py, side=side)])).encode(), "b")
    p = g.footprints[ref].pads[0]
    assert (p.x - 100, 132 - p.y) == pytest.approx(want, abs=2e-6)


@pytest.mark.parametrize("px,py,drill,want", [(-6, 0, "oval 1 3", [(12.304, 11.866), (13.304, 10.134)]),
                                              (-3, 4.7, "oval 3 1", [(16.886, 7.93), (18.618, 8.93)])])
def test_turned_slots_equal_what_kicad_drills(px, py, drill, want):
    g = load_geometry(board(fp("X2", 118, 118, 30, pads=[pad("2", px, py, 3, 3.5, kind="thru_hole", drill=drill, angle=30)])).encode(), "b")
    pts, d = g.footprints["X2"].pads[0].hole()
    assert d == 1 and sorted((x - 100, 132 - y) for x, y in pts) == [pytest.approx(w, abs=6e-4) for w in want]


# ---- parts without a stated body (review finding 17)

def test_edge_with_one_stated_body_does_not_vouch_for_the_others(tmp_path):
    two = [pad("1", -1, 0), pad("2", 1, 0)]
    parts = lambda x: [fp("J1", 110, 115, pads=two), fp("U2", x, 115, pads=two)]          # noqa: E731
    b = {"J1": rect(-2, -1, 4, 1)}
    r, _, _ = edge(tmp_path, parts(130), b)
    assert r["verdict"] == "pass" and any("U2" in c and "only their pads" in c for c in r["caveats"])
    r, found, _ = edge(tmp_path, parts(165), b)                     # 15 mm past the right edge
    assert r["verdict"] == "fail" and ("edge.off_board", ("U2",)) in found
    assert edge(tmp_path, parts(150), b)[0]["verdict"] == "fail"    # one pad at 151
    assert edge(tmp_path, parts(149), b)[0]["verdict"] == "pass"    # the outer pad's centre is on the edge: castellated
    r, _, _ = edge(tmp_path, parts(165), b, {"parts": ["J1"]})
    assert r["verdict"] == "pass" and any("only J1" in c for c in r["caveats"])


def test_keepout_names_what_it_does_not_look_at(tmp_path):
    rule = '(zone (layers "F.Cu") (keepout (tracks not_allowed)) (polygon (pts (xy 101 101) (xy 102 101) (xy 102 102))))'
    r, _, _ = one(tmp_path, "mfg.keepout", {"keepouts": {"k": {"edge": "left", "width": 2}}, "bodies": {"J1": rect(-2, -1, 4, 1)}}, {},
                  board=board(fp("J1", 130, 115), fp("U2", 140, 115), rule))
    text = " ".join(r["caveats"])
    assert r["verdict"] == "pass" and "via copper" in text and "filled areas" in text and "U2" in text and "rule area" in text
