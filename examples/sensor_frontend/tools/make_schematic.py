#!/usr/bin/env python3
"""Write sensor_frontend.kicad_sch (KiCad 10 format).

Reads the stock KiCad symbol libraries from a local KiCad installation and places the parts with short wire stubs,
net labels and power symbols. UUIDs are derived from names, so the output is reproducible. Not needed to USE Circuitique.

Usage: make_schematic.py KICAD_SYMBOL_DIR OUT.kicad_sch
"""
import copy
import math
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "src")]
from circuitique import sexp  # noqa: E402
from design import DNP, NOT_IN_BOM, NOT_IN_POS, PARTS  # noqa: E402

NS = uuid.UUID("3b0b4b0e-5f0c-4b57-9a0e-51c1f2a0d7c4")


def uid(*parts):
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


SYMDIR, OUT = sys.argv[1], sys.argv[2]
PROJECT, ROOT = "sensor_frontend", uid("root")
_libs, used, body = {}, {}, []


def libsym(key):
    """Library symbol as a self-contained node: an `extends` symbol is flattened onto its parent."""
    lib, name = key.split(":")
    if lib not in _libs:
        _libs[lib] = {sexp.uq(s[1]): s for s in sexp.find(sexp.parse(open(f"{SYMDIR}/{lib}.kicad_sym").read()), "symbol")}
    sym = copy.deepcopy(_libs[lib][name])
    ext = sexp.find1(sym, "extends")
    if not ext:
        return sym
    parent = libsym(f"{lib}:{sexp.uq(ext[1])}")
    base, props = sexp.uq(parent[1]), {sexp.uq(p[1]): p for p in sexp.find(sym, "property")}
    out = [parent[0], f'"{name}"']
    for x in parent[2:]:
        if isinstance(x, list) and x[0] == "property":
            x = props.pop(sexp.uq(x[1]), x)
        elif isinstance(x, list) and x[0] == "symbol":
            x[1] = '"' + sexp.uq(x[1]).replace(base, name, 1) + '"'
        out.append(x)
    at = max(i for i, x in enumerate(out) if isinstance(x, list) and x[0] == "property") + 1
    return out[:at] + list(props.values()) + out[at:]


def need(key):
    if key not in used:
        s = libsym(key)
        for p in sexp.find(s, "property"):      # do not embed datasheet links from the stock library
            if sexp.uq(p[1]) == "Datasheet" and sexp.uq(p[2]).startswith("http"):
                p[2] = '"~"'
        s[1] = f'"{key}"'
        used[key] = s
    return used[key]


def pins(node, out=None):
    """pin number -> (x, y, angle) in library coordinates (y up)."""
    out = {} if out is None else out
    for x in node:
        if isinstance(x, list):
            if x and x[0] == "pin":
                a = sexp.find1(x, "at")
                out[sexp.uq(sexp.find1(x, "number")[1])] = (float(a[1]), float(a[2]), float(a[3]))
            else:
                pins(x, out)
    return out


def dump(n, ind=0):
    if not isinstance(n, list):
        return n
    if all(not isinstance(x, list) for x in n):
        return "(" + " ".join(n) + ")"
    i = 1
    while i < len(n) and not isinstance(n[i], list):
        i += 1
    s = "(" + " ".join(n[:i])
    for x in n[i:]:
        s += "\n" + "\t" * (ind + 1) + dump(x, ind + 1)
    return s + "\n" + "\t" * ind + ")"


def fmt(v):
    return ("%.4f" % v).rstrip("0").rstrip(".") or "0"


def yn(b):
    return "yes" if b else "no"


def prop(name, val, x, y, hide=False, just=None, ang=0):
    eff = ["effects", ["font", ["size", "1.27", "1.27"]]] + ([["justify", just]] if just else [])
    return ["property", f'"{name}"', f'"{val}"', ["at", fmt(x), fmt(y), str(ang)]] + ([["hide", "yes"]] if hide else []) + [eff]


