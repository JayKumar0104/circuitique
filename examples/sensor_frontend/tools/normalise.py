#!/usr/bin/env python3
"""Replace the run-specific header fields of KiCad exports (dates, version, schematic path) with fixed text, in place.

Usage: normalise.py BUILD_DIR
"""
import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])
DATE = "2000-01-01T00:00:00+00:00"       # placeholder; Gerber and Excellon readers expect a valid date here
ISO = r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[+-]\d\d:?\d\d|Z)?"
VERSION = r"\b10\.0\.\d+\b"

net = ROOT / "sensor_frontend.net"
s = re.sub(r'\(source "[^"]*"\)', '(source "sensor_frontend.kicad_sch")', net.read_text(), count=1)
net.write_text(re.sub(r'\(date "[^"]*"\)', '(date "normalised")', s, count=1))
for f in [*(ROOT / "fab/gerbers").iterdir(), ROOT / "fab/board.ipc"]:
    s = f.read_bytes().decode("utf-8").replace("\r\n", "\n")
    s = re.sub(ISO, DATE, s)
    s = re.sub(VERSION, "10.0", s)
    f.write_bytes(s.encode("utf-8"))
