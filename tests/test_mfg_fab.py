"""Gerber, Excellon and IPC-D-356 readers, and fabrication files against the board."""
import json
import math

import pytest
from test_mfg_common import SENSOR, board, fp, netlist, pad, rect_edges, run

from circuitique.verify.mfg.common import Incomplete, Unreadable, Unsupported
from circuitique.verify.mfg.excellon import read_excellon
from circuitique.verify.mfg.fab import layer_by_name, layer_of
from circuitique.verify.mfg.gerber import read_gerber, read_ipc356

ATTRS = ("%TF.GenerationSoftware,KiCad,Pcbnew,10.0*%\n%TF.CreationDate,2026-01-01T00:00:00+00:00*%\n%TF.ProjectId,p,1-2,rev?*%\n"
         "%TF.SameCoordinates,Original*%\n")


def gerber(function, body="", apertures="", polarity="Positive", attrs=ATTRS, unit="MM"):
    pol = f"%TF.FilePolarity,{polarity}*%\n" if polarity else ""
    return (f"{attrs}%TF.FileFunction,{function}*%\n{pol}%FSLAX46Y46*%\nG04 comment*\n%MO{unit}*%\n%LPD*%\nG01*\n{apertures}{body}M02*\n")


def xy(x, y, op, extra=""):
    return f"X{round(x * 1e6)}Y{round(y * 1e6)}{extra}D0{op}*\n"


def flash(x, y, ref=None, num="", net=None, code=10):
    a = (f"%TO.P,{ref},{num}*%\n" if ref else "") + (f"%TO.N,{net}*%\n" if net is not None else "")
    return f"D{code}*\n{a}{xy(x, y, 3)}%TD*%\n"


AP = "%TA.AperFunction,SMDPad,CuDef*%\n%ADD10R,1.0X1.0*%\n%TD*%\n%TA.AperFunction,ViaPad*%\n%ADD11C,0.6*%\n%TD*%\n%TA.AperFunction,Profile*%\n%ADD12C,0.1*%\n%TD*%\n"


def rd(body, ap=AP, function="Copper,L1,Top", **kw):
    return read_gerber(gerber(function, body, ap, **kw).encode(), "x.gbr")


def test_gerber_objects_and_attributes():
    g = rd(flash(1.5, -2.25, "U1", "3", "/NET A") + flash(0, 0) + "D12*\n" + xy(0, 0, 2) + xy(1, 0, 1) + "X2000000D01*\n")
    f, h = g.flashes
    assert (f.x, f.y, f.p, f.net, f.function) == (1.5, -2.25, ("U1", "3"), "/NET A", "SMDPad,CuDef")
    assert (h.p, h.net) == (None, None) and g.draws == 2 and g.size(10) == (1, 1) and g.function == "Copper,L1,Top"


def test_gerber_attribute_scope():
    g = rd("D10*\n%TO.P,R1,1*%\n%TO.N,A*%\n" + xy(0, 0, 3) + "%TO.N,B*%\n" + xy(1, 0, 3) + "%TD.P*%\n" + xy(2, 0, 3) + "%TD*%\n" + xy(3, 0, 3))
    assert [(f.p, f.net) for f in g.flashes] == [(("R1", "1"), "A"), (("R1", "1"), "B"), (None, "B"), (None, None)]


def test_gerber_inches_escapes_and_comment_attributes():
    text = gerber("Copper,L1,Top", flash(1, 2, "R1", "1", "A\\u002CB"), "%ADD10C,0.1*%\n", unit="IN", attrs="G04 #@! TF.ProjectId,p,1,r*\n")
    g = read_gerber(text.encode(), "x")
    assert (g.flashes[0].x, g.flashes[0].y, g.flashes[0].net, g.attrs["ProjectId"]) == (pytest.approx(25.4), pytest.approx(50.8), "A,B", "p,1,r")
    assert g.size(10) == pytest.approx((2.54, 2.54))


MACROS = ("%AMRoundRect*\n0 corners*\n4,1,4,$2,$3,$4,$5,$6,$7,$8,$9,$2,$3,0*\n" + "".join(f"1,1,$1+$1,${k},${k + 1}*\n" for k in (2, 4, 6, 8)) +
          "20,1,$1+$1,$2,$3,$4,$5,0*20,1,$1+$1,$4,$5,$6,$7,0*20,1,$1+$1,$6,$7,$8,$9,0*20,1,$1+$1,$8,$9,$2,$3,0*%\n"
          "%AMRotRect*\n21,1,$1,$2,0,0,$3*%\n%AMThermal*\n7,0,0,$1,0.5,0.1,0*%\n%AMTurned*\n4,1,3,0,0,2,0,\n0,1,0,0,90*%\n"
          "%AMCalc*\n$2=($1+1)x2-1/2*\n1,1,$2,0,0*%\n")


