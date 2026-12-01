#!/usr/bin/env python3
"""Write sensor_frontend.kicad_pcb from the exported netlist: place, route, pour.

Run with KiCad's bundled Python (it needs the `pcbnew` module):
  <KiCad python> make_board.py KICAD_FOOTPRINT_DIR sensor_frontend.net sensor_frontend.kicad_pcb
Pad nets, footprint identifiers and fields come from the netlist, as KiCad's "Update PCB from Schematic" would do it.
UUIDs are derived from names, so the output is reproducible. Not needed to USE Circuitique.
"""
import os
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "src", "circuitique")]
import pcbnew  # noqa: E402
import sexp    # noqa: E402  (Circuitique's S-expression parser)
from router import G, Router  # noqa: E402

FPDIR, NETFILE, OUT = sys.argv[1:4]
NS = uuid.UUID("0c8f7a8e-2a61-4a7e-8a3b-2f1f5f7f9d10")
W, H, X0, Y0 = 56.0, 32.0, 100.0, 100.0          # board size; upper-left corner on the KiCad sheet

# ref: x, y from the upper-left corner (y down), rotation, reference text offset (x, y, angle)
PLACE = {
    "J1": (4.6, 11.0, 270, (6.4, -3.6, 0)), "D1": (14.5, 13.3, 180, (0, -2.6, 0)), "C1": (19.4, 15.5, 270, (0, 3.2, 0)),
    "U2": (26.0, 11.0, 0, (0, -4.6, 0)), "C2": (33.6, 13.0, 270, (0, 3.5, 0)),
    "R5": (34.0, 5.0, 0, (0, -1.5, 0)), "D2": (38.6, 5.0, 180, (0, -1.5, 0)),
    "J2": (12.0, 28.5, 90, (-2.9, 0, 0)), "R1": (22.0, 26.5, 0, (0, -1.5, 0)), "C3": (26.4, 27.6, 270, (0, 2.4, 0)),
    "R6": (29.4, 27.6, 270, (0, 2.4, 0)), "U1": (35.0, 24.0, 0, (0, -2.6, 0)), "C4": (40.2, 21.9, 0, (0, -1.5, 0)),
    "R3": (35.0, 28.2, 180, (0, 1.6, 0)), "R2": (39.6, 26.8, 270, (1.7, 0, 0)), "R4": (39.0, 17.6, 0, (0, -1.5, 0)),
    "C5": (45.0, 14.6, 270, (0, 2.4, 0)), "J3": (54.0, 10.0, 0, (-0.4, -2.6, 0)),
    "H1": (4.0, 4.0, 0, None), "H2": (52.0, 28.0, 0, None), "FID1": (12.0, 4.0, 0, None), "FID2": (45.0, 28.0, 0, None),
}
# routing order and track width, mm
ROUTES = [("/FB", 0.25), ("/SENSOR_FILT", 0.25), ("/AMP_OUT", 0.25), ("/VIN_12V", 0.8), ("/VIN_PROT", 0.8), ("/LED_A", 0.25),
          ("/SENSOR", 0.25), ("/OUT", 0.25), ("+5V", 0.5)]
CLEARANCE, EDGE, VIA, DRILL, ZONE_CLEARANCE = 0.2, 0.5, 0.6, 0.3, 0.25
mm = pcbnew.FromMM


def kiid(*parts):
    return pcbnew.KIID(str(uuid.uuid5(NS, "/".join(map(str, parts)))))


def at(x, y):
    return pcbnew.VECTOR2I(round((X0 + x) * 1e6), round((Y0 + y) * 1e6))      # nm; FromMM truncates


def text_of(node, key, default=""):
    n = sexp.find1(node, key)
    return sexp.uq(n[1]) if n and len(n) > 1 else default


root = sexp.parse(open(NETFILE).read())
padnet = {}
for n in sexp.find(sexp.find1(root, "nets"), "net"):
    for nd in sexp.find(n, "node"):
        padnet[text_of(nd, "ref"), text_of(nd, "pin")] = text_of(n, "name")

