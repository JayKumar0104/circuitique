"""What the fabrication files draw, against the board: shapes, tracks, fills, openings, outline, job file, IPC-D-356 positions.

The board is written by hand. In the frame of the files (origin at the lower left corner, y up, mm) it has R1 with 1 x 1 pads at
(9, 20) and (11, 20), J1 with a 1.6 pad and a 1.0 hole at (30, 15), a 0.6/0.3 via at (20, 10), a track from (9, 20) to (9, 10)
to (20, 10), a filled GND triangle (30, 2) (40, 2) (40, 8) on B.Cu, and an outline 50 x 30 with a 4 x 2 cutout at (2, 2)."""
import json
import re

import pytest
from test_mfg_common import SENSOR, board, fp, netlist, pad, rect_edges, run
from test_mfg_fab import ATTRS, DRL, FAB, flash, gerber, xy

from circuitique.verify.mfg.gerber import read_gerber, read_ipc356
from circuitique.verify.mfg.shapes import differs, macro, standard

SMD = [pad("1", -1, 0, net="/Sensor_long_name_A"), pad("2", 1, 0, net="GND")]
TRACKS = ('(segment (start 109 110) (end 109 120) (width 0.3) (layer "F.Cu") (net "/Sensor_long_name_A"))'
          '(segment (start 109 120) (end 120 120) (width 0.3) (layer "F.Cu") (net "/Sensor_long_name_A"))')
ZONE = ('(zone (net "GND") (layer "B.Cu") (filled_polygon (layer "B.Cu") (pts (xy 130 128) (xy 140 128) (xy 140 122))))')
VIA = '(via (at 120 120) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/Sensor_long_name_A"))'
TENT = "(aux_axis_origin 100 130) (pad_to_mask_clearance 0.1) (tenting (front yes) (back yes))"


def make(*items, setup=TENT, smd=SMD, outline=rect_edges(100, 100, 150, 130) + rect_edges(102, 126, 106, 128), general="(general (thickness 1.6))"):
    b = board(fp("R1", 110, 110, pads=smd), fp("J1", 130, 115, attr="through_hole", pads=[pad("1", 0, 0, 1.6, 1.6, "circle", "thru_hole", 1.0, "/Sensor_long_name_A")]),
              VIA, TRACKS, ZONE, *items, outline=outline, aux=setup)
    return b.replace("(layers (0", general + "(layers (0", 1)


PCB = make()
NET = netlist([(r, "v", "l:f", {}, []) for r in ("R1", "J1")], [("/Sensor_long_name_A", [("R1", "1"), ("J1", "1")]), ("GND", [("R1", "2")])])
AP = ("%TA.AperFunction,SMDPad,CuDef*%\n%ADD10R,1.0X1.0*%\n%TD*%\n%TA.AperFunction,ViaPad*%\n%ADD11C,0.6*%\n%TD*%\n%ADD12C,0.1*%\n%ADD13C,1.6*%\n"
      "%ADD14C,0.3*%\n%ADD15R,1.2X1.2*%\n%ADD16C,1.8*%\n")
A, GND = "/Sensor_long_name_A", "GND"
TOP = flash(9, 20, "R1", "1", A) + flash(11, 20, "R1", "2", GND)
BOTH = flash(30, 15, "J1", "1", A, 13) + flash(20, 10, None, "", A, 11)
DRAWS = f"D14*\n%TO.N,{A}*%\n" + xy(9, 20, 2) + xy(9, 10, 1) + xy(20, 10, 1) + "%TD*%\n"
FILL = f"%TO.N,{GND}*%\nG36*\n" + xy(30, 2, 2) + xy(40, 2, 1) + xy(40, 8, 1) + xy(30, 2, 1) + "G37*\n%TD*%\n"
OUT = "D12*\n" + "".join(xy(*p, 2 if i == 0 else 1) for c in (((0, 0), (50, 0), (50, 30), (0, 30), (0, 0)), ((2, 2), (6, 2), (6, 4), (2, 4), (2, 2)))
                         for i, p in enumerate(c))
PTH = DRL[:DRL.index("T1\nX")] + "T1\nX20.0Y10.0\nT2\nX30.0Y15.0\nG05\nM30\n"
NPTH = ("M48\n" + "".join(x + "\n" for x in DRL.split("\n")[1:3]) + "; #@! TF.FileFunction,NonPlated,1,2,NPTH\nFMAT,2\nMETRIC\n%\nG90\nG05\nM30\n")
MASKTOP, MASK = flash(9, 20, code=15) + flash(11, 20, code=15), flash(30, 15, code=16)
JOB = {"Header": {"GenerationSoftware": {"Vendor": "KiCad", "Application": "Pcbnew", "Version": "10.0"}, "CreationDate": "2026-01-01T00:00:00+00:00"},
       "GeneralSpecs": {"ProjectId": {"Name": "p", "GUID": "1-2", "Revision": "rev?"}, "Size": {"X": 50.1, "Y": 30.1}, "LayerNumber": 2, "BoardThickness": 1.6},
       "FilesAttributes": [{"Path": n, "FileFunction": f, "FilePolarity": p} for n, f, p in (
           ("b-F_Cu.gtl", "Copper,L1,Top", "Positive"), ("b-B_Cu.gbl", "Copper,L2,Bot", "Positive"), ("b-F_Mask.gts", "SolderMask,Top", "Negative"),
           ("b-B_Mask.gbs", "SolderMask,Bot", "Negative"), ("b-F_Paste.gtp", "SolderPaste,Top", "Positive"), ("b-Edge_Cuts.gm1", "Profile", "Positive"))],
       "MaterialStackup": [{"Type": "Copper", "Name": "F.Cu"}, {"Type": "Dielectric"}, {"Type": "Copper", "Name": "B.Cu"}]}