@pytest.mark.parametrize("ap,size", [
    ("Turned", (1, 2)), ("Calc,0.25", (2, 2)), ("Thermal,1", None),
    ("C,0.5", (0.5, 0.5)), ("R,2X1", (2, 1)), ("O,1X3", (1, 3)), ("RoundRect,0.25X-0.65X0.325X-0.65X-0.325X0.65X-0.325X0.65X0.325X0", (1.8, 1.15)),
    ("RotRect,2X2X45", (2 * math.sqrt(2), 2 * math.sqrt(2))), ("C,0.5X0.2", None), ("P,1X6", (1, math.sqrt(3) / 2)), ("P,1X6X90", (math.sqrt(3) / 2, 1)),
])
def test_aperture_sizes(ap, size):
    g = rd(flash(0, 0), MACROS + f"%ADD10{ap}*%\n")
    assert g.size(10) == (None if size is None else pytest.approx(size))


def test_gerber_arc_direction_and_centre():
    # clockwise (G02) from (0, 1) around (1, 1) to (1, 2): the upper left quarter
    g = rd("D12*\nG75*\n" + xy(0, 1, 2) + "G02*\n" + xy(1, 2, 1, "I1000000J0"), function="Profile,NP")
    pts = g.segments[0]
    assert all(math.hypot(x - 1, y - 1) == pytest.approx(1) for x, y in pts) and all(x <= 1 + 1e-9 and y >= 1 - 1e-9 for x, y in pts)


GOOD = gerber("Copper,L1,Top", flash(1, 1, "R1", "1", "A") + flash(2, 1, "R1", "2", "B"), AP)


@pytest.mark.parametrize("n", range(0, len(GOOD) - 5, 7))
def test_a_gerber_cut_anywhere_is_refused(n):
    with pytest.raises(Incomplete):
        read_gerber(GOOD[:n].encode(), "x")


@pytest.mark.parametrize("old,new,error", [
    ("%FSLAX46Y46*%\n", "", Incomplete), ("%MOMM*%\n", "", Incomplete), ("M02*\n", "", Incomplete), ("M02*\n", "M02*\nM02*\n", Incomplete),
    ("%FSLAX46Y46*%", "%FSTAX46Y46*%", Unsupported), ("%FSLAX46Y46*%", "%FSLIX46Y46*%", Unsupported), ("%MOMM*%", "%MOMM*%\n%MOMM*%", Incomplete),
    ("%LPD*%", "%SRX2Y2I1J1*%", Unsupported), ("%LPD*%", "%ABD20*%", Unsupported), ("%LPD*%", "%LMX*%", Unsupported), ("%LPD*%", "%LR90*%", Unsupported),
    ("X1000000Y1000000D03*", "X1000000Y1000000*", Incomplete), ("X1000000Y1000000D03*", "X10x0000Y1000000D03*", Unsupported),
    ("X1000000Y1000000D03*", "X1000000Y1000000D04*", Incomplete), ("X1000000Y1000000D03*", "X1000000Y10000.0D03*", Incomplete),
    ("X1000000Y1000000D03*", "X1000000Y1000000D03", Unreadable), ("D10*", "D99*", Incomplete), ("D10*\n", "", Incomplete),
    ("G01*", "G91*", Unsupported), ("G01*", "G74*", Unsupported), ("G01*", "G36*", Incomplete), ("%ADD10R,1.0X1.0*%", "%ADD10R,1.0Xq*%", Incomplete),
    ("%ADD10R,1.0X1.0*%", "%ADD10R,1.0X1.0*%\n%ADD10C,1*%", Incomplete), ("%ADD10R,1.0X1.0*%", "%ADD10R,1.0X1.0%", Incomplete),
    ("%ADD10R,1.0X1.0*%", "%ADD10R,1.0X1.0*", Unreadable), ("%TF.ProjectId", "%TF.FileFunction,X*%\n%TF.ProjectId", Incomplete),
    ("G04 comment*", "\x80", Unreadable), ("%ADD10R,1.0X1.0*%", "%ADD10R,nanX1.0*%", Incomplete),
])
def test_damaged_and_unknown_gerbers_are_refused(old, new, error):
    assert old in GOOD
    with pytest.raises(error):
        read_gerber(GOOD.replace(old, new, 1).encode("latin-1"), "x")


DRL = ("M48\n; #@! TF.CreationDate,2026-01-01T00:00:00+00:00\n; #@! TF.GenerationSoftware,Kicad,Pcbnew,10.0\n"
       "; #@! TF.FileFunction,Plated,1,2,PTH\nFMAT,2\nMETRIC\n; #@! TA.AperFunction,Plated,PTH,ViaDrill\nT1C0.300\n"
       "; #@! TA.AperFunction,Plated,PTH,ComponentDrill\nT2C1.000\n%\nG90\nG05\nT1\n"
       "X10.0Y20.0\nX-1.5Y.25\nT2\nX0.0Y1.0G85X2.0Y1.0\nG05\nM30\n")