board = pcbnew.BOARD()
ds = board.GetDesignSettings()
ds.SetAuxOrigin(at(0, H))                         # board frame of DESCRIPTION.md: lower-left corner
tb = board.GetTitleBlock()
tb.SetTitle("Sensor front end example")
tb.SetComment(0, "Circuitique example only - not validated hardware")
nets = {}
for name in sorted(set(padnet.values())):
    nets[name] = pcbnew.NETINFO_ITEM(board, name)
    board.Add(nets[name])

footprints = {}
for c in sexp.find(sexp.find1(root, "components"), "comp"):
    ref, value, fpid = text_of(c, "ref"), text_of(c, "value"), text_of(c, "footprint")
    lib, name = fpid.split(":")
    fp = pcbnew.FootprintLoad(f"{FPDIR}/{lib}.pretty", name)
    fp.SetFPID(pcbnew.LIB_ID(lib, name))
    fp.SetLibDescription("")                      # library description / keywords carry reference URLs
    fp.SetKeywords("")
    fp.SetReference(ref)
    fp.SetValue(value)
    fp.SetPath(pcbnew.KIID_PATH("/" + text_of(c, "tstamps")))
    fp.SetSheetname("/")
    fp.SetSheetfile("sensor_frontend.kicad_sch")
    fp.GetField("Datasheet").SetText("~")
    flags = set()
    for p in sexp.find(c, "property"):
        key = text_of(p, "name")
        if key in ("MPN", "Manufacturer", "Tolerance", "Voltage"):
            fp.SetField(key, text_of(p, "value"))
            fp.GetField(key).SetVisible(False)
        flags.add(key)
    fp.SetDNP("dnp" in flags)
    fp.SetExcludedFromBOM("exclude_from_bom" in flags)
    fp.SetExcludedFromPosFiles("exclude_from_pos_files" in flags)
    x, y, rot, txt = PLACE[ref]
    fp.SetPosition(at(x, y))
    fp.SetOrientationDegrees(rot)
    for pad in fp.Pads():
        net = padnet.get((ref, pad.GetNumber()))
        if net:
            pad.SetNet(nets[net])
    r = fp.Reference()
    if txt is None:
        r.SetVisible(False)
    else:
        r.SetPosition(at(x + txt[0], y + txt[1]))
        r.SetTextAngleDegrees(txt[2])
        r.SetKeepUpright(False)
        r.SetTextSize(pcbnew.VECTOR2I(mm(0.8), mm(0.8)))
        r.SetTextThickness(mm(0.12))
    fp.SetUuid(kiid(ref))
    for kind, items in (("pad", fp.Pads()), ("gr", fp.GraphicalItems()), ("field", fp.GetFields())):
        for k, it in enumerate(items):
            it.SetUuid(kiid(ref, kind, k))
    board.Add(fp)
    footprints[ref] = fp

corners = [(0, 0), (W, 0), (W, H), (0, H)]
for k in range(4):
    s = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(at(*corners[k]))
    s.SetEnd(at(*corners[(k + 1) % 4]))
    s.SetLayer(pcbnew.Edge_Cuts)
    s.SetWidth(mm(0.1))
    s.SetUuid(kiid("edge", k))
    board.Add(s)
for k, (msg, x, y) in enumerate((("12V", 11.6, 10.7), ("GND", 11.6, 16.1), ("5V", 12.0, 26.0), ("SIG", 14.54, 26.0), ("GND", 17.4, 26.0),
                                 ("5V", 49.8, 10.0), ("OUT", 49.8, 12.54), ("GND", 49.8, 15.08))):
    t = pcbnew.PCB_TEXT(board)
    t.SetText(msg)
    t.SetPosition(at(x, y))
    t.SetLayer(pcbnew.F_SilkS)
    t.SetTextSize(pcbnew.VECTOR2I(mm(0.8), mm(0.8)))
    t.SetTextThickness(mm(0.12))
    t.SetUuid(kiid("text", k))
    board.Add(t)