def record(code, net, ref, pin, x, y, hole="     ", side="01"):
    return f"{code}{net:<14}   {ref:<6}{'-' if pin else ' '}{pin:<4} {hole:<6}A{side}X{round(x / 0.00254):+07d}Y{round(y / 0.00254):+07d}X0394Y0394R000 S2"


# as KiCad writes them: names over 14 characters behind an alias, the others in upper case; positions in 0.0001 inch
IPC = ["P  JOB   p", "P  UNITS CUST 0", "P  NNAMEM0000 /Sensor_long_name_A", record("327", "M0000", "R1", "1", 9, 20), record("327", "GND", "R1", "2", 11, 20),
       record("317", "M0000", "J1", "1", 30, 15, "D0394P", "00"), record("317", "M0000", "VIA", "", 20, 10, "D0118P", "00"), "999", ""]


def files():
    return {"b-F_Cu.gtl": gerber("Copper,L1,Top", TOP + BOTH + DRAWS, AP), "b-B_Cu.gbl": gerber("Copper,L2,Bot", BOTH + FILL, AP),
            "b-F_Mask.gts": gerber("Soldermask,Top", MASKTOP + MASK, AP, "Negative"), "b-B_Mask.gbs": gerber("Soldermask,Bot", MASK, AP, "Negative"),
            "b-F_Paste.gtp": gerber("Paste,Top", flash(9, 20) + flash(11, 20), AP), "b-Edge_Cuts.gm1": gerber("Profile,NP", OUT, AP, None),
            "b-PTH.drl": PTH, "b-NPTH.drl": NPTH, "b-job.gbrjob": json.dumps(JOB)}


PARAMS = {"layers": ["F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste", "Edge.Cuts"], "drill": ["plated", "nonplated"], "width": 50, "height": 30,
          "tolerance": "0.05", "job_file": "required", "creation_spread": "60 s"}


def fab(tmp, edit=None, brd=PCB, params=PARAMS, ipc="\n".join(IPC), section=FAB, net=NET):
    f = files()
    if edit:
        edit(f)
    res, found, _ = run(tmp, {"manufacturing": section, "requirements": [{"id": "R", "kind": "mfg.fab_files", **params}]}, gerbers=f, board=brd,
                        netlist=net, ipc356=ipc)
    return res["R"], found


def sub(name, old, new, count=1):
    def f(d):
        assert old in d[name], (old, d[name])
        d[name] = d[name].replace(old, new, count)
    return f


def add(name, body):
    return sub(name, "M02*", body + "M02*")


def region(*pts):
    return "G36*\n" + "".join(xy(*p, 2 if i == 0 else 1) for i, p in enumerate([*pts, pts[0]])) + "G37*\n"


ALL = region((-1, -1), (51, -1), (51, 31), (-1, 31))


def job(path, value):
    def f(d):
        o = json.loads(d["b-job.gbrjob"])
        t = o
        for k in path[:-1]:
            t = t[k]
        t[path[-1]] = value
        d["b-job.gbrjob"] = json.dumps(o)
    return f


def test_agreeing_files_pass(tmp_path):
    r, found = fab(tmp_path)
    assert r["verdict"] == "pass" and not found, (r["reason"], found)


