#!/usr/bin/env python3
"""Read each exported netlist back and compare it with tools/circuits.py: same parts, values, footprints, symbol
library:part, fields, and the same grouping of pins into nets (an unconnected pin must be alone on its net).

Usage: check_netlists.py WORKDIR [--plant]   (--plant changes one spec entry first, to show a difference is found)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sx  # noqa: E402
from circuits import CASES  # noqa: E402


def read_netlist(path):
    root = sx.parse(open(path).read())
    comps = {}
    for c in sx.find(sx.find1(root, "components"), "comp"):
        ref = sx.uq(sx.find1(c, "ref")[1])
        ls = sx.find1(c, "libsource")
        fields = {}
        for f in sx.find(sx.find1(c, "fields"), "field"):
            name = sx.uq(sx.find1(f, "name")[1])
            vals = [x for x in f[2:] if not isinstance(x, list)]
            fields[name] = sx.uq(vals[0]) if vals else ""
        comps[ref] = dict(value=sx.uq(sx.find1(c, "value")[1]), fp=sx.uq(sx.find1(c, "footprint")[1]),
                          lib=sx.uq(sx.find1(ls, "lib")[1]), sym=sx.uq(sx.find1(ls, "part")[1]), fields=fields)
    nets = {}
    for n in sx.find(sx.find1(root, "nets"), "net"):
        name = sx.uq(sx.find1(n, "name")[1])
        nets[name] = frozenset(f'{sx.uq(sx.find1(x, "ref")[1])}.{sx.uq(sx.find1(x, "pin")[1])}'
                               for x in sx.find(n, "node"))
    libs = {sx.uq(sx.find1(lb, "logical")[1]): sx.uq(sx.find1(lb, "uri")[1])
            for lb in sx.find(sx.find1(root, "libraries"), "library")}
    return comps, nets, libs


def spec_groups(parts):
    groups = {}
    single = []
    for p in parts:
        for num, net in p["pins"].items():
            if net is None:
                single.append(frozenset([f'{p["ref"]}.{num}']))
            else:
                groups.setdefault(net, set()).add(f'{p["ref"]}.{num}')
    return {frozenset(g) for g in groups.values()} | set(single), groups


def check(case, spec, work):
    path = os.path.join(work, "build", case, spec["file"] + ".net")
    comps, nets, libs = read_netlist(path)
    errs = []
    want = {p["ref"]: p for p in spec["parts"]}
    if set(comps) != set(want):
        errs.append(f"parts differ: {sorted(set(comps) ^ set(want))}")
    for ref, p in want.items():
        c = comps.get(ref)
        if not c:
            continue
        for k in ("value", "fp", "lib", "sym"):
            if c[k] != p[k]:
                errs.append(f"{ref} {k}: netlist {c[k]!r} spec {p[k]!r}")
        for k, v in p["fields"].items():
            if c["fields"].get(k) != v:
                errs.append(f"{ref} field {k}: netlist {c['fields'].get(k)!r} spec {v!r}")
    want_groups, named = spec_groups(spec["parts"])
    got_groups = set(nets.values())
    for g in want_groups - got_groups:
        errs.append(f"spec net not in netlist: {sorted(g)}")
    for g in got_groups - want_groups:
        errs.append(f"netlist net not in spec: {sorted(g)}")
    # net names: power nets keep their name, labels get the sheet prefix
    for net, members in named.items():
        nm = net if net in ("GND",) or net[0] in "+-" else "/" + net
        if nets.get(nm) != frozenset(members):
            errs.append(f"net name {nm!r} does not carry {sorted(members)}")
    if libs.get("Device", "") != "${KICAD10_SYMBOL_DIR}/Device.kicad_sym":
        errs.append(f"Device library uri: {libs.get('Device')!r}")
    return errs, len(comps), len(nets)


def main():
    work = os.path.abspath(sys.argv[1])
    if "--plant" in sys.argv:
        CASES["15_gain2_typed_range"]["parts"][3]["pins"]["3"] = "FB"      # U1 + input on FB instead of SIG
        CASES["01_divider_ok"]["parts"][2]["value"] = "12k"
    bad = 0
    for case, spec in CASES.items():
        errs, nc, nn = check(case, spec, work)
        print(f"{case}: {nc} parts, {nn} nets: {'OK' if not errs else 'DIFFERENT'}")
        for e in errs:
            print("   ", e)
        bad += bool(errs)
    print("cases with differences:", bad)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