def test_excellon_holes_slots_and_units():
    d = read_excellon(DRL.encode(), "x")
    assert d.plated is True and d.unit == "mm" and [(h.points, h.d) for h in d.holes] == [
        ([(10, 20)], 0.3), ([(-1.5, 0.25)], 0.3), ([(0, 1), (2, 1)], 1.0)]
    assert d.holes[0].function == "Plated,PTH,ViaDrill"
    inch = read_excellon(DRL.replace("METRIC", "INCH").replace("C0.300", "C0.0118").encode(), "x")
    assert inch.holes[0].points[0] == pytest.approx((254, 508)) and inch.holes[0].d == pytest.approx(0.29972)
    routed = DRL.replace("X0.0Y1.0G85X2.0Y1.0\n", "G00X0.0Y1.0\nM15\nG01X2.0Y1.0\nM16\n")
    assert read_excellon(routed.encode(), "x").holes[2].points == [(0, 1), (2, 1)]


@pytest.mark.parametrize("n", range(0, len(DRL) - 4, 5))
def test_a_drill_file_cut_anywhere_is_refused(n):
    with pytest.raises(Incomplete):
        read_excellon(DRL[:n].encode(), "x")


@pytest.mark.parametrize("old,new,error", [
    ("METRIC\n", "", Incomplete), ("METRIC", "METRIC\nINCH", Incomplete), ("X10.0Y20.0", "X10.0", Incomplete), ("X10.0Y20.0", "X10.0Y2q.0", Unsupported),
    ("X10.0Y20.0", "X100Y200", Unsupported), ("X10.0Y20.0", "Y20.0", Incomplete), ("T1\nX", "T7\nX", Incomplete), ("T1\nX", "X", Incomplete),
    ("T1C0.300", "T1C", Incomplete), ("T1C0.300", "T1C0.0", Incomplete), ("T1C0.300", "T1C0.300\nT1C0.4", Incomplete), ("G90", "G91", Unsupported),
    ("%\n", "", Unreadable), ("M30", "M30\nX1.0Y1.0", Incomplete), ("FMAT,2", "M72", Unsupported), ("X0.0Y1.0G85X2.0Y1.0", "X0.0Y1.0G85X2.0", Incomplete),
    ("G05\nT1", "R5X1.0Y0\nT1", Unsupported), ("X0.0Y1.0G85X2.0Y1.0\n", "G00X0.0Y1.0\nM15\nG01X2.0Y1.0\n", Incomplete),
    ("X0.0Y1.0G85X2.0Y1.0\n", "G01X2.0Y1.0\n", Incomplete),
])
def test_damaged_and_unknown_drill_files_are_refused(old, new, error):
    assert old in DRL
    with pytest.raises(error):
        read_excellon(DRL.replace(old, new, 1).encode(), "x")


@pytest.mark.parametrize("function,layer", [
    ("Copper,L1,Top", "F.Cu"), ("Copper,L4,Bot", "B.Cu"), ("Copper,L2,Inr", "In1.Cu"), ("Soldermask,Top", "F.Mask"), ("SolderMask,Bot", "B.Mask"),
    ("Paste,Bot", "B.Paste"), ("Legend,Top", "F.SilkS"), ("Profile,NP", "Edge.Cuts"), ("Drillmap", None), ("", None), ("Copper,L0,Inr", None), ("Copper", None),
])
def test_layer_from_the_file_function(function, layer):
    assert layer_of(function, None) == layer


def test_layer_from_the_name():
    assert layer_by_name("x-F_Cu.gtl") == {"F.Cu"} and layer_by_name("a/x-In2_Cu.g2") == {"In2.Cu"} and layer_by_name("x.gbr") == set()
    assert layer_by_name("x-F_Cu.gbl") == {"F.Cu", "B.Cu"}


# ---- a small board: R1 at (10, 20) in the frame with pads at (9, 20) and (11, 20), a via at (20, 10), a header hole at (30, 15),
# an unplated hole at (40, 15), a 1 x 3 slot turned 90 degrees at (45, 25): ends at (44, 25) and (46, 25)
PCB = board(fp("R1", 110, 110, pads=[pad("1", -1, 0, net="/A"), pad("2", 1, 0, net="GND")]),
            fp("J1", 130, 115, attr="through_hole", pads=[pad("1", 0, 0, 1.6, 1.6, "circle", "thru_hole", 1.0, "/A")]),
            fp("H1", 140, 115, attr="", fab=None, pads=[pad("", 0, 0, 2.7, 2.7, "circle", "np_thru_hole", 2.7)]),
            fp("X1", 145, 105, 90, attr="through_hole", pads=[pad("1", 0, 0, 2, 4, "oval", "thru_hole", "oval 1 3", "GND", angle=90)]),
            '(via (at 120 120) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))')