@pytest.mark.parametrize("edit,kind", [
    # mask and paste: erased, opened everywhere, shrunk, enlarged, another shape, another place
    (add("b-F_Mask.gts", "%LPC*%\n" + ALL), "fab.erased"),
    (add("b-F_Mask.gts", ALL), "fab.opening_extra"),
    (sub("b-F_Mask.gts", "R,1.2X1.2", "R,0.06X0.06"), "fab.opening_size"),
    (sub("b-F_Mask.gts", "R,1.2X1.2", "R,1.2X1.23"), "fab.opening_size"),
    (sub("b-F_Mask.gts", "C,1.8*", "C,1.8X1.6*"), "fab.opening_size"),
    (add("b-F_Mask.gts", flash(20, 10, code=11)), "fab.via_opening"),
    (add("b-F_Mask.gts", "D14*\n" + xy(9, 20, 2) + xy(11, 20, 1)), "fab.opening_extra"),
    (sub("b-F_Paste.gtp", "R,1.0X1.0", "R,3.0X3.0"), "fab.opening_size"),
    (lambda d: d.update({"b-B_Paste.gbp": gerber("Paste,Bot", flash(9, 20), AP)}), "fab.opening_extra"),
    # copper: macro, ring, unattributed flash, draws, net-tie region, clear polarity
    (sub("b-F_Cu.gtl", "%ADD10R,1.0X1.0*%", "%AMBig*\n1,1,20,0,0*%\n%ADD10Big*%"), "fab.pad_size"),
    (sub("b-F_Cu.gtl", "%ADD10R,1.0X1.0*%", "%AMDot*\n1,1,0.01,0,0*%\n%ADD10Dot*%"), "fab.pad_size"),
    (sub("b-F_Cu.gtl", "%ADD10R,1.0X1.0*%", "%AMFrame*\n21,1,1,1,0,0,0*\n21,0,0.9,0.9,0,0,0*%\n%ADD10Frame*%"), "fab.pad_size"),
    (sub("b-F_Cu.gtl", "%ADD10R,1.0X1.0*%", "%ADD10C,1.0*%"), "fab.pad_size"),
    (add("b-F_Cu.gtl", "%TD*%\n" + flash(10, 20, code=13)), "fab.copper_extra"),
    (add("b-F_Cu.gtl", "D14*\n" + xy(9, 20, 2) + xy(11, 20, 1)), "fab.copper_extra"),
    (add("b-F_Cu.gtl", region((8, 19), (12, 19), (12, 21), (8, 21))), "fab.copper_extra"),
    (add("b-F_Cu.gtl", "%TO.P,R1,1*%\n%TO.N,/A*%\n" + region((8, 19), (12, 19), (12, 21), (8, 21))), "fab.pad_extra"),
    (add("b-F_Cu.gtl", "%LPC*%\n" + region((8, 19), (10, 19), (10, 21), (8, 21))), "fab.erased"),
    (sub("b-F_Cu.gtl", xy(9, 10, 1) + xy(20, 10, 1), xy(9, 10, 1)), "fab.track_missing"),
    (sub("b-F_Cu.gtl", "C,0.3*", "C,0.15*"), "fab.track"),
    (sub("b-F_Cu.gtl", "D14*\n%TO.N,/Sensor_long_name_A*%", "D14*\n%TO.N,GND*%"), "fab.track"),
    (sub("b-F_Cu.gtl", "N,/Sensor_long_name_A*%\n" + xy(20, 10, 3), "N,GND*%\n" + xy(20, 10, 3)), "fab.via_net"),
    (sub("b-B_Cu.gbl", FILL, ""), "fab.fill_missing"),
    (sub("b-B_Cu.gbl", xy(40, 8, 1), xy(40, 8, 1) + xy(35, 4, 1)), "fab.fill"),
    (sub("b-B_Cu.gbl", "N,GND*%\nG36", "N,/Sensor_long_name_A*%\nG36"), "fab.fill"),
    # outline: notch, slit, moved, enlarged and extra cutout
    (sub("b-Edge_Cuts.gm1", xy(50, 30, 1), xy(50, 14, 1) + xy(49, 14, 1) + xy(49, 16, 1) + xy(50, 16, 1) + xy(50, 30, 1)), "fab.outline_shape"),
    (sub("b-Edge_Cuts.gm1", xy(50, 30, 1), xy(50, 14, 1) + xy(40, 14, 1) + xy(40, 14.01, 1) + xy(50, 14.01, 1) + xy(50, 30, 1)), "fab.outline_shape"),
    (lambda d: d.update({"b-Edge_Cuts.gm1": re.sub(r"(X[2-6])000000Y([24])000000", r"\g<1>000000Y\g<2>500000", d["b-Edge_Cuts.gm1"])}), "fab.outline_cutout_shape"),
    (sub("b-Edge_Cuts.gm1", xy(6, 2, 1) + xy(6, 4, 1), xy(16, 2, 1) + xy(16, 4, 1)), "fab.outline_cutout_shape"),
    (add("b-Edge_Cuts.gm1", xy(20, 20, 2) + xy(21, 20, 1) + xy(21, 21, 1) + xy(20, 20, 1)), "fab.outline_cutouts"),
    # job file
    (job(("GeneralSpecs", "LayerNumber"), 8), "fab.job_layers"), (job(("GeneralSpecs", "BoardThickness"), 0.2), "fab.job_thickness"),
    (job(("FilesAttributes", 2, "FilePolarity"), "Positive"), "fab.job_polarity"), (job(("MaterialStackup",), [{"Type": "Copper", "Name": "F.Cu"}]), "fab.job_stackup"),
    (job(("Header", "GenerationSoftware", "Version"), "5.1"), "fab.mixed_set"), (job(("Header", "CreationDate"), "2019-01-01T00:00:00+00:00"), "fab.creation_spread"),
    # drill
    (sub("b-PTH.drl", "PTH,ComponentDrill", "PTH,ViaDrill"), "fab.drill_function"), (sub("b-PTH.drl", "T2C1.000", "T2C1.008"), "fab.drill_diameter"),
])
def test_wrong_files_fail(tmp_path, edit, kind):
    r, found = fab(tmp_path, edit)
    assert r["verdict"] == "fail" and kind in {k for k, _ in found}, (r["reason"], found)


