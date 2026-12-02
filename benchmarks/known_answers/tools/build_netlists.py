#!/usr/bin/env python3
"""Write a KiCad 10 schematic per case (stock symbols read from the local KiCad installation, plus a small project
library for the op-amp symbols drawn for these cases) and export its netlist with kicad-cli.

Usage: build_netlists.py WORKDIR
Output: WORKDIR/build/<case>/ (schematic, project, library table, raw export) and WORKDIR/build/<case>/<file>.net
(the normalised netlist that is copied into the case).
"""
import copy
import math
import os
import re
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sx  # noqa: E402
from circuits import CASES, POWER_NETS  # noqa: E402

WORK = os.path.abspath(sys.argv[1])
SYMDIR = "/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols"
KICAD_CLI = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
NS = uuid.UUID("3b0c8f4e-5d0e-4c55-9f1d-6a1f6f0c2b71")


def uid(*parts):
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


_libs = {}


def lib_nodes(lib):
    if lib not in _libs:
        root = sx.parse(open(f"{SYMDIR}/{lib}.kicad_sym").read())
        _libs[lib] = {sx.uq(s[1]): s for s in sx.find(root, "symbol")}
    return _libs[lib]


def flatten(lib, name):
    """A stock symbol with `extends` resolved, as KiCad embeds it in a schematic (name without library prefix)."""
    syms = lib_nodes(lib)
    node = copy.deepcopy(syms[name])
    ext = sx.find1(node, "extends")
    if not ext:
        return node
    parent = flatten(lib, sx.uq(ext[1]))
    pname = sx.uq(parent[1])
    child_props = [p for p in sx.find(node, "property")]
    cprops = {sx.uq(p[1]): p for p in child_props}
    out = ["symbol", sx.q(name)]
    seen = set()
    last_prop = None
    for item in parent[2:]:
        if isinstance(item, list) and item[0] == "property":
            pn = sx.uq(item[1])
            out.append(copy.deepcopy(cprops.get(pn, item)))
            seen.add(pn)
            last_prop = len(out)
        elif isinstance(item, list) and item[0] == "symbol":
            un = sx.uq(item[1])
            assert un.startswith(pname + "_"), un
            new = copy.deepcopy(item)
            new[1] = sx.q(name + un[len(pname):])
            out.append(new)
        else:
            out.append(copy.deepcopy(item))
    extra = [copy.deepcopy(p) for p in child_props if sx.uq(p[1]) not in seen]
    out[last_prop:last_prop] = extra
    return out


def strip_datasheet(node):
    for p in sx.find(node, "property"):
        if sx.uq(p[1]) == "Datasheet" and sx.uq(p[2]).startswith("http"):
            p[2] = '"~"'
    return node


def rename_units(node, old, new):
    for s in sx.find(node, "symbol"):
        un = sx.uq(s[1])
        assert un.startswith(old + "_"), un
        s[1] = sx.q(new + un[len(old):])


def set_prop(node, name, value):
    for p in sx.find(node, "property"):
        if sx.uq(p[1]) == name:
            p[2] = sx.q(value)
            return
    raise KeyError(name)


def all_pins(node):
    out = []

    def walk(n):
        for x in n:
            if isinstance(x, list):
                if x and x[0] == "pin":
                    out.append(x)
                else:
                    walk(x)
    walk(node)
    return out