NET = netlist([(r, "v", "l:f", {}, []) for r in ("R1", "J1", "X1")], [("/A", [("R1", "1"), ("J1", "1")]), ("GND", [("R1", "2"), ("X1", "1")])])
TH = ("%ADD13C,1.6*%\n%ADD14O,4X2*%\n%ADD15C,2.7*%\n")
COMMON = flash(30, 15, "J1", "1", "/A", 13) + flash(45, 25, "X1", "1", "GND", 14) + flash(20, 10, None, "", "GND", 11)
TOP = flash(9, 20, "R1", "1", "/A") + flash(11, 20, "R1", "2", "GND")
MASK = flash(30, 15, None, code=13) + flash(45, 25, None, code=14) + flash(40, 15, None, code=15)
OUTLINE = "D12*\n" + xy(0, 0, 2) + xy(50, 0, 1) + xy(50, 30, 1) + xy(0, 30, 1) + xy(0, 0, 1)
PTH = DRL[:DRL.index("T1\nX")] + "T1\nX20.0Y10.0\nT2\nX30.0Y15.0\nX44.0Y25.0G85X46.0Y25.0\nG05\nM30\n"
NPTH = PTH.replace("Plated,1,2,PTH", "NonPlated,1,2,NPTH").replace("T2C1.000", "T2C2.700")
NPTH = NPTH[:NPTH.index("T1\nX")] + "T2\nX40.0Y15.0\nM30\n"
JOB = json.dumps({"GeneralSpecs": {"ProjectId": {"Name": "p", "GUID": "1-2", "Revision": "rev?"}, "Size": {"X": 50.1, "Y": 30.1}}, "FilesAttributes": [
    {"Path": n, "FileFunction": f} for n, f in (("b-F_Cu.gtl", "Copper,L1,Top"), ("b-B_Cu.gbl", "Copper,L2,Bot"), ("b-F_Mask.gts", "SolderMask,Top"),
                                                ("b-B_Mask.gbs", "SolderMask,Bot"), ("b-F_Paste.gtp", "SolderPaste,Top"), ("b-Edge_Cuts.gm1", "Profile"))]})


def files():
    return {"b-F_Cu.gtl": gerber("Copper,L1,Top", TOP + COMMON, AP + TH), "b-B_Cu.gbl": gerber("Copper,L2,Bot", COMMON, AP + TH),
            "b-F_Mask.gts": gerber("Soldermask,Top", TOP + MASK, AP + TH, "Negative"), "b-B_Mask.gbs": gerber("Soldermask,Bot", MASK, AP + TH, "Negative"),
            "b-F_Paste.gtp": gerber("Paste,Top", TOP, AP + TH), "b-Edge_Cuts.gm1": gerber("Profile,NP", OUTLINE, AP, None),
            "b-PTH.drl": PTH, "b-NPTH.drl": NPTH, "b-job.gbrjob": JOB}


PARAMS = {"layers": ["F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste", "Edge.Cuts"], "drill": ["plated", "nonplated"], "width": 50, "height": 30,
          "tolerance": "0.05", "job_file": "required", "creation_spread": "60 s"}
FAB = {"fabrication": {"origin": "drill_origin", "tolerance": "0.005 mm"}}


def fab(tmp, edit=None, params=PARAMS, section=FAB, brd=PCB, **kw):
    f = files()
    if edit:
        edit(f)
    res, found, rep = run(tmp, {"manufacturing": section, "requirements": [{"id": "R", "kind": "mfg.fab_files", **params}]}, gerbers=f, board=brd, netlist=NET, **kw)
    return res["R"], found, rep


def sub(name, old, new, count=1):
    def f(d):
        assert old in d[name], (old, name)
        d[name] = d[name].replace(old, new, count)
    return f


def test_agreeing_files_pass(tmp_path):
    r, found, _ = fab(tmp_path)
    assert r["verdict"] == "pass", r["reason"]
    assert not found and r["scope"]["inputs"] == ["gerbers", "board"] and r["scope"]["pad_sizes_compared"] == 6