@pytest.mark.parametrize("cmd", ["%SRX2Y1I1J0*%", "%LNx*%", "G71*", "%ASAYBX*%", "%ABD50*%", "G74*"])
def test_uninterpreted_commands_are_undecided_and_neutral_ones_are_nothing(tmp_path, cmd):
    """Finding 18: such a file is not a missing layer. %LN and a G71 that agrees with %MOMM have no effect on the image."""
    r, found = fab(tmp_path, sub("b-F_Cu.gtl", "%LPD*%\n", "%LPD*%\n" + cmd + "\n"))
    assert r["verdict"] == ("pass" if cmd in ("%LNx*%", "G71*") else "indeterminate"), (r["reason"], found)
    assert "fab.layer_missing" not in {k for k, _ in found}


@pytest.mark.parametrize("unit,g", [("IN", "G71*"), ("MM", "G70*")])
def test_a_deprecated_unit_command_that_contradicts_the_unit_is_not_ignored(tmp_path, unit, g):
    r, _ = fab(tmp_path, lambda d: d.update({"b-F_Mask.gts": d["b-F_Mask.gts"].replace("%MOMM*%", f"%MO{unit}*%").replace("%LPD*%", "%LPD*%\n" + g)}))
    assert r["verdict"] != "pass"


def test_an_uninterpreted_drill_file_is_undecided(tmp_path):
    r, found = fab(tmp_path, sub("b-PTH.drl", "FMAT,2", "M72"))
    assert r["verdict"] == "indeterminate", found


# ---- outline without what it needs (finding 16)

OUTLINE = {**PARAMS, "checks": ["outline"]}


def test_outline_without_a_stated_origin_is_not_verified(tmp_path):
    moved = lambda d: d.update({"b-Edge_Cuts.gm1": re.sub(r"(?m)^X(\d+)Y", lambda m: f"X{int(m.group(1)) + 7000000}Y", d["b-Edge_Cuts.gm1"])})   # noqa: E731
    assert fab(tmp_path, moved, params=OUTLINE, section={})[0]["verdict"] == "not_verified"
    assert fab(tmp_path, moved, params=OUTLINE)[0]["verdict"] == "fail"


def test_outline_with_an_unusable_board_outline_is_undecided(tmp_path):
    r, _ = fab(tmp_path, brd=make(outline=rect_edges(100, 100, 150, 130).rsplit("(gr_line", 1)[0]), params=OUTLINE)
    assert r["verdict"] == "indeterminate" and "board's own outline" in r["reason"]


def test_arc_outlines_compare_whatever_their_chords(tmp_path):
    """Right end a half circle of radius 15 around (35, 15): drawn as G03 in the file and as three points on the board."""
    pcb = make(outline='(gr_line (start 100 100) (end 135 100) (layer "Edge.Cuts"))(gr_arc (start 135 100) (mid 150 115) (end 135 130) (layer "Edge.Cuts"))'
               '(gr_line (start 135 130) (end 100 130) (layer "Edge.Cuts"))(gr_line (start 100 130) (end 100 100) (layer "Edge.Cuts"))' + rect_edges(102, 126, 106, 128))
    arc = "D12*\nG75*\n" + xy(35, 0, 2) + "G03*\n" + xy(35, 30, 1, "I0J{}") + "G01*\n" + xy(0, 30, 1) + xy(0, 0, 1) + xy(35, 0, 1) + OUT[OUT.index(xy(2, 2, 2)):]
    for centre, want in (("15000000", "pass"), ("15000100", "pass")):
        r, found = fab(tmp_path, lambda d: d.update({"b-Edge_Cuts.gm1": gerber("Profile,NP", arc.replace("{}", centre), AP, None)}), brd=pcb, params=OUTLINE)
        assert r["verdict"] == want, found
    flat = arc.replace("G03*\n" + xy(35, 30, 1, "I0J{}"), xy(50, 15, 1) + xy(35, 30, 1))
    assert fab(tmp_path, lambda d: d.update({"b-Edge_Cuts.gm1": gerber("Profile,NP", flat, AP, None)}), brd=pcb, params=OUTLINE)[0]["verdict"] == "fail"


# ---- the sizes of openings: margins at board, footprint and pad level

def opening(tmp, w, h, kind, smd, setup=TENT, extra=""):
    name = f"b-F_{kind}.g" + ("ts" if kind == "Mask" else "tp")
    others = {"Mask": ["mask"], "Paste": ["paste"]}[kind]
    body = flash(9, 20, code=20) + flash(11, 20, code=20) + (flash(30, 15, code=21) if kind == "Mask" else "")
    ap = f"%ADD20R,{w}X{h}*%\n%ADD21C,{1.6 + 2 * float(re.search('clearance ([-0-9.]+)', setup).group(1) if kind == 'Mask' and 'clearance' in setup else 0)}*%\n"
    brd = make(setup=setup, smd=smd).replace('(property "Reference" "R1")', '(property "Reference" "R1")' + extra)
    fn = {"Mask": "Soldermask,Top", "Paste": "Paste,Top"}[kind]
    edit = {name: gerber(fn, body, ap, "Negative" if kind == "Mask" else "Positive"), "b-B_Mask.gbs": gerber("Soldermask,Bot", flash(30, 15, code=21), ap, "Negative")}
    return fab(tmp, lambda d: d.update(edit), brd=brd, params={**PARAMS, "checks": others})[0]["verdict"]