# Op-amp symbols drawn for these cases: the MCP6001R outline and pin numbers, different pin types / names.
# number -> (type, name) ; MCP6001R: 1 output, 2 V+, 3 +, 4 -, 5 V-
CUSTOM = {
    "OPAMP5_PASSIVE": ("Op amp, 5 pins, all pins passive", {
        "1": ("passive", ""), "2": ("passive", "V+"), "3": ("passive", "+"), "4": ("passive", "-"), "5": ("passive", "V-")}),
    "OPAMP5_NAMES": ("Op amp, 5 pins, named pins of unspecified type", {
        "1": ("unspecified", "OUT"), "2": ("unspecified", "VDD"), "3": ("unspecified", "IN+"),
        "4": ("unspecified", "IN-"), "5": ("unspecified", "VSS")}),
    "OPAMP5_BARE": ("Op amp, 5 pins, numbers only", {
        "1": ("passive", ""), "2": ("passive", ""), "3": ("passive", ""), "4": ("passive", ""), "5": ("passive", "")}),
    "IDEAL_OPAMP": ("Ideal op amp for teaching circuits (simulation only)", {
        "1": ("output", ""), "2": ("power_in", "V+"), "3": ("input", "+"), "4": ("input", "-"), "5": ("power_in", "V-")}),
}


def custom_symbol(name):
    desc, pins = CUSTOM[name]
    node = strip_datasheet(flatten("Amplifier_Operational", "MCP6001R"))
    node[1] = sx.q(name)
    rename_units(node, "MCP6001R", name)
    set_prop(node, "Value", name)
    set_prop(node, "Description", desc)
    set_prop(node, "Datasheet", "~")
    for p in all_pins(node):
        num = sx.uq(sx.find1(p, "number")[1])
        typ, pname = pins[num]
        p[1] = typ
        sx.find1(p, "name")[1] = sx.q(pname)
    return node


def project_library():
    root = ["kicad_symbol_lib", ["version", "20251024"], ["generator", '"kicad_symbol_editor"'],
            ["generator_version", '"10.0"']]
    root += [custom_symbol(n) for n in CUSTOM]
    return sx.dump(root) + "\n"


def embedded(lib, sym):
    if lib == "project_symbols":
        node = custom_symbol(sym)
    else:
        node = strip_datasheet(flatten(lib, sym))
    node[1] = sx.q(f"{lib}:{sym}")
    return node


def pin_positions(node):
    out = {}
    for p in all_pins(node):
        a = sx.find1(p, "at")
        out[sx.uq(sx.find1(p, "number")[1])] = (float(a[1]), float(a[2]))
    return out


def fmt(v):
    s = ("%.4f" % v).rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


EFF = lambda hide=False: ["effects", ["font", ["size", "1.27", "1.27"]]] + ([["hide", "yes"]] if hide else [])


def prop(name, val, x, y, hide=False):
    return ["property", sx.q(name), sx.q(val), ["at", fmt(x), fmt(y), "0"], EFF(hide)]