def place(ref, key, x, y, rot, value, footprint="", fields=(), power=False, text=(2.54, -1.27, "left"), mirror=False):
    """Place a symbol; return {pin: (x, y, outward direction as sheet dx, dy)}."""
    pp, th, ends = pins(need(key)), math.radians(rot), {}
    for num, (px, py, pa) in pp.items():
        rx, ry = px * math.cos(th) - py * math.sin(th), px * math.sin(th) + py * math.cos(th)
        out = th + math.radians(pa + 180)
        if mirror:                              # about the vertical axis; used only with rot 0
            rx, out = -rx, math.pi - out
        ends[num] = (round(x + rx, 4), round(y - ry, 4), round(math.cos(out)), -round(math.sin(out)))
    tx, ty, tj = text
    ta = rot % 180                              # keeps the text horizontal for rotated symbols
    n = ["symbol", ["lib_id", f'"{key}"'], ["at", fmt(x), fmt(y), str(rot)]] + ([["mirror", "y"]] if mirror else []) + [["unit", "1"], ["exclude_from_sim", "no"],
         ["in_bom", yn(not power and ref not in NOT_IN_BOM)], ["on_board", yn(not power)],
         ["in_pos_files", yn(ref not in NOT_IN_POS)], ["dnp", yn(ref in DNP)], ["uuid", f'"{uid(ref)}"'],
         prop("Reference", ref, x + tx, y + ty, power, tj, ta),
         prop("Value", value, x + tx, y + ty + 2.54, value == "PWR_FLAG", tj, ta) if not power else
         prop("Value", value, x, y + (4.5 if value == "GND" else -3.8), value == "PWR_FLAG"),
         prop("Footprint", footprint, x, y, True), prop("Datasheet", "~", x, y, True)]
    n += [prop(k, v, x, y, True) for k, v in dict(fields).items()]
    n += [["pin", f'"{num}"', ["uuid", f'"{uid(ref, num)}"']] for num in pp]
    n.append(["instances", ["project", f'"{PROJECT}"', ["path", f'"/{ROOT}"', ["reference", f'"{ref}"'], ["unit", "1"]]]])
    body.append(n)
    return ends


def wire(a, b):
    body.append(["wire", ["pts", ["xy", fmt(a[0]), fmt(a[1])], ["xy", fmt(b[0]), fmt(b[1])]],
                 ["stroke", ["width", "0"], ["type", "default"]], ["uuid", f'"{uid("wire", a, b)}"']])


def label(net, x, y, dx, dy):
    ang, just = {(1, 0): (0, "left"), (-1, 0): (180, "right"), (0, -1): (90, "left"), (0, 1): (270, "right")}[(dx, dy)]
    body.append(["label", f'"{net}"', ["at", fmt(x), fmt(y), str(ang)],
                 ["effects", ["font", ["size", "1.27", "1.27"]], ["justify", just, "bottom"]],
                 ["uuid", f'"{uid("label", net, x, y)}"']])


_count = [0]


def power(net, x, y):
    _count[0] += 1
    place(f"#PWR{_count[0]:02d}", "power:" + net, x, y, 0, net, power=True)


def part(ref, x, y, rot, nets, text=(2.54, -1.27, "left"), mirror=False):
    key, value, footprint, fields = PARTS[ref]
    ends = place(ref, key, x, y, rot, value, footprint, fields, text=text, mirror=mirror)
    for num, net in nets.items():
        px, py, dx, dy = ends[num]
        ex, ey = round(px + 2.54 * dx, 4), round(py + 2.54 * dy, 4)
        wire((px, py), (ex, ey))
        if net in ("GND", "+5V"):
            power(net, ex, ey)
        else:
            label(net, ex, ey, dx, dy)
    return ends


def heading(text, x, y):
    body.append(["text", f'"{text}"', ["exclude_from_sim", "no"], ["at", fmt(x), fmt(y), "0"],
                 ["effects", ["font", ["size", "2", "2"], ["thickness", "0.3"], ["bold", "yes"]], ["justify", "left", "bottom"]],
                 ["uuid", f'"{uid("text", text)}"']])