def smd(extra, w=1.0, h=1.0):
    return [pad(n, x, 0, w, h, net=net, extra=extra) for n, x, net in (("1", -1, A), ("2", 1, GND))]


@pytest.mark.parametrize("kind,setup,extra,footprint,size", [
    ("Mask", TENT, "", "", (1.2, 1.7)), ("Mask", TENT, "", "(solder_mask_margin 0.05)", (1.1, 1.6)), ("Mask", TENT, "(solder_mask_margin 0)", "(solder_mask_margin 0.05)", (1.0, 1.5)),
    ("Mask", TENT, "(solder_mask_margin -0.1)", "", (0.8, 1.3)), ("Mask", "(aux_axis_origin 100 130)", "", "", (1.0, 1.5)),
    ("Paste", TENT, "", "", (1.0, 1.5)), ("Paste", TENT + "(pad_to_paste_clearance -0.05)", "", "", (0.9, 1.4)),
    ("Paste", TENT + "(pad_to_paste_clearance_ratio -0.1)", "", "", (0.8, 1.2)),
    ("Paste", TENT + "(pad_to_paste_clearance_ratio -0.1)", "(solder_paste_margin 0.05)", "", (0.9, 1.3)),
    ("Paste", TENT, "", "(solder_paste_ratio -0.2)", (0.6, 0.9)), ("Paste", TENT, "", "(solder_paste_margin_ratio -0.2)", (0.6, 0.9)),
])
def test_opening_sizes_follow_the_stated_margins(tmp_path, kind, setup, extra, footprint, size):
    pads = smd(extra, 1.0, 1.5)
    assert opening(tmp_path, *size, kind, pads, setup, footprint) == "pass"
    for w, h in ((size[0] + 0.03, size[1]), (size[0], size[1] - 0.03), (size[1], size[0])):
        assert opening(tmp_path, w, h, kind, pads, setup, footprint) == "fail"


def test_rectangles_may_get_round_corners_by_the_margin_and_no_more(tmp_path):
    """A rectangle grown by 0.1 may be plotted sharp, or with corners of radius 0.1; a radius of 0.3 takes 0.12 mm off the corner."""
    def rounded(r):
        c = [(sx * (0.6 - r), sy * (0.6 - r)) for sx, sy in ((1, 1), (1, -1), (-1, -1), (-1, 1))]
        poly = "4,1,4," + ",".join(f"{x:g},{y:g}" for x, y in [*c, c[0]]) + ",0*\n"
        return ("%AMRnd*\n" + poly + "".join(f"1,1,{2 * r},{x:g},{y:g}*\n" for x, y in c)
                + f"21,1,{1.2 - 2 * r:g},1.2,0,0,0*21,1,1.2,{1.2 - 2 * r:g},0,0,0*%\n%ADD15Rnd*%")
    for r, want in ((0.1, "pass"), (0.3, "fail")):
        assert fab(tmp_path, sub("b-F_Mask.gts", "%ADD15R,1.2X1.2*%", rounded(r)))[0]["verdict"] == want


def test_vias_that_are_not_covered_need_their_opening(tmp_path):
    pcb = make(setup=TENT.replace("(front yes)", "(front no)"))
    assert fab(tmp_path, brd=pcb)[0]["verdict"] == "fail"
    assert fab(tmp_path, add("b-F_Mask.gts", "%ADD30C,0.8*%\n" + flash(20, 10, code=30)), brd=pcb)[0]["verdict"] == "pass"
    assert fab(tmp_path, add("b-F_Mask.gts", "%ADD30C,2.8*%\n" + flash(20, 10, code=30)), brd=pcb)[0]["verdict"] == "fail"
    own = make().replace('(net "/Sensor_long_name_A"))(segment', '(net "/Sensor_long_name_A"))(segment').replace("(drill 0.3)", "(drill 0.3) (tenting (front no) (back yes))")
    assert fab(tmp_path, add("b-F_Mask.gts", "%ADD30C,0.8*%\n" + flash(20, 10, code=30)), brd=own)[0]["verdict"] == "pass"
    unsaid = make(setup=TENT[:TENT.index("(tenting")])
    r, _ = fab(tmp_path, brd=unsaid)
    assert r["verdict"] == "pass" and any("covered by the mask" in c for c in r["caveats"])


