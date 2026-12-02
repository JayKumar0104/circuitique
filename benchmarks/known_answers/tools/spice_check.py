#!/usr/bin/env python3
"""Cross-check of the closed-form numbers with raw ngspice decks written here (not by Circuitique).

For each case: the exported netlist gives the circuit (R, C, L with their values; op-amps / regulator as X instances in
the binding's pin order; connectors open), each scenario of the case's requirements.yaml gives sources, loads and the
analysis. The raw quantity behind each requirement is printed. Usage: NGSPICE=/path/to/ngspice spice_check.py WORKDIR (Python with PyYAML).
"""
import math
import os
import re
import shutil
import subprocess
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sx  # noqa: E402

NGSPICE = os.environ.get("NGSPICE", "ngspice")   # ngspice-47 was used (the repository's .venv-ngspice)
SI = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "meg": 1e6, "g": 1e9}


def num(s):
    """'5 V' -> 5.0, '100us' -> 1e-4, '1 MHz' -> 1e6, '1 %' -> 0.01, '100k' -> 1e5, '-0.1 V' -> -0.1"""
    s = str(s).strip()
    if s.endswith("%"):
        return float(s[:-1]) / 100
    m = re.fullmatch(r"([-+]?[0-9.]+(?:[eE][-+]?\d+)?)\s*(.*)", s)
    assert m, s
    v, rest = float(m.group(1)), m.group(2)
    prefix = rest
    for unit in ("Hz", "ohm", "V", "s", "A", "F", "H", "W"):
        if rest.endswith(unit):
            prefix = rest[:-len(unit)]
            break
    scale = {"": 1.0, "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6,
             "meg": 1e6, "G": 1e9}
    return v * scale[prefix]


def node_name(net, gnd):
    if net == gnd:
        return "0"
    if net.startswith("unconnected-"):
        return "NC_" + re.sub(r"[^A-Za-z0-9]", "_", net[len("unconnected-"):]).strip("_")
    return net.lstrip("/").replace("+", "P").replace("-", "M")


def read(path):
    root = sx.parse(open(path).read())
    comps = {}
    for c in sx.find(sx.find1(root, "components"), "comp"):
        ref = sx.uq(sx.find1(c, "ref")[1])
        comps[ref] = dict(value=sx.uq(sx.find1(c, "value")[1]),
                          lib=sx.uq(sx.find1(sx.find1(c, "libsource"), "lib")[1]),
                          sym=sx.uq(sx.find1(sx.find1(c, "libsource"), "part")[1]))
    pin_net = {}
    for n in sx.find(sx.find1(root, "nets"), "net"):
        name = sx.uq(sx.find1(n, "name")[1])
        for x in sx.find(n, "node"):
            pin_net[f'{sx.uq(sx.find1(x, "ref")[1])}.{sx.uq(sx.find1(x, "pin")[1])}'] = name
    return comps, pin_net


def spice_value(v):
    m = re.fullmatch(r"([0-9.]+)\s*([pnumkKM]?)([FH]?)", v)
    assert m, v
    scale = {"": "", "p": "p", "n": "n", "u": "u", "m": "m", "k": "k", "K": "k", "M": "meg"}[m.group(2)]
    return m.group(1) + scale


def deck(case_dir, req, sname, comps, pin_net, overrides=None):
    sc = req["scenarios"][sname]
    gnd = pin_net[sc["ground"]]
    nd = lambda pin: node_name(pin_net[pin], gnd)  # noqa: E731
    lines = [f"* {os.path.basename(case_dir)} / {sname}"]
    for ref, c in sorted(comps.items()):
        if c["lib"] == "Device":
            val = (overrides or {}).get(ref, spice_value(c["value"]))
            lines.append(f"{c['sym']}{ref[1:]}_{ref} {nd(ref + '.1')} {nd(ref + '.2')} {val}")
        elif ref in req["models"]:
            b = req["models"][ref]
            lines.append(f".include ../../cases/{os.path.basename(case_dir)}/{b['include']}")   # run from check/<case>
            lines.append(f"X{ref} " + " ".join(nd(f"{ref}.{p}") for p in b["pins"]) + f" {b['subckt']}")
    for name, s in sc["sources"].items():
        p, m = nd(s["plus"]), nd(s["minus"])
        if "pulse" in s:
            q = s["pulse"]
            lines.append(f"V{name} {p} {m} PULSE({num(q['initial'])} {num(q['pulsed'])} {num(q['delay'])} "
                         f"{num(q['rise'])} {num(q['fall'])} {num(q['width'])} 1)")
        else:
            lines.append(f"V{name} {p} {m} DC {num(s['dc'])}" + (f" AC {num(s['ac'])}" if "ac" in s else ""))
    for name, ld in sc.get("loads", {}).items():
        lines.append(f"R{name} {nd(ld['a'])} {nd(ld['b'])} {num(ld['value'])}")
    return lines, nd


def run(lines, ctl, workdir, tag):
    path = os.path.join(workdir, tag + ".cir")
    open(path, "w").write("\n".join(lines + [".control"] + ctl + [".endc", ".end"]) + "\n")
    env = dict(os.environ, ACC_TOKEN="ACC_known_Lo9m_spice")
    r = subprocess.run([NGSPICE, "-b", path], capture_output=True, text=True, timeout=30, cwd=workdir, env=env)
    return r.stdout + r.stderr


def grab(text, key):
    m = re.search(rf"^{key}\s*=\s*([-+0-9.eE]+)", text, re.M)
    return float(m.group(1)) if m else None