@pytest.mark.parametrize("edit,kind,items", [
    (lambda d: d.pop("b-F_Paste.gtp"), "fab.layer_missing", ("F.Paste",)),
    (lambda d: d.pop("b-B_Cu.gbl"), "fab.copper_layers", ("B.Cu",)),
    (lambda d: d.update({"copy.gbr": d["b-F_Cu.gtl"]}), "fab.layer_twice", ("F.Cu",)),
    (lambda d: d.update({"b-F_Cu.gtl": d["b-B_Cu.gbl"], "b-B_Cu.gbl": d["b-F_Cu.gtl"]}), "fab.layer_name", ("b-F_Cu.gtl",)),
    (sub("b-F_Cu.gtl", "M02*", ""), "fab.damaged", ("b-F_Cu.gtl",)),
    (lambda d: d.update({"b-F_Cu.gtl": d["b-F_Cu.gtl"][:400]}), "fab.damaged", ("b-F_Cu.gtl",)),
    (lambda d: d.update({"b-F_Cu.gtl": ""}), "fab.damaged", ("b-F_Cu.gtl",)),
    (lambda d: d.update({"b-PTH.drl": d["b-PTH.drl"][:-10]}), "fab.damaged", ("b-PTH.drl",)),
    (lambda d: d.update({"b-Edge_Cuts.gm1": b"\x00\xff\x13"}), "fab.damaged", ("b-Edge_Cuts.gm1",)),
    (lambda d: d.update({"b-Edge_Cuts.gm1": gerber("Profile,NP", "", AP, None)}), "fab.empty_layer", ("b-Edge_Cuts.gm1",)),
    (lambda d: d.update({"b-F_Mask.gts": gerber("Soldermask,Top", "", AP, "Negative")}), "fab.empty_layer", ("b-F_Mask.gts",)),
    (sub("b-F_Mask.gts", "FilePolarity,Negative", "FilePolarity,Positive"), "fab.polarity", ("b-F_Mask.gts",)),
    (sub("b-F_Cu.gtl", "ProjectId,p,1-2", "ProjectId,q,1-3"), "fab.mixed_set", ("ProjectId", "b-F_Cu.gtl")),
    (sub("b-PTH.drl", "Kicad,Pcbnew,10.0", "Kicad,Pcbnew,9.0"), "fab.mixed_set", ("GenerationSoftware", "b-PTH.drl")),
    (sub("b-F_Cu.gtl", "2026-01-01T00:00:00", "2026-01-01T00:02:00"), "fab.creation_spread", ("b-F_Cu.gtl",)),
    (lambda d: d.pop("b-job.gbrjob"), "fab.job_missing", ("job",)),
    (lambda d: d.update({"b-job.gbrjob": "{"}), "fab.damaged", ("b-job.gbrjob",)),
    (lambda d: d.update({"b-job.gbrjob": "{}"}), "fab.job_damaged", ("b-job.gbrjob",)),
    (sub("b-job.gbrjob", "b-F_Mask.gts", "b-F_Maske.gts"), "fab.job_file_missing", ("b-F_Maske.gts",)),
    (sub("b-job.gbrjob", "SolderMask,Top", "SolderMask,Bot"), "fab.job_function", ("b-F_Mask.gts",)),
    (sub("b-job.gbrjob", '"1-2"', '"1-3"'), "fab.job_project", ("b-F_Cu.gtl",)),
    (sub("b-job.gbrjob", "50.1", "55.1"), "fab.job_size", ("X",)),
    (lambda d: d.update({"x-B_Silkscreen.gbo": gerber("Legend,Bot")}), "fab.job_unlisted", ("x-B_Silkscreen.gbo",)),
    (sub("b-F_Cu.gtl", xy(9, 20, 3), xy(9.01, 20, 3)), "fab.pad_moved", ("R1.1", "F.Cu")),
    (sub("b-F_Cu.gtl", xy(9, 20, 3), ""), "fab.pad_missing", ("R1.1", "F.Cu")),
    (sub("b-B_Cu.gbl", flash(30, 15, "J1", "1", "/A", 13), ""), "fab.pad_missing", ("J1.1", "B.Cu")),
    (sub("b-F_Cu.gtl", "P,R1,2", "P,R2,2"), "fab.pad_unknown", ("R2.2", "F.Cu")),
    (sub("b-F_Cu.gtl", xy(9, 20, 3), xy(9, 20, 3) + xy(5, 5, 3)), "fab.pad_extra", ("R1.1", "F.Cu")),
    (sub("b-F_Cu.gtl", "N,/A", "N,GND"), "fab.pad_net", ("R1.1", "F.Cu")),
    (sub("b-F_Cu.gtl", "R,1.0X1.0", "R,1.0X1.2"), "fab.pad_size", ("R1.1", "F.Cu")),
    (sub("b-F_Cu.gtl", "O,4X2", "O,2X4"), "fab.pad_size", ("X1.1", "F.Cu")),
    (sub("b-B_Cu.gbl", xy(20, 10, 3), ""), "fab.via_missing", ("B.Cu", "via", "GND")),
    (sub("b-B_Cu.gbl", xy(20, 10, 3), xy(20, 10, 3) + xy(21, 10, 3)), "fab.via_extra", ("B.Cu", "via")),
    (sub("b-B_Cu.gbl", "C,0.6", "C,0.5"), "fab.via_size", ("B.Cu", "via", "GND")),
    (sub("b-F_Mask.gts", xy(11, 20, 3), ""), "fab.opening_missing", ("R1.2", "F.Mask")),
    (sub("b-F_Mask.gts", xy(40, 15, 3), ""), "fab.opening_missing", ("H1.", "F.Mask")),
    (sub("b-F_Paste.gtp", xy(11, 20, 3), ""), "fab.opening_missing", ("R1.2", "F.Paste")),
    (lambda d: d.pop("b-NPTH.drl"), "fab.drill_missing", ("nonplated",)),
    (sub("b-PTH.drl", "X20.0Y10.0\n", ""), "fab.drill_missing_hole", ("via",)),
    (sub("b-PTH.drl", "X30.0Y15.0", "X30.0Y15.1"), "fab.drill_missing_hole", ("J1.1",)),
    (sub("b-PTH.drl", "X30.0Y15.0", "X30.0Y15.1"), "fab.drill_extra_hole", ("b-PTH.drl",)),
    (sub("b-PTH.drl", "T2C1.000", "T2C0.800"), "fab.drill_diameter", ("J1.1",)),
    (sub("b-PTH.drl", "X44.0Y25.0G85X46.0Y25.0", "X45.0Y24.0G85X45.0Y26.0"), "fab.drill_slot", ("X1.1",)),
    (sub("b-PTH.drl", "X44.0Y25.0G85X46.0Y25.0", "X45.0Y25.0"), "fab.drill_shape", ("X1.1",)),
    (sub("b-NPTH.drl", "T2\nX40.0Y15.0\n", ""), "fab.drill_missing_hole", ("H1",)),
    (lambda d: d.update({"b-PTH.drl": d["b-PTH.drl"].replace("X30.0Y15.0\n", ""), "b-NPTH.drl": d["b-NPTH.drl"].replace("X40.0Y15.0", "X40.0Y15.0\nX30.0Y15.0")}),
     "fab.drill_plating", ("J1.1",)),
    (sub("b-Edge_Cuts.gm1", "X50000000", "X55000000", -1), "fab.outline_size", ("width",)),
    (sub("b-Edge_Cuts.gm1", "X0Y30000000", "X0Y30100000"), "fab.outline_size", ("height",)),
    (sub("b-Edge_Cuts.gm1", xy(50, 30, 1), xy(50, 25, 1) + xy(45, 30, 1)), "fab.outline_shape", ("b-Edge_Cuts.gm1",)),
], ids=range(49))
def test_seeded_differences(tmp_path, edit, kind, items):
    r, found, _ = fab(tmp_path, edit)
    assert r["verdict"] == "fail" and (kind, items) in found, found