def test_merged_openings_under_a_minimum_web(tmp_path):
    """Openings 8.4..9.6 and 10.4..11.6 are 0.8 apart; with a minimum web of 1 mm they become one area."""
    pcb = make(setup=TENT + "(solder_mask_min_width 1)")
    merged = region((8.4, 19.4), (11.6, 19.4), (11.6, 20.6), (8.4, 20.6))
    edit = lambda body: lambda d: d.update({"b-F_Mask.gts": gerber("Soldermask,Top", body + MASK, AP, "Negative")})   # noqa: E731
    r, found = fab(tmp_path, edit(merged), brd=pcb)
    assert r["verdict"] == "pass" and any("minimum web" in c for c in r["caveats"]), found
    assert fab(tmp_path, edit(region((8.4, 19.4), (10.6, 19.4), (10.6, 20.6), (8.4, 20.6))), brd=pcb)[0]["verdict"] == "fail"
    assert fab(tmp_path, edit(merged + region((8.4, 5), (11.6, 5), (11.6, 20.6), (8.4, 20.6))), brd=pcb)[0]["verdict"] == "fail"
    assert fab(tmp_path, edit(merged))[0]["verdict"] == "fail"


def test_a_side_without_pads_needs_no_pad_attributes(tmp_path):
    """Only vias and an area on the bottom: nothing is missing there."""
    pcb = board(fp("R1", 110, 110, pads=SMD), VIA, TRACKS, ZONE, outline=rect_edges(100, 100, 150, 130), aux=TENT)
    v = flash(20, 10, None, "", A, 11)
    edit = {"b-F_Cu.gtl": gerber("Copper,L1,Top", TOP + v + DRAWS, AP), "b-B_Cu.gbl": gerber("Copper,L2,Bot", v + FILL, AP)}
    only = {**PARAMS, "checks": ["pads"]}
    assert fab(tmp_path, lambda d: d.update(edit), brd=pcb, params=only)[0]["verdict"] == "pass"
    edit["b-B_Cu.gbl"] = gerber("Copper,L2,Bot", v + FILL + flash(35, 20, code=13), AP)
    assert fab(tmp_path, lambda d: d.update(edit), brd=pcb, params=only)[0]["verdict"] == "fail"


def test_tracks_and_vias_that_give_their_net_by_number(tmp_path):
    """KiCad 9 and older: the board has a net table and its tracks, vias and zones refer to it."""
    def number(text, a, g):
        head = f'(net 0 "") (net {a} "{A}") (net {g} "GND")'
        for kind in ("segment", "via"):
            text = re.sub(rf'(\({kind} .*?)\(net "{A}"\)', r"\g<1>(net 1)", text)
        return text.replace('(zone (net "GND")', '(zone (net 2) (net_name "GND")').replace("(general", head + "(general", 1)
    assert '(net 1)' in number(PCB, 1, 2)
    assert fab(tmp_path, brd=number(PCB, 1, 2))[0]["verdict"] == "pass"
    assert fab(tmp_path, brd=number(PCB, 2, 1))[0]["verdict"] == "fail"


# ---- drawings and text on copper

TEXT = '(gr_text "X" (at 140 103) (layer "F.Cu"))'
LINE = '(gr_line (start 140 105) (end 145 105) (stroke (width 0.2) (type solid)) (layer "F.Cu"))'
LINE_G = "%ADD31C,0.2*%\nD31*\n" + xy(40, 25, 2) + xy(45, 25, 1)


def test_drawings_on_copper(tmp_path):
    assert fab(tmp_path, add("b-F_Cu.gtl", LINE_G), brd=make(LINE))[0]["verdict"] == "pass"
    assert fab(tmp_path, brd=make(LINE))[0]["verdict"] == "fail"
    assert fab(tmp_path, add("b-F_Cu.gtl", LINE_G.replace(xy(45, 25, 1), xy(42.6, 25, 1))), brd=make(LINE))[0]["verdict"] == "fail"
    assert fab(tmp_path, add("b-F_Cu.gtl", LINE_G))[0]["verdict"] == "fail"
    assert fab(tmp_path, add("b-F_Cu.gtl", LINE_G.replace("C,0.2", "C,0.5")), brd=make(LINE))[0]["verdict"] == "fail"


def test_text_on_copper_is_undecided_where_it_touches_and_a_caveat_where_not(tmp_path):
    r, _ = fab(tmp_path, add("b-F_Cu.gtl", LINE_G), brd=make(TEXT))
    assert r["verdict"] == "pass" and any("gr_text" in c and "not compared" in c for c in r["caveats"])
    short = LINE_G.replace(xy(40, 25, 2) + xy(45, 25, 1), xy(9, 20, 2) + xy(11, 20, 1))
    assert fab(tmp_path, add("b-F_Cu.gtl", short), brd=make(TEXT))[0]["verdict"] == "indeterminate"
    assert fab(tmp_path, add("b-F_Cu.gtl", "%TO.N,GND*%\n" + LINE_G), brd=make(TEXT))[0]["verdict"] == "fail"


def test_an_old_fill_with_a_line_around_it_is_undecided(tmp_path):
    old = PCB.replace("20260206", "20241229")
    assert fab(tmp_path, brd=old)[0]["verdict"] == "indeterminate"
    assert fab(tmp_path, brd=old.replace('(zone (net "GND")', '(zone (net "GND") (filled_areas_thickness no)'))[0]["verdict"] == "pass"


def test_a_zone_without_a_stored_fill_is_undecided(tmp_path):
    assert fab(tmp_path, brd=make().replace(ZONE, ZONE[:ZONE.index("(filled")] + ")"))[0]["verdict"] == "indeterminate"