H, ABOVE = 90, (-1.27, -5.08, "left")
heading("Input, reverse protection, 5 V regulator", 25.4, 27.94)
part("J1", 33.02, 50.8, 0, {"1": "VIN_12V", "2": "GND"}, (2.54, -7.62, "left"), mirror=True)
part("D1", 66.04, 50.8, 180, {"2": "VIN_12V", "1": "VIN_PROT"}, ABOVE)
part("C1", 88.9, 58.42, 0, {"1": "VIN_PROT", "2": "GND"})
part("U2", 121.92, 50.8, 0, {"1": "GND", "2": "+5V", "3": "VIN_PROT"}, (-5.08, -8.89, "left"))
part("C2", 152.4, 58.42, 0, {"1": "+5V", "2": "GND"})
part("R5", 190.5, 48.26, 0, {"1": "+5V", "2": "LED_A"})
part("D2", 190.5, 78.74, H, {"2": "LED_A", "1": "GND"}, (3.81, -1.27, "right"))
for k, (net, x) in enumerate((("VIN_PROT", 220.98), ("GND", 241.3)), 1):
    fx, fy, _, _ = place(f"#FLG{k:02d}", "power:PWR_FLAG", x, 50.8, 0, "PWR_FLAG", power=True)["1"]
    if net == "GND":
        power(net, fx, fy)
    else:
        wire((fx, fy), (fx + 2.54, fy))
        label(net, fx + 2.54, fy, 1, 0)

heading("Sensor input, 1.59 kHz low pass, gain 2, output", 25.4, 93.98)
part("J2", 33.02, 116.84, 0, {"1": "+5V", "2": "SENSOR", "3": "GND"}, (2.54, -10.16, "left"), mirror=True)
part("R1", 71.12, 116.84, H, {"1": "SENSOR", "2": "SENSOR_FILT"}, ABOVE)
part("C3", 99.06, 124.46, 0, {"1": "SENSOR_FILT", "2": "GND"})
part("R6", 119.38, 124.46, 0, {"1": "SENSOR_FILT", "2": "GND"})
part("U1", 147.32, 116.84, 0, {"1": "AMP_OUT", "2": "GND", "3": "SENSOR_FILT", "4": "FB", "5": "+5V"}, (5.08, -8.89, "left"))
part("C4", 180.34, 111.76, 0, {"1": "+5V", "2": "GND"})
part("R3", 147.32, 152.4, 270, {"1": "FB", "2": "AMP_OUT"}, ABOVE)
part("R2", 114.3, 157.48, 0, {"1": "FB", "2": "GND"})
part("R4", 208.28, 116.84, H, {"1": "AMP_OUT", "2": "OUT"}, ABOVE)
part("C5", 231.14, 124.46, 0, {"1": "OUT", "2": "GND"})
part("J3", 261.62, 116.84, 0, {"1": "+5V", "2": "OUT", "3": "GND"}, (-2.54, -10.16, "left"))

heading("Mechanical", 25.4, 172.72)
for k, ref in enumerate(("H1", "H2", "FID1", "FID2")):
    part(ref, 33.02 + 25.4 * k, 182.88, 0, {}, (3.81, -1.27, "left"))

top = ["kicad_sch", ["version", "20260306"], ["generator", '"circuitique_example_script"'], ["generator_version", '"1"'],
       ["uuid", f'"{ROOT}"'], ["paper", '"A4"'], ["title_block", ["title", '"Sensor front end example"'],
       ["comment", "1", '"Circuitique example only - not validated hardware"']],
       ["lib_symbols"] + list(used.values())] + body + [["sheet_instances", ["path", '"/"', ["page", '"1"']]], ["embedded_fonts", "no"]]
open(OUT, "w").write(dump(top) + "\n")
print("wrote", OUT, len(body), "items")
