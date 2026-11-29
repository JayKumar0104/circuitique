#!/usr/bin/env python3
"""One-off helper that wrote opamp_buffer.kicad_pcb from the exported netlist.

Run with KiCad's bundled Python (it needs the `pcbnew` module):
  <KiCad python> make_board.py KICAD_FOOTPRINT_DIR opamp_buffer.net opamp_buffer.kicad_pcb
Places the footprints on a coarse grid and assigns every pad's net from the
netlist, as KiCad's "Update PCB from Schematic" would. The board is placed but
not routed. Not needed to USE CircuitVerify.
"""
import re
import sys

import pcbnew

FPDIR, NETFILE, OUT = sys.argv[1:4]
text = open(NETFILE).read()

def blocks(s, head):
    """Yield the text of each top-level '(head ...' block (naive balanced-paren scan)."""
    i = 0
    while True:
        i = s.find("(" + head, i)
        if i < 0:
            return
        depth, j = 0, i
        while True:
            if s[j] == "(":
                depth += 1
            elif s[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        yield s[i:j + 1]
        i = j

comps_txt = text[text.index("(components"):text.index("(libparts")]
nets_txt = text[text.index("(nets"):]
comps = []
for b in blocks(comps_txt, "comp\n"):
    ref = re.search(r'\(ref "([^"]+)"\)', b).group(1)
    val = re.search(r'\(value "([^"]*)"\)', b).group(1)
    fp = re.search(r'\(footprint "([^"]+)"\)', b).group(1)
    ts = re.search(r'\(tstamps "([^"]+)"\)\s*\(units', b).group(1)
    comps.append((ref, val, fp, ts))
padnet = {}
for b in blocks(nets_txt, "net\n"):
    name = re.search(r'\(name "([^"]+)"\)', b).group(1)
    for nd in blocks(b, "node"):
        padnet[(re.search(r'\(ref "([^"]+)"', nd).group(1), re.search(r'\(pin "([^"]+)"', nd).group(1))] = name

board = pcbnew.BOARD()
netitems = {}
def net(name):
    if name not in netitems:
        n = pcbnew.NETINFO_ITEM(board, name)
        board.Add(n)
        netitems[name] = n
    return netitems[name]

mm = pcbnew.FromMM
cols = 4
for k, (ref, val, fpid, ts) in enumerate(sorted(comps)):
    lib, name = fpid.split(":")
    fp = pcbnew.FootprintLoad(f"{FPDIR}/{lib}.pretty", name)
    fp.SetFPID(pcbnew.LIB_ID(lib, name))
    fp.SetLibDescription("")   # drop library description / keywords (they carry reference URLs)
    fp.SetKeywords("")
    fp.SetReference(ref)
    fp.SetValue(val)
    fp.SetPath(pcbnew.KIID_PATH("/" + ts))   # link to the schematic symbol, as Update PCB from Schematic does
    fp.SetPosition(pcbnew.VECTOR2I(mm(20 + 12 * (k % cols)), mm(20 + 14 * (k // cols))))
    for pad in fp.Pads():
        nm = padnet.get((ref, pad.GetNumber()))
        if nm:
            pad.SetNet(net(nm))
    board.Add(fp)

x0, y0, x1, y1 = mm(10), mm(10), mm(70), mm(60)
for (a, b, c, d) in [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]:
    s = pcbnew.PCB_SHAPE(board)
    s.SetShape(pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(pcbnew.VECTOR2I(a, b))
    s.SetEnd(pcbnew.VECTOR2I(c, d))
    s.SetLayer(pcbnew.Edge_Cuts)
    s.SetWidth(mm(0.1))
    board.Add(s)
pcbnew.SaveBoard(OUT, board, True)
print("saved", OUT, len(comps), "footprints", len(netitems), "nets")