# ---- apertures

@pytest.mark.parametrize("shape,why", [
    (standard("R", [1, 1]), ""), (standard("R", [1, 1.02]), "larger"), (standard("R", [1, 0.98]), "smaller"), (standard("C", [1]), "smaller"),
    (standard("R", [1, 1, 0.9]), "gap"), (macro(["21,1,1,1,0,0,0"], [], 1.0), ""), (macro(["21,1,1,1,0,0,45"], [], 1.0), "smaller"),
    (macro(["20,1,1,-0.5,0,0.5,0,0"], [], 1.0), ""), (macro(["4,1,4,-.5,-.5,.5,-.5,.5,.5,-.5,.5,-.5,-.5,0"], [], 1.0), ""),
    (macro(["5,1,4,0,0,$1,45"], [2 ** 0.5], 1.0), ""), (macro(["21,1,1,1,0,0,0", "1,0,0.5,0.2,0.2"], [], 1.0), "gap"),
    (macro(["1,1,0.02,-.49,-.49", "1,1,0.02,.49,-.49", "1,1,0.02,-.49,.49", "1,1,0.02,.49,.49"], [], 1.0), ""),
])
def test_shapes_against_a_unit_square(shape, why):
    square = standard("R", [1, 1])
    got = differs(shape, square, square, 0.01)
    if shape is not None and len(shape) == 4 and all(len(p.points) == 1 for p in shape):      # four dots in the corners: the hull fits, the rest is missing
        assert "gap" in got
    else:
        assert (why in got) if why else got == ""


@pytest.mark.parametrize("body", ["4,1,3,0,0,1,0,0", "1,2,1,0,0", "21,1,1,1,0,0", "1,1,1/0,0,0", "1,1,$1+,0,0", "20,1,1,0,0,1,0", "1,1,-1,0,0"])
def test_malformed_macros(body):
    with pytest.raises(ValueError):
        macro([body], [1.0], 1.0)


def test_an_undefined_macro_is_a_damaged_file(tmp_path):
    assert fab(tmp_path, sub("b-F_Cu.gtl", "%ADD10R,1.0X1.0*%", "%ADD10Other,1*%"))[0]["verdict"] == "fail"


def test_regions_keep_their_contours_and_order():
    g = read_gerber(gerber("Copper,L1,Top", region((0, 0), (1, 0), (1, 1)) + "%LPC*%\n" + region((0, 0), (2, 0), (2, 2)), AP).encode(), "x")
    assert [len(a.contours[0]) for a in g.areas] == [3, 3] and [a.dark for a in g.areas] == [True, False] and g.clear == 1


# ---- IPC-D-356 (finding 4)

ONLY = {"checks": ["ipc356"]}


def ipc(tmp, recs, net=NET, brd=PCB, section=FAB):
    return fab(tmp, None, brd, ONLY, "\n".join(recs), section, net)


def test_ipc_as_kicad_writes_it(tmp_path):
    r, found = ipc(tmp_path, IPC)
    assert r["verdict"] == "pass" and not found, found
    assert {x.net for x in read_ipc356("\n".join(IPC).encode(), "x")} == {"/Sensor_long_name_A", "GND"}


def test_ipc_upper_case_names(tmp_path):
    net = NET.replace("GND", "Net-(R1-Pad2)")
    recs = [x.replace("GND           ", "NET-(R1-PAD2) ") for x in IPC]
    assert ipc(tmp_path, recs, net, PCB.replace('"GND"', '"Net-(R1-Pad2)"'))[0]["verdict"] == "pass"
    wrong = [x.replace("GND           ", "NET-(R1-PAD3) ") for x in IPC]
    assert ipc(tmp_path, wrong, net, PCB.replace('"GND"', '"Net-(R1-Pad2)"'))[0]["verdict"] == "fail"


def test_ipc_names_that_differ_only_in_case_are_undecided(tmp_path):
    net = netlist([(r, "v", "l:f", {}, []) for r in ("R1", "J1")], [("/Sensor_long_name_A", [("R1", "1")]), ("/sensor_long_name_a", [("J1", "1")]), ("GND", [("R1", "2")])])
    assert ipc(tmp_path, IPC, net)[0]["verdict"] == "indeterminate"


def test_ipc_an_alias_for_two_names_is_refused(tmp_path):
    assert ipc(tmp_path, [*IPC[:3], "P  NNAMEM0000 /OTHER", *IPC[3:]])[0]["verdict"] != "pass"


def edit(i, old, new):
    assert old in IPC[i], IPC[i]
    return [*IPC[:i], IPC[i].replace(old, new), *IPC[i + 1:]]