@pytest.mark.parametrize("edit,text", [
    (lambda d: d.update({"b-PTH.drl": d["b-PTH.drl"].replace("METRIC", "INCH")}), "scaled by 25.4"),
    (lambda d: d.update({k: d[k].replace("X20.0Y10.0", "X120.0Y-120.0").replace("X30.0Y15.0", "X130.0Y-115.0").replace(
        "X44.0Y25.0G85X46.0Y25.0", "X144.0Y-105.0G85X146.0Y-105.0").replace("X40.0Y15.0", "X140.0Y-115.0") for k in ("b-PTH.drl", "b-NPTH.drl")}), "another origin"),
])
def test_drill_files_under_another_convention(tmp_path, edit, text):
    r, _, rep = fab(tmp_path, edit)
    assert r["verdict"] == "fail" and text in json.dumps(rep["findings"])


@pytest.mark.parametrize("edit", [
    sub("b-F_Cu.gtl", "%LPD*%", "%SRX2Y1I1J0*%"), sub("b-PTH.drl", "X20.0Y10.0", "X20000Y10000"),
    lambda d: d.update({k: d[k].replace("%TF.FileFunction,Copper,L1,Top*%\n", "") for k in ("b-F_Cu.gtl",)}),
])
def test_uninterpreted_files_never_pass(tmp_path, edit):
    assert fab(tmp_path, edit, {k: v for k, v in PARAMS.items() if k != "layers" and k != "job_file"})[0]["verdict"] in ("not_verified", "indeterminate", "fail")


@pytest.mark.parametrize("params,section,word", [
    ({k: v for k, v in PARAMS.items() if k != "layers"}, FAB, "layers"), ({k: v for k, v in PARAMS.items() if k != "drill"}, FAB, "drill"),
    ({k: v for k, v in PARAMS.items() if k not in ("width", "height", "tolerance")}, FAB, "size"), (PARAMS, {}, "origin"),
    (PARAMS, {"fabrication": {"origin": "drill_origin"}}, "tolerance"), ({**PARAMS, "checks": ["ipc356"]}, FAB, "IPC-D-356"),
])
def test_unstated_information_is_not_verified(tmp_path, params, section, word):
    r, _, _ = fab(tmp_path, None, params, section)
    assert r["verdict"] == "not_verified" and word in r["reason"]


def test_no_pad_attributes_is_not_verified(tmp_path):
    import re
    def strip(d):
        d["b-F_Cu.gtl"] = re.sub(r"%TO\.[^%]*%\n", "", d["b-F_Cu.gtl"])
    assert fab(tmp_path, strip, {**PARAMS, "checks": ["pads"]})[0]["verdict"] == "not_verified"