def check_case(work, case):
    cdir = os.path.join(work, "cases", case)
    proj = yaml.safe_load(open(os.path.join(cdir, "project.yaml")))
    req = yaml.safe_load(open(os.path.join(cdir, "requirements.yaml")))
    comps, pin_net = read(os.path.join(cdir, proj["artifacts"]["netlist"]))
    wdir = os.path.join(work, "check", case)
    os.makedirs(wdir, exist_ok=True)
    res = []
    for r in req["requirements"]:
        k = r["kind"]
        if k.startswith("stat."):
            continue
        sname = r["scenario"]
        lines, nd = deck(cdir, req, sname, comps, pin_net)
        an = req["scenarios"][sname]["analysis"]
        tag = f"{r['id']}_{sname}"
        if k == "sim.voltage":
            out = run(lines, ["op", f"print v({nd(r['at'])})"], wdir, tag)
            res.append((r["id"], "V", grab(out, f"v\\({re.escape(nd(r['at']).lower())}\\)")))
        elif k == "sim.current":
            out = run(lines, ["op", f"print i(v{r['through'].lower()})"], wdir, tag)
            v = grab(out, f"i\\(v{r['through'].lower()}\\)")
            res.append((r["id"], "|I| mA", abs(v) * 1e3 if v is not None else None))
        elif k == "rating.power":
            part = r["part"]
            va, vb = nd(part + ".1"), nd(part + ".2")
            expr = " - ".join(f"v({x})" for x in (va, vb) if x != "0") if vb != "0" else f"v({va})"
            out = run(lines, ["op", f"let vr = {expr}", "print vr"], wdir, tag)
            v = grab(out, "vr")
            res.append((r["id"], "P mW", v * v / num(spice_value(comps[part]["value"])) * 1e3 if v else None))
        elif k in ("sim.ac_gain", "sim.ac_cutoff"):
            ppd = an["points_per_decade"]
            ctl = [f"ac dec {ppd * 20} {num(an['start'])} {num(an['stop'])}"]
            node = nd(r["at"])
            if k == "sim.ac_gain":
                ctl.append(f"meas ac g find vdb({node}) at={num(r['frequency'])}")
                out = run(lines, ctl, wdir, tag)
                res.append((r["id"], "dB", grab(out, "g")))
            else:
                ctl.append(f"wrdata {tag}.dat vdb({node})")
                run(lines, ctl, wdir, tag)
                data = [tuple(map(float, ln.split()[:2])) for ln in open(os.path.join(wdir, tag + ".dat")) if ln.strip()]
                fr = num(r["reference_frequency"])
                ref = min(data, key=lambda d: abs(math.log(d[0] / fr)))[1]
                fc = None
                for (f1, g1), (f2, g2) in zip(data, data[1:]):
                    if g1 >= ref - 3.0103 > g2:
                        x = (ref - 3.0103 - g1) / (g2 - g1)
                        fc = math.exp(math.log(f1) + x * (math.log(f2) - math.log(f1)))
                        break
                res.append((r["id"], "fc Hz (-3.01 dB rel. reference)", fc))
        elif k in ("sim.tran_value", "sim.settling_time", "sim.overshoot"):
            stop = num(an["stop"])
            step = num(an["max_step"]) / 10
            ctl = [f"tran {step} {stop} 0 {step}", f"wrdata {tag}.dat v({nd(r['at'])})"]
            run(lines, ctl, wdir, tag)
            data = [tuple(map(float, ln.split()[:2])) for ln in open(os.path.join(wdir, tag + ".dat")) if ln.strip()]
            t = [d[0] for d in data]
            v = [d[1] for d in data]
            if k == "sim.tran_value":
                T = num(r["time"])
                i = min(range(len(t)), key=lambda j: abs(t[j] - T))
                res.append((r["id"], f"v({T*1e3:g} ms)", v[i]))
            elif k == "sim.settling_time":
                a, u = num(r["after"]), num(r["until"])
                win = [(tt, vv) for tt, vv in zip(t, v) if a <= tt <= u + 1e-12]
                final = win[-1][1]
                band = num(r["band"]) * abs(final - win[0][1]) if win[0][1] != final else 0.0
                outside = [tt for tt, vv in win if abs(vv - final) > band]
                ts = (outside[-1] - a) if outside else 0.0
                res.append((r["id"], f"naive settling ms (final=v(until)={final:.5f})", ts * 1e3))
            else:
                a = num(r["after"])
                win = [vv for tt, vv in zip(t, v) if tt >= a]
                i0, f0 = num(r["initial"]), num(r["final"])
                res.append((r["id"], "overshoot % (window)", 100 * (max(win) - f0) / (f0 - i0)))
    for r in req["requirements"]:
        if r["kind"] == "stat.corners":
            base = next(x for x in req["requirements"] if x["id"] == r["of"])
            vals = []
            tol = {}
            for p in r["parts"]:
                tol[p] = 0.05 if "tol5" in case else 0.01
            for s1 in (-1, 1):
                for s2 in (-1, 1):
                    ov = {r["parts"][0]: str(10e3 * (1 + s1 * tol[r["parts"][0]])),
                          r["parts"][1]: str(10e3 * (1 + s2 * tol[r["parts"][1]]))}
                    lines, nd = deck(cdir, req, base["scenario"], comps, pin_net, ov)
                    out = run(lines, ["op", f"print v({nd(base['at'])})"], wdir, f"{r['id']}_{s1}_{s2}")
                    vals.append(grab(out, f"v\\({re.escape(nd(base['at']).lower())}\\)"))
            res.append((r["id"], "corner VOUTs", sorted(vals)))
    return res


def main():
    work = os.path.abspath(sys.argv[1])
    for case in sorted(os.listdir(os.path.join(work, "cases"))):
        for rid, what, val in check_case(work, case):
            print(f"{case:34s} {rid:5s} {what:45s} {val}")


if __name__ == "__main__":
    main()