def build_schematic(case, spec):
    root = uid(case, "root")
    proj = spec["file"]
    used = {}
    body = []
    pwr = [0]

    def need(lib, sym):
        key = f"{lib}:{sym}"
        if key not in used:
            used[key] = embedded(lib, sym)
        return used[key]

    def place(ref, lib, sym, x, y, value, footprint, fields, power=False):
        node = need(lib, sym)
        pp = pin_positions(node)
        ends = {num: (round(x + px, 4), round(y - py, 4)) for num, (px, py) in pp.items()}
        n = ["symbol", ["lib_id", sx.q(f"{lib}:{sym}")], ["at", fmt(x), fmt(y), "0"], ["unit", "1"],
             ["exclude_from_sim", "no"], ["in_bom", "no" if power else "yes"], ["on_board", "no" if power else "yes"],
             ["dnp", "no"], ["uuid", sx.q(uid(case, ref))],
             prop("Reference", ref, x + 3, y - 2.54, hide=power),
             prop("Value", value, x + 3, y),
             prop("Footprint", footprint, x, y, hide=True),
             prop("Datasheet", "~", x, y, hide=True)]
        for k, v in fields.items():
            n.append(prop(k, v, x, y, hide=True))
        for num in pp:
            n.append(["pin", sx.q(num), ["uuid", sx.q(uid(case, ref, num))]])
        n.append(["instances", ["project", sx.q(proj), ["path", sx.q("/" + root), ["reference", sx.q(ref)],
                                                         ["unit", "1"]]]])
        body.append(n)
        return ends

    def label(net, pos):
        body.append(["label", sx.q(net), ["at", fmt(pos[0]), fmt(pos[1]), "0"], ["fields_autoplaced", "yes"],
                     ["effects", ["font", ["size", "1.27", "1.27"]], ["justify", "left", "bottom"]],
                     ["uuid", sx.q(uid(case, "label", net, pos))]])

    def power(net, pos):
        pwr[0] += 1
        place(f"#PWR{pwr[0]:02d}", "power", net, pos[0], pos[1], net, "", {}, power=True)

    for i, part in enumerate(spec["parts"]):
        x = 50.8 + (i % 5) * 50.8
        y = 50.8 + (i // 5) * 50.8
        ends = place(part["ref"], part["lib"], part["sym"], x, y, part["value"], part["fp"], part["fields"])
        assert set(ends) == set(part["pins"]), (case, part["ref"], sorted(ends), sorted(part["pins"]))
        for num, net in part["pins"].items():
            if net is None:
                continue
            if net in POWER_NETS:
                power(net, ends[num])
            else:
                label(net, ends[num])

    top = ["kicad_sch", ["version", "20260306"], ["generator", '"eeschema"'], ["generator_version", '"10.0"'],
           ["uuid", sx.q(root)], ["paper", '"A3"'],
           ["title_block", ["title", sx.q(case)], ["comment", "1", '"Known-answer test case - not validated hardware"']],
           ["lib_symbols"] + list(used.values())] + body + [["sheet_instances", ["path", '"/"', ["page", '"1"']]],
                                                             ["embedded_fonts", "no"]]
    return sx.dump(top) + "\n", any(p["lib"] == "project_symbols" for p in spec["parts"])


SYM_TABLE = """(sym_lib_table
\t(version 7)
\t(lib (name "project_symbols") (type "KiCad") (uri "${KIPRJMOD}/project_symbols.kicad_sym") (options "") (descr "Op-amp symbols drawn for this project"))
)
"""


def main():
    env = dict(os.environ, KICAD_CONFIG_HOME=os.path.join(WORK, "kcfg"), PYTHONDONTWRITEBYTECODE="1",
               ACC_TOKEN="ACC_known_Lo9m_build")
    lib_text = project_library()
    for case, spec in CASES.items():
        out = os.path.join(WORK, "build", case)
        os.makedirs(out, exist_ok=True)
        sch, custom = build_schematic(case, spec)
        f = spec["file"]
        open(os.path.join(out, f + ".kicad_sch"), "w").write(sch)
        open(os.path.join(out, f + ".kicad_pro"), "w").write('{"meta":{"filename":"%s.kicad_pro","version":3}}\n' % f)
        if custom:
            open(os.path.join(out, "sym-lib-table"), "w").write(SYM_TABLE)
            open(os.path.join(out, "project_symbols.kicad_sym"), "w").write(lib_text)
        raw = os.path.join(out, f + ".net.raw")
        r = subprocess.run([KICAD_CLI, "sch", "export", "netlist", "--format", "kicadsexpr", "-o", raw,
                            os.path.join(out, f + ".kicad_sch")], env=env, capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not os.path.exists(raw):
            print(case, "EXPORT FAILED", r.returncode, r.stdout, r.stderr)
            sys.exit(1)
        s = open(raw).read()
        n_src = len(re.findall(r'\(source "[^"]*"\)', s))
        s = re.sub(r'\(source "[^"]*"\)', '(source "%s.kicad_sch")' % f, s)
        s = re.sub(r'\(date "[^"]*"\)', '(date "normalised")', s, count=1)
        open(os.path.join(out, f + ".net"), "w").write(s)
        print(f"{case}: exported ({n_src} source records normalised){' [project library]' if custom else ''}")


if __name__ == "__main__":
    main()
