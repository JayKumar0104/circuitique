#!/usr/bin/env python3
"""Write fab/assembly_pos.csv: body-centre placement data of the populated parts, in the board frame.

Positions and rotations are read from the board; the pin-1 to body-centre offsets are those of DESCRIPTION.md section 5
(footprint frame, y down, rotation 0). Not needed to USE Circuitique.

Usage: make_assembly_pos.py sensor_frontend.kicad_pcb fab/assembly_pos.csv
"""
import csv
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from circuitique import sexp  # noqa: E402

BODY_OFFSET = {"J1": (2.54, -0.30), "J2": (0.0, 2.54), "J3": (4.86, 2.54)}


def num(v):
    return f"{round(v, 4) + 0:.4f}"


board = sexp.parse(open(sys.argv[1]).read())
aux = sexp.find1(sexp.find1(board, "setup"), "aux_axis_origin")
ox, oy = float(aux[1]), float(aux[2])
rows = []
for fp in sexp.find(board, "footprint"):
    attr = sexp.find1(fp, "attr") or []
    if "dnp" in attr or "exclude_from_bom" in attr:
        continue
    prop = {sexp.uq(p[1]): sexp.uq(p[2]) for p in sexp.find(fp, "property")}
    at = [float(v) for v in sexp.find1(fp, "at")[1:]]
    rot = at[2] if len(at) > 2 else 0.0
    dx, dy = BODY_OFFSET.get(prop["Reference"], (0.0, 0.0))
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    side = "top" if sexp.uq(sexp.find1(fp, "layer")[1]) == "F.Cu" else "bottom"
    rows.append((prop["Reference"], prop["Value"], sexp.uq(fp[1]).split(":")[1],
                 num(at[0] - ox + dx * c + dy * s), num(oy - at[1] + dx * s - dy * c), f"{rot % 360:.2f}", side))
with open(sys.argv[2], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["Designator", "Value", "Package", "Mid X", "Mid Y", "Rotation", "Layer"])
    w.writerows(sorted(rows))