def test_missing_board_and_empty_directory(tmp_path):
    r, _, _ = fab(tmp_path, brd="(garbage")
    assert r["verdict"] == "not_verified" and "board" in r["reason"]
    r, _, _ = fab(tmp_path, lambda d: d.clear())
    assert r["verdict"] in ("not_verified", "fail") and r["verdict"] != "pass"
    (tmp_path / "e").mkdir()
    res, _, _ = run(tmp_path / "e", {"requirements": [{"id": "R", "kind": "mfg.fab_files"}]}, gerbers={}, board=PCB)
    assert res["R"]["verdict"] == "not_verified"


def test_unrelated_files_are_ignored_and_named(tmp_path):
    r, _, _ = fab(tmp_path, lambda d: d.update({"readme.txt": "hello", "x.rpt": "report"}))
    assert r["verdict"] == "pass" and r["scope"]["ignored"] == ["readme.txt", "x.rpt"]


def test_separate_checks_read_what_they_need(tmp_path):
    for k in ("layers", "set", "job", "pads", "mask", "paste", "drill", "outline"):
        r, _, _ = fab(tmp_path, None, {**PARAMS, "checks": [k]})
        assert r["verdict"] == "pass" and r["scope"]["compared"] > 0, k
        assert any("not checked here" in c for c in r["caveats"])


def test_clear_polarity_on_copper_is_not_decided(tmp_path):
    """A clear square over a pad erases it; the flash itself is still in the file."""
    r, _, _ = fab(tmp_path, sub("b-F_Cu.gtl", "M02*", "%LPC*%\nD10*\n" + xy(9, 20, 3) + "M02*"), {**PARAMS, "checks": ["pads"]})
    assert r["verdict"] in ("indeterminate", "fail")


def test_blind_vias_are_not_decided(tmp_path):
    b = PCB.replace("(via (at", '(via blind (at')
    assert fab(tmp_path, brd=b, params={**PARAMS, "checks": ["drill"]})[0]["verdict"] in ("indeterminate", "fail")
    both = PCB.replace('(via (at 120', '(via blind (at 125 125) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND")) (via (at 120')
    assert fab(tmp_path, brd=both, params={**PARAMS, "checks": ["drill"]})[0]["verdict"] == "indeterminate"


# ---- IPC-D-356

def ipc(*recs):
    out = ["P  JOB   x", "P  UNITS CUST 0"]
    for net, ref, pin in recs:
        out.append(f"327{net:<14}   {ref:<6}-{pin:<4}       A01X+003543Y+007874X0394Y0394R000 S2      ")
    return "\n".join(out + ["999", ""])


IPC = [("/A", "R1", "1"), ("GND", "R1", "2"), ("/A", "J1", "1"), ("GND", "X1", "1"), ("N/C", "H1", "")]


def ipc_run(tmp, text, net=NET):
    res, found, _ = run(tmp, {"requirements": [{"id": "R", "kind": "mfg.fab_files", "checks": ["ipc356"]}]}, ipc356=text, netlist=net)
    return res["R"], found


def test_ipc_agrees(tmp_path):
    r, found = ipc_run(tmp_path, ipc(*IPC))
    assert r["verdict"] == "pass" and r["scope"]["compared"] == 4 and r["scope"]["inputs"] == ["ipc356", "netlist"]
    assert [(x.net, x.ref, x.pin) for x in read_ipc356(ipc(*IPC).encode(), "x")][:2] == [("/A", "R1", "1"), ("GND", "R1", "2")]


@pytest.mark.parametrize("recs,kind,items", [
    (IPC[1:], "fab.ipc_missing", ("R1.1",)), ([("GND", "R1", "1")] + IPC[1:], "fab.ipc_net", ("R1.1",)),
    (IPC + [("GND", "R9", "1")], "fab.ipc_unknown", ("R9.1",)), (IPC + [("GND", "J1", "1")], "fab.ipc_conflict", ("J1.1",)),
    ([("N/C", "R1", "1")] + IPC[1:], "fab.ipc_net", ("R1.1",)),
])
def test_ipc_differences(tmp_path, recs, kind, items):
    r, found = ipc_run(tmp_path, ipc(*recs))
    assert r["verdict"] == "fail" and (kind, items) in found


@pytest.mark.parametrize("text,verdict", [
    ("", "fail"), (ipc(*IPC)[:-5], "fail"), (ipc(*IPC).replace("A01X+003543", "A01X+0q3543", 1), "fail"), (ipc(*IPC).replace("327GND", "999GND", 1), "indeterminate"),
])
def test_damaged_ipc(tmp_path, text, verdict):
    assert ipc_run(tmp_path, text)[0]["verdict"] == verdict