@pytest.mark.parametrize("recs,kind", [
    ([*IPC[:3], record("327", "M0000", "R1", "1", 11, 20), record("327", "GND", "R1", "2", 9, 20), *IPC[5:]], "fab.ipc_position"),
    (edit(6, "M0000", "GND  "), "fab.ipc_via_net"), ([*IPC[:6], *IPC[7:]], "fab.ipc_via_missing"), ([*IPC[:7], record("317", "GND", "VIA", "", 5, 5, "D0118P", "00"), *IPC[7:]], "fab.ipc_via_extra"),
    (edit(5, "D0394P", "D0300P"), "fab.ipc_hole"), (edit(5, "D0394P", "D0394U"), "fab.ipc_hole"), (edit(5, "D0394P", "      "), "fab.ipc_hole"), (edit(3, "A01", "A02"), "fab.ipc_side"),
    (edit(3, "M0000", "M0001"), "fab.ipc_net"), (edit(2, "name_A", "name_B"), "fab.ipc_net"),
])
def test_ipc_differences_from_the_board(tmp_path, recs, kind):
    r, found = ipc(tmp_path, recs)
    assert r["verdict"] == "fail" and kind in {k for k, _ in found}, (r["reason"], found)


def test_ipc_positions_need_a_frame_and_say_so(tmp_path):
    r, _ = ipc(tmp_path, IPC, section={})
    assert r["verdict"] == "pass" and any("positions" in c and "not compared" in c for c in r["caveats"])
    moved = [re.sub(r"X\+(\d{6})Y", lambda m: f"X+{int(m.group(1)) + 5000:06d}Y", x) if x[:3] in ("317", "327") else x for x in IPC]
    r, _ = ipc(tmp_path, moved)
    assert r["verdict"] == "pass" and any(re.search(r"shifted by \(\+12\.(69|70)", c) for c in r["caveats"])
    assert ipc(tmp_path, [x for x in IPC if not x.startswith("P  UNITS")])[0]["verdict"] == "indeterminate"


# ---- job file size

@pytest.mark.parametrize("width,size,want", [(0.5, 50.5, "pass"), (0.5, 50.7, "fail"), (0.1, 50.5, "fail"), (0.1, 50.0, "pass"), (0.5, 49.9, "fail")])
def test_job_size_allows_the_width_of_the_outline(tmp_path, width, size, want):
    pcb = PCB.replace('(layer "Edge.Cuts")', f'(stroke (width {width}) (type default)) (layer "Edge.Cuts")')
    assert fab(tmp_path, job(("GeneralSpecs", "Size", "X"), size), brd=pcb, params={**PARAMS, "checks": ["job"]})[0]["verdict"] == want


# ---- the example, attacked as the review did

present = pytest.mark.skipif(not (SENSOR / "fab/gerbers").exists(), reason="example not present")
P = "sensor_frontend-"


def scaled(k):
    def f(text):
        return re.sub(r"(%ADD\d+(?:RoundRect|C|R)),([-0-9.X]+)\*%", lambda m: f"{m.group(1)},{'X'.join('%.6f' % (float(x) * k) for x in m.group(2).split('X'))}*%", text)
    return f


BOARD_AREA = "G36*\nX-1000000Y-1000000D02*\nX57000000Y-1000000D01*\nX57000000Y33000000D01*\nX-1000000Y33000000D01*\nX-1000000Y-1000000D01*\nG37*\nM02*"


@present
@pytest.mark.parametrize("name,change", [
    ("F_Mask.gts", lambda t: t.replace("M02*", "%LPC*%\n" + BOARD_AREA)), ("F_Mask.gts", lambda t: t.replace("M02*", BOARD_AREA)), ("F_Mask.gts", scaled(0.05)),
    ("F_Paste.gtp", scaled(3)),
    ("F_Cu.gtl", lambda t: t[:t.index("%AMRoundRect*")] + "%AMRoundRect*\n1,1,20.0,0,0*%\n" + t[t.index("G04 Aperture macros list end*"):]),
    ("F_Cu.gtl", lambda t: t.replace("M02*", "%TD*%\n%ADD99C,6*%\nD99*\nX35000000Y8000000D03*\nM02*")),
    ("F_Cu.gtl", lambda t: t.replace("M02*", "%TD*%\nD10*\nX33800000Y8950000D02*\nX33800000Y7050000D01*\nM02*")),
    ("B_Cu.gbl", lambda t: re.sub(r"(?m)^[XY][-0-9XYIJ]*D01\*\n", "", t)),
    ("Edge_Cuts.gm1", lambda t: t.replace("X56000000Y0D01*", "X56000000Y20000000D01*\nX55000000Y20000000D01*\nX55000000Y18300000D01*\nX56000000Y18300000D01*\nX56000000Y0D01*")),
])
def test_the_review_attacks_on_the_example_fail(tmp_path, name, change):
    d = {p.name: p.read_bytes() for p in (SENSOR / "fab/gerbers").iterdir() if not p.name.startswith(".")}
    before = d[P + name].decode()
    assert change(before) != before
    d[P + name] = change(before).encode()
    res, _, _ = run(tmp_path, {"manufacturing": FAB, "requirements": [{"id": "R", "kind": "mfg.fab_files", "checks": ["pads", "mask", "paste", "outline"],
                                                                       "width": 56, "height": 32, "tolerance": "0.05"}]},
                    gerbers=d, board=(SENSOR / "sensor_frontend.kicad_pcb").read_text())
    assert res["R"]["verdict"] == "fail"


assert ATTRS
