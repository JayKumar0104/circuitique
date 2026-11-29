#!/usr/bin/env python3
"""One-off helper that wrote opamp_buffer.kicad_sch (KiCad 10 format).

Not needed to USE CircuitVerify or to regenerate the netlist. It reads the stock
KiCad symbol libraries from a local KiCad installation (nothing is copied into
this repository except what KiCad itself embeds in a schematic file) and places
the parts with net labels / power symbols at their pin ends.

Usage: make_schematic.py KICAD_SYMBOL_DIR OUT.kicad_sch
After running, `kicad-cli sch upgrade` normalises the file to the installed KiCad.
"""
import math
import sys
import uuid

sys.path.insert(0, __file__.rsplit("/examples/", 1)[0] + "/src")
from circuitverify import sexp  # noqa: E402

NS = uuid.UUID("6d1f3a52-0a6e-4c0e-9d52-7a0d2a3e91aa")
def uid(*parts):
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))

SYMDIR, OUT = sys.argv[1], sys.argv[2]
_libs = {}
def libsym(lib, name):
    if lib not in _libs:
        _libs[lib] = sexp.parse(open(f"{SYMDIR}/{lib}.kicad_sym").read())
    for s in sexp.find(_libs[lib], "symbol"):
        if sexp.uq(s[1]) == name:
            return s
    raise KeyError((lib, name))

def pins(sym):
    out = {}
    def walk(n):
        for x in n:
            if isinstance(x, list):
                if x and x[0] == "pin":
                    num = sexp.uq(sexp.find1(x, "number")[1])
                    a = sexp.find1(x, "at")
                    out[num] = (float(a[1]), float(a[2]))
                else:
                    walk(x)
    walk(sym)
    return out

def dump(n, ind=0):
    if not isinstance(n, list):
        return n
    if all(not isinstance(x, list) for x in n):
        return "(" + " ".join(n) + ")"
    s = "(" + n[0]
    i = 1
    while i < len(n) and not isinstance(n[i], list):
        s += " " + n[i]; i += 1
    for x in n[i:]:
        s += "\n" + "\t" * (ind + 1) + dump(x, ind + 1)
    return s + "\n" + "\t" * ind + ")"