# Routing
pads, keep, terminals = [], [], {}
for ref, fp in footprints.items():
    for pad in fp.Pads():
        bb, c = pad.GetBoundingBox(), pad.GetPosition()
        box = [pcbnew.ToMM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())]
        box = [box[0] - X0, box[1] - Y0, box[2] - X0, box[3] - Y0]
        if not pad.GetNetname():
            m = 0.5 if ref.startswith("FID") else 0.1       # keep the fiducial mask opening and the holes clear
            keep.append((box[0] - m, box[1] - m, box[2] + m, box[3] + m))
            continue
        tht = pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
        layers = (0, 1) if tht else (0,)
        pads.append((pad.GetNetname(), *box, layers))
        cell = (round((pcbnew.ToMM(c.x) - X0) / G), round((pcbnew.ToMM(c.y) - Y0) / G))
        terminals.setdefault(pad.GetNetname(), []).append((ref + "." + pad.GetNumber(), layers, cell))
router = Router(W, H, CLEARANCE, EDGE, VIA, pads, keep)
count = [0]


def emit(net, width, segs, vias):
    for la, ax, ay, bx, by in segs:
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(at(ax, ay))
        t.SetEnd(at(bx, by))
        t.SetWidth(mm(width))
        t.SetLayer(pcbnew.B_Cu if la else pcbnew.F_Cu)
        t.SetNet(nets[net])
        t.SetUuid(kiid("track", count[0]))
        count[0] += 1
        board.Add(t)
    for x, y in vias:
        v = pcbnew.PCB_VIA(board)
        v.SetPosition(at(x, y))
        v.SetWidth(mm(VIA))
        v.SetDrill(mm(DRILL))
        v.SetNet(nets[net])
        v.SetUuid(kiid("via", count[0]))
        count[0] += 1
        board.Add(v)


for name, layers, cell in sorted(terminals["GND"]):      # each SMD ground pad gets its own via to the back-layer pour
    if layers == (0,):
        path = router.search("GND", 0.5 if name != "U1.2" else 0.3, {(0, *cell)}, None)
        width = 0.5 if name != "U1.2" else 0.3
        segs, _ = router.commit("GND", width, path)
        via = (path[-1][1] * G, path[-1][2] * G)
        router.add_via("GND", *via)
        emit("GND", width, segs, [via])
for net, width in ROUTES:
    todo = sorted(terminals[net])
    name, layers, cell = todo.pop(0)
    tree = {(la, *cell) for la in layers}
    while todo:
        goals = {(la, *cell) for _, layers, cell in todo for la in layers}
        path = router.search(net, width, tree, goals)
        if path is None:
            raise SystemExit(f"cannot route {net} to {[t[0] for t in todo]}")
        hit = next(t for t in todo if t[2] == path[-1][1:] and path[-1][0] in t[1])
        todo.remove(hit)
        tree |= set(path) | {(la, *hit[2]) for la in hit[1]}
        emit(net, width, *router.commit(net, width, path))

z = pcbnew.ZONE(board)
z.SetLayer(pcbnew.B_Cu)
z.SetNet(nets["GND"])
z.SetZoneName("GND_BACK")
outline = z.Outline()
outline.NewOutline()
for x, y in ((0.5, 0.5), (W - 0.5, 0.5), (W - 0.5, H - 0.5), (0.5, H - 0.5)):
    outline.Append(at(x, y))
z.SetLocalClearance(mm(ZONE_CLEARANCE))
z.SetMinThickness(mm(0.25))
z.SetThermalReliefGap(mm(0.3))
z.SetThermalReliefSpokeWidth(mm(0.6))
z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
z.SetUuid(kiid("zone", "back"))
board.Add(z)
board.BuildConnectivity()
pcbnew.ZONE_FILLER(board).Fill(board.Zones())
pcbnew.SaveBoard(OUT, board, True)
print("saved", OUT, len(footprints), "footprints", count[0], "tracks and vias")