def test_ipc_long_net_names_and_long_references(tmp_path):
    text = ipc(("NNAME0", "R1", "1"), *IPC[1:]).replace("P  UNITS", "P  NNAME0  /A\nP  UNITS")
    assert ipc_run(tmp_path, text)[0]["verdict"] == "pass"
    net = netlist([(r, "v", "l", {}, []) for r in ("LONGREF1", "LONGREF2")], [("/A", [("LONGREF1", "1"), ("LONGREF2", "1")])])
    assert ipc_run(tmp_path, ipc(("/A", "LONGRE", "1")), net)[0]["verdict"] == "indeterminate"


# ---- the example

present = pytest.mark.skipif(not (SENSOR / "fab/gerbers").exists(), reason="example not present")
S_PARAMS = {"layers": ["F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "Edge.Cuts"], "drill": ["plated", "nonplated"],
            "width": 56, "height": 32, "tolerance": "0.05", "job_file": "required", "creation_spread": "600 s"}


def sensor(tmp, edit=lambda d: None, brd=lambda s: s):
    d = {p.name: p.read_bytes() for p in (SENSOR / "fab/gerbers").iterdir() if not p.name.startswith(".")}
    edit(d)
    res, found, rep = run(tmp, {"manufacturing": {"fabrication": {"origin": "drill_origin", "tolerance": "0.005"}}, "requirements": [
        {"id": "R", "kind": "mfg.fab_files", **S_PARAMS}]}, gerbers=d, board=brd((SENSOR / "sensor_frontend.kicad_pcb").read_text()),
        netlist=(SENSOR / "sensor_frontend.net").read_text(), ipc356=(SENSOR / "fab/board.ipc").read_bytes())
    return res["R"], found


@present
def test_sensor_frontend_files(tmp_path):
    r, found = sensor(tmp_path)
    assert r["verdict"] == "pass", r["reason"]
    got = {m["name"]: m["value"] for m in r["measurements"]}
    # 14 vias, 8 connector holes; H1 and H2; board 56 x 32 mm (DESCRIPTION.md section 5)
    assert (got["holes_plated"], got["holes_non-plated"], got["outline_width"], got["outline_height"]) == (22, 2, 56.0, 32.0)
    assert not found and r["scope"]["pad_sizes_not_compared"] == 0


P = "sensor_frontend-"


@present
@pytest.mark.parametrize("edit,kind", [
    (lambda d: d.update({P + "F_Cu.gtl": d[P + "F_Cu.gtl"][: len(d[P + "F_Cu.gtl"]) // 2]}), "fab.damaged"),
    (lambda d: d.update({P + "PTH.drl": d[P + "PTH.drl"][:-25]}), "fab.damaged"),
    (lambda d: d.update({P + "PTH.drl": d[P + "PTH.drl"].replace(b"X27.3Y3.6\n", b"")}), "fab.drill_missing_hole"),
    (lambda d: d.update({P + "PTH.drl": d[P + "PTH.drl"].replace(b"T3C1.300", b"T3C1.000")}), "fab.drill_diameter"),
    (lambda d: d.update({P + "F_Cu.gtl": d[P + "B_Cu.gbl"], P + "B_Cu.gbl": d[P + "F_Cu.gtl"]}), "fab.layer_name"),
    (lambda d: d.pop(P + "B_Mask.gbs"), "fab.layer_missing"),
    (lambda d: d.pop(P + "NPTH.drl"), "fab.drill_missing"),
    (lambda d: d.update({P + "F_Cu.gtl": d[P + "F_Cu.gtl"].replace(b"X19400000Y17975000D03", b"X19500000Y17975000D03")}), "fab.pad_moved"),
    (lambda d: d.update({P + "F_Mask.gts": d[P + "F_Mask.gts"].replace(b"X39825000Y14400000D03*\n", b"")}), "fab.opening_missing"),
    (lambda d: d.update({P + "Edge_Cuts.gm1": d[P + "Edge_Cuts.gm1"].replace(b"X56000000", b"X57000000")}), "fab.outline_size"),
])
def test_sensor_frontend_file_mutations(tmp_path, edit, kind):
    r, found = sensor(tmp_path, edit)
    assert r["verdict"] == "fail" and kind in {k for k, _ in found}


@present
@pytest.mark.parametrize("old,new,kind,items", [
    ("(at 139 117.6)", "(at 139.05 117.6)", "fab.pad_moved", ("R4.1", "F.Cu")), ("(at 104 104)", "(at 104 105)", "fab.drill_missing_hole", ("H1",)),
    ("(drill 2.7)", "(drill 2.5)", "fab.drill_diameter", ("H1",)), ("(end 156 100)", "(end 156.0005 100)", None, None),
])
def test_sensor_frontend_board_changed_after_export(tmp_path, old, new, kind, items):
    text = (SENSOR / "sensor_frontend.kicad_pcb").read_text()
    assert old in text
    r, found = sensor(tmp_path, brd=lambda s: s.replace(old, new))
    assert (r["verdict"] == "fail" and (kind, items) in found) if kind else r["verdict"] == "pass"


def test_rect_edges_is_closed():
    assert rect_edges(0, 0, 1, 1).count("gr_line") == 4