def fmt(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")

ROOT = uid("root")
PROJECT = "opamp_buffer"
used_libs = {}   # "Lib:Name" -> sym node
body = []        # emitted items

def need(lib, name):
    key = f"{lib}:{name}"
    if key not in used_libs:
        s = libsym(lib, name)
        if sexp.find1(s, "extends"):
            raise SystemExit(f"{key} extends another symbol; pick a self-contained one")
        s = [s[0], '"' + key + '"'] + s[2:]
        for prop_node in sexp.find(s, "property"):          # do not embed datasheet links from the stock library
            if sexp.uq(prop_node[1]) == "Datasheet" and sexp.uq(prop_node[2]).startswith("http"):
                prop_node[2] = '"~"'
        used_libs[key] = s
    return key

EFF = lambda hide=False: ["effects", ["font", ["size", "1.27", "1.27"]]] + ([["hide", "yes"]] if hide else [])

def prop(name, val, x, y, hide=False):
    return ["property", f'"{name}"', f'"{val}"', ["at", fmt(x), fmt(y), "0"], EFF(hide)]

def place(ref, lib, name, x, y, rot, value, footprint, *, power=False, refprefix=None):
    key = need(lib, name)
    s = libsym(lib, name)
    pp = pins(s)
    th = math.radians(rot)
    ends = {}
    for num, (px, py) in pp.items():
        rx = px * math.cos(th) - py * math.sin(th)
        ry = px * math.sin(th) + py * math.cos(th)
        ends[num] = (round(x + rx, 4), round(y - ry, 4))
    n = ["symbol", ["lib_id", f'"{key}"'], ["at", fmt(x), fmt(y), str(rot)], ["unit", "1"],
         ["exclude_from_sim", "no"], ["in_bom", "no" if power else "yes"], ["on_board", "no" if power else "yes"],
         ["dnp", "no"], ["uuid", f'"{uid(ref)}"'],
         prop("Reference", ref, x + 3, y - 2.54, hide=power),
         prop("Value", value, x + 3, y, hide=power and False),
         prop("Footprint", footprint, x, y, hide=True),
         prop("Datasheet", "~", x, y, hide=True)]
    for num in pp:
        n.append(["pin", f'"{num}"', ["uuid", f'"{uid(ref, num)}"']])
    n.append(["instances", ["project", f'"{PROJECT}"', ["path", f'"/{ROOT}"', ["reference", f'"{ref}"'], ["unit", "1"]]]])
    body.append(n)
    return ends

def label(net, pos, angle=0):
    body.append(["label", f'"{net}"', ["at", fmt(pos[0]), fmt(pos[1]), str(angle)], ["fields_autoplaced", "yes"],
                 ["effects", ["font", ["size", "1.27", "1.27"]], ["justify", "left", "bottom"]],
                 ["uuid", f'"{uid("label", net, pos)}"']])

_pw = [0]
def power(net, pos):
    _pw[0] += 1
    sym = {"GND": "GND", "+5V": "+5V"}[net]
    place(f"#PWR{_pw[0]:02d}", "power", sym, pos[0], pos[1], 0, net, "", power=True)

def connect(ends, mapping, vertical_up_pins=()):
    for num, net in mapping.items():
        if net in ("GND", "+5V"):
            power(net, ends[num])
        else:
            label(net, ends[num], 90)

R, C = "Resistor_SMD:R_0603_1608Metric", "Capacitor_SMD:C_0603_1608Metric"
C_COUPLE = "Capacitor_SMD:C_0805_2012Metric"
HDR3, HDR2 = "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"

# Connectors
connect(place("J1", "Connector_Generic", "Conn_01x03", 40.64, 50.8, 0, "Conn_01x03", HDR3), {"1": "SIG_IN", "2": "GND", "3": "+5V"})
connect(place("J2", "Connector_Generic", "Conn_01x02", 40.64, 101.6, 0, "Conn_01x02", HDR2), {"1": "OUT", "2": "GND"})
# Input RC filter: R1 horizontal (pin1 left), C1 vertical to ground, C3 horizontal coupling
connect(place("R1", "Device", "R", 76.2, 50.8, 90, "10k", R), {"1": "SIG_IN", "2": "FILT"})
connect(place("C1", "Device", "C", 101.6, 50.8, 0, "10nF", C), {"1": "FILT", "2": "GND"})
connect(place("C3", "Device", "C", 127, 50.8, 90, "1uF", C_COUPLE), {"1": "FILT", "2": "INP"})
connect(place("R4", "Device", "R", 152.4, 50.8, 90, "100k", R), {"1": "INP", "2": "VBIAS"})
# Bias divider
connect(place("R2", "Device", "R", 76.2, 101.6, 0, "100k", R), {"1": "+5V", "2": "VBIAS"})
connect(place("R3", "Device", "R", 101.6, 101.6, 0, "100k", R), {"1": "VBIAS", "2": "GND"})
connect(place("C2", "Device", "C", 127, 101.6, 0, "100nF", C), {"1": "VBIAS", "2": "GND"})
# Op-amp buffer and decoupling
connect(place("U1", "Amplifier_Operational", "MCP6001R", 190.5, 101.6, 0, "MCP6001R", "Package_TO_SOT_SMD:SOT-23-5"),
        {"1": "OUT", "2": "+5V", "3": "INP", "4": "OUT", "5": "GND"})
connect(place("C4", "Device", "C", 228.6, 101.6, 0, "100nF", C), {"1": "+5V", "2": "GND"})
# Power flags (ERC: power input pins need a driven net)
fe = place("#FLG01", "power", "PWR_FLAG", 40.64, 76.2, 0, "PWR_FLAG", "", power=True)
power("+5V", fe["1"])
fe = place("#FLG02", "power", "PWR_FLAG", 55.88, 76.2, 0, "PWR_FLAG", "", power=True)
power("GND", fe["1"])

top = ["kicad_sch", ["version", "20260306"], ["generator", '"circuitverify_example_script"'], ["generator_version", '"1"'],
       ["uuid", f'"{ROOT}"'], ["paper", '"A4"'], ["title_block", ["title", '"Op-amp buffer example"'],
       ["comment", "1", '"CircuitVerify example only - not validated hardware"']],
       ["lib_symbols"] + list(used_libs.values())] + body + [["sheet_instances", ["path", '"/"', ["page", '"1"']]]]
txt = dump(top)
open(OUT, "w").write(txt + "\n")
print("wrote", OUT, len(body), "items")
