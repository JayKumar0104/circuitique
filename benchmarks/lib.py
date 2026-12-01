"""Shared machinery of the validation benchmark: copies, KiCad exports, rebuilds and ground-truth extraction.

Nothing here uses the tool being measured. Everything is written below one directory the benchmark created itself.
"""
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import sexpr
from sexpr import find, find1, text, uq

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
EXAMPLES = REPO / "examples"
MARK = ".circuitique-benchmark"
APP = Path("/Applications/KiCad/KiCad.app/Contents")
KICAD_CLI = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli") or str(APP / "MacOS/kicad-cli")
KICAD_PYTHON = os.environ.get("KICAD_PYTHON", str(APP / "Frameworks/Python.framework/Versions/Current/bin/python3"))
KICAD_SHARE = Path(os.environ.get("KICAD_SHARE", str(APP / "SharedSupport")))
DATE = "2000-01-01T00:00:00+00:00"
ISO = r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[+-]\d\d:?\d\d|Z)?"
LAYERS = "F.Cu,B.Cu,F.Paste,B.Paste,F.SilkS,B.SilkS,F.Mask,B.Mask,Edge.Cuts"
BODY_OFFSET = {"J1": (2.54, -0.30), "J2": (0.0, 2.54), "J3": (4.86, 2.54)}       # DESCRIPTION.md section 5


class Failed(AssertionError):
    """A case could not be built, or is not what it claims to be."""


def need(cond, msg):
    if not cond:
        raise Failed(msg)


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else str(data).encode()).hexdigest()[:16]


class Work:
    """A private directory. Only paths inside it may be written, replaced or deleted."""

    def __init__(self, path=None):
        if path is None:
            path = tempfile.mkdtemp(prefix="cqbench-")
            Path(path, MARK).write_text("created by benchmarks/run.py\n")
        elif not Path(path).exists():
            Path(path).mkdir(parents=True)
            Path(path, MARK).write_text("created by benchmarks/run.py\n")
        self.root = Path(os.path.realpath(path))
        need((self.root / MARK).is_file(), f"{path} was not created by the benchmark; refusing to write there")
        self.config = self.root / "kicad-config"
        for v in ("9.0", "10.0"):
            d = self.config / v
            d.mkdir(parents=True, exist_ok=True)
            for t in ("sym-lib-table", "fp-lib-table"):
                src = KICAD_SHARE / "template" / t
                if src.is_file() and not (d / t).exists():
                    shutil.copyfile(src, d / t)
        self.env = {**os.environ, "KICAD_CONFIG_HOME": str(self.config), "PYTHONDONTWRITEBYTECODE": "1", "LC_ALL": "C"}

    def inside(self, p):
        p = Path(p)
        need(p.is_absolute() and not p.is_symlink(), f"{p}: not an absolute real path")
        real = Path(os.path.realpath(p))
        need(real != self.root and self.root in real.parents, f"{p} is outside the benchmark's directory")
        return p

    def fresh(self, name):
        p = self.root / name
        if p.exists():
            shutil.rmtree(self.inside(p))
        p.mkdir(parents=True)
        return p

    def tmp(self):
        return Path(tempfile.mkdtemp(prefix="t-", dir=self.root))

    def drop(self, p):
        shutil.rmtree(self.inside(p))

    def run(self, args, timeout=600, check=True, cwd=None):
        p = subprocess.run([str(a) for a in args], capture_output=True, text=True, env=self.env, timeout=timeout, cwd=str(cwd or self.root))
        if check and p.returncode:
            raise Failed(f"{Path(str(args[0])).name} {' '.join(str(a) for a in args[1:4])}: exit {p.returncode}: {(p.stderr + p.stdout)[-300:]}")
        return p

    def kicad(self, *args):
        return self.run([KICAD_CLI, *args], timeout=180)


# ---- exports, with the options of examples/sensor_frontend/regenerate.sh

BOM_FIELDS = 'Reference,Value,Footprint,${QUANTITY},${DNP},MPN,Manufacturer,Tolerance,Voltage'
BOM_LABELS = "Reference,Value,Footprint,Quantity,DNP,MPN,Manufacturer,Tolerance,Voltage"
BOM_GROUP = 'Value,Footprint,${DNP},MPN,Manufacturer,Tolerance,Voltage'
ALL = ("net", "bom", "pos", "gerbers", "drill", "ipc", "asm")


def plain(s):
    return re.sub(r"\b10\.0\.\d+\b", "10.0", re.sub(ISO, DATE, s.replace("\r\n", "\n")))


def export(work, src, out, what=ALL, normalise=True, gerber_args=()):
    """Export from the design in src into out (.net beside, everything else below out/fab)."""
    src, out = Path(src), work.inside(Path(out))
    name = next(src.glob("*.kicad_sch")).stem
    stage = work.tmp()
    for f in src.glob(name + ".kicad_*"):
        shutil.copyfile(f, stage / f.name)
    sch, pcb = stage / f"{name}.kicad_sch", stage / f"{name}.kicad_pcb"
    fab, ger = out / "fab", out / "fab/gerbers"
    if set(what) - {"net"}:
        ger.mkdir(parents=True, exist_ok=True)
    if "net" in what:
        work.kicad("sch", "export", "netlist", "--format", "kicadsexpr", "-o", out / f"{name}.net", sch)
        s = (out / f"{name}.net").read_text()
        s = re.sub(r'\(source "[^"]*"\)', lambda m: f'(source "{name}.kicad_sch")', s, count=1)
        (out / f"{name}.net").write_text(re.sub(r'\(date "[^"]*"\)', '(date "normalised")', s, count=1))
    if "bom" in what:
        work.kicad("sch", "export", "bom", "-o", fab / "bom.csv", "--ref-range-delimiter", "", "--fields", BOM_FIELDS, "--labels",
                   BOM_LABELS, "--group-by", BOM_GROUP, sch)
    if "pos" in what:
        work.kicad("pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both", "--use-drill-file-origin", "-o",
                   fab / "pos.csv", pcb)
    if "gerbers" in what:
        work.kicad("pcb", "export", "gerbers", "--use-drill-file-origin", *gerber_args, "-o", ger, "-l", LAYERS, pcb)
    if "drill" in what:
        work.kicad("pcb", "export", "drill", "--format", "excellon", "--drill-origin", "plot", "--excellon-units", "mm",
                   "--excellon-separate-th", "-o", str(ger) + "/", pcb)
    if "ipc" in what:
        work.kicad("pcb", "export", "ipcd356", "-o", fab / "board.ipc", pcb)
    if normalise:
        for f in [*ger.glob("*"), fab / "board.ipc"]:
            if f.is_file():
                f.write_bytes(plain(f.read_bytes().decode()).encode())
    if "asm" in what:
        write_asm(fab / "assembly_pos.csv", assembly_rows(board_facts(pcb)))
    work.drop(stage)


def assembly_rows(b):
    rows = []
    for ref, f in sorted(b["fp"].items()):
        if f["dnp"] or f["nobom"]:
            continue
        x, y = body_centre(b, ref)
        rows.append([ref, f["value"], f["fpid"].split(":")[1], f"{x:.4f}", f"{y:.4f}", f"{f['rot'] % 360:.2f}",
                     "top" if f["side"] == "F.Cu" else "bottom"])
    return rows


def body_centre(b, ref):
    f = b["fp"][ref]
    ox, oy = b["origin"]
    dx, dy = BODY_OFFSET.get(ref, (0, 0))
    c, s = math.cos(math.radians(f["rot"])), math.sin(math.radians(f["rot"]))
    return round(f["x"] - ox + dx * c + dy * s, 4) + 0.0, round(oy - f["y"] + dx * s - dy * c, 4) + 0.0


def write_asm(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Designator", "Value", "Package", "Mid X", "Mid Y", "Rotation", "Layer"])
        w.writerows(rows)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.reader(f))


def write_csv(path, rows, quote=csv.QUOTE_MINIMAL):
    with open(path, "w", newline="") as f:
        csv.writer(f, lineterminator="\n", quoting=quote).writerows(rows)


# ---- rebuilding with the example's own scripts

def rebuild(work, case_dir, base, edits, cache=None, board=True):
    """Run the example's make_schematic / make_board on edited copies of its scripts; put the results in case_dir.

    edits: {script name: [(old text, new text), ...]}; every old text must occur exactly once.
    """
    src = EXAMPLES / base / "tools"
    scripts = {f.name: f.read_text() for f in sorted(src.glob("*.py"))}
    for name, subs in edits.items():
        for old, new in subs:
            need(scripts[name].count(old) == 1, f"{name}: expected exactly one {old!r}, found {scripts[name].count(old)}")
            scripts[name] = scripts[name].replace(old, new)
    key = sha(json.dumps([base, board, scripts, (HERE / "sexpr.py").read_text(), (EXAMPLES / base / f"{base}.kicad_pro").read_text()]))
    store = Path(cache) / key if cache else None
    if store is None or not (store / "done").exists():
        top = work.tmp()
        ex, pkg = top / "examples" / base, top / "src/circuitique"
        (ex / "tools").mkdir(parents=True)
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "sexp.py").write_text((HERE / "sexpr.py").read_text())
        for name, s in scripts.items():
            (ex / "tools" / name).write_text(s)
        b = top / "b"
        b.mkdir()
        shutil.copyfile(EXAMPLES / base / f"{base}.kicad_pro", b / f"{base}.kicad_pro")
        work.run([sys.executable, ex / "tools/make_schematic.py", KICAD_SHARE / "symbols", b / f"{base}.kicad_sch"])
        work.kicad("sch", "upgrade", "--force", b / f"{base}.kicad_sch")
        export(work, b, b, ("net",))
        if board:
            work.run([KICAD_PYTHON, ex / "tools/make_board.py", KICAD_SHARE / "footprints", b / f"{base}.net", b / f"{base}.kicad_pcb"])
            if base == "sensor_frontend":
                export(work, b, b)
        for f in b.glob("*"):
            if f.suffix in (".kicad_prl", ".lck") or f.name.endswith("-bak"):
                f.unlink()
        if store is None:
            store = b
        else:
            tmp = Path(tempfile.mkdtemp(dir=cache))
            shutil.copytree(b, tmp / "x")
            (tmp / "x/done").write_text("")
            if not store.exists():
                os.replace(tmp / "x", store)
            shutil.rmtree(tmp, ignore_errors=True)
            work.drop(top)
    for suf in (".kicad_sch", ".net", ".kicad_pcb")[:3 if board else 2]:
        shutil.copyfile(store / (base + suf), case_dir / (base + suf))
    if board and (store / "fab").is_dir():
        shutil.rmtree(work.inside(case_dir / "fab"))
        shutil.copytree(store / "fab", case_dir / "fab")


# ---- ground truth: what the files say

def net_facts(path):
    root = sexpr.parse(Path(path).read_text())
    need(root is not None and root[0] == "export", f"{path}: not a netlist")
    comps, pins = {}, {}
    for c in find(find1(root, "components"), "comp"):
        props = {text(p, "name"): text(p, "value") for p in find(c, "property")}
        comps[text(c, "ref")] = {"value": text(c, "value"), "fpid": text(c, "footprint"), "dnp": "dnp" in props,
                                 "nobom": "exclude_from_bom" in props, "lib": ":".join(text(find1(c, "libsource"), k) for k in ("lib", "part")),
                                 **{k: v for k, v in props.items() if k in ("MPN", "Manufacturer", "Tolerance", "Voltage")}}
    for n in find(find1(root, "nets"), "net"):
        for nd in find(n, "node"):
            pins[f"{text(nd, 'ref')}.{text(nd, 'pin')}"] = text(n, "name")
    return {"comp": comps, "pin": pins}


def num(x):
    return float(uq(x))


def xy(node, key="at"):
    n = find1(node, key)
    return num(n[1]), num(n[2])


def place(f, px, py):
    """Footprint-frame point to sheet coordinates (y down, rotation counter-clockwise on screen)."""
    c, s = math.cos(math.radians(f["rot"])), math.sin(math.radians(f["rot"]))
    return f["x"] + px * c + py * s, f["y"] - px * s + py * c


def board_facts(path):
    root = sexpr.parse(Path(path).read_text())
    aux = find1(find1(root, "setup"), "aux_axis_origin")
    b = {"origin": (num(aux[1]), num(aux[2])) if aux else (0.0, 0.0), "fp": {}, "pads": [], "segs": [], "vias": [], "fills": [], "zones": 0}
    texts = []
    for n in find(root, "footprint"):
        p = {uq(x[1]): uq(x[2]) for x in find(n, "property")}
        at = find1(n, "at")
        attr = [uq(a) for a in (find1(n, "attr") or [])]
        f = {"value": p["Value"], "fpid": uq(n[1]), "x": num(at[1]), "y": num(at[2]), "rot": num(at[3]) if len(at) > 3 else 0.0,
             "side": text(n, "layer"), "dnp": "dnp" in attr, "nobom": "exclude_from_bom" in attr, "nopos": "exclude_from_pos_files" in attr,
             "path": text(n, "path"), **{k: v for k, v in p.items() if k in ("MPN", "Manufacturer", "Tolerance", "Voltage")}}
        ref = p["Reference"]
        need(ref not in b["fp"], f"duplicate reference {ref} on the board")
        b["fp"][ref] = f
        texts += [(ref, uq(x[1]), *map(uq, find1(x, "at")[1:])) for x in find(n, "property") if uq(x[1]) == "Reference"]
        for pad in find(n, "pad"):
            pat, size, layers = find1(pad, "at"), find1(pad, "size"), [uq(v) for v in find1(pad, "layers")[1:]]
            x, y = place(f, num(pat[1]), num(pat[2]))
            a = num(pat[3]) if len(pat) > 3 else 0.0
            w, h = num(size[1]), num(size[2])
            if round(a / 90) % 2:
                w, h = h, w
            drill = find1(pad, "drill")
            b["pads"].append({"ref": ref, "num": uq(pad[1]), "type": uq(pad[2]), "net": text(pad, "net"), "x": round(x, 5), "y": round(y, 5),
                              "w": w, "h": h, "shape": uq(pad[3]), "layers": {c for c in ("F.Cu", "B.Cu") if c in layers or "*.Cu" in layers}, "drill":
                              num(drill[1]) if drill else 0.0})
    for s in find(root, "segment"):
        b["segs"].append((*xy(s, "start"), *xy(s, "end"), num(find1(s, "width")[1]), text(s, "layer"), text(s, "net")))
    for v in find(root, "via"):
        b["vias"].append((*xy(v), num(find1(v, "size")[1]), num(find1(v, "drill")[1]), text(v, "net")))
    for z in find(root, "zone"):
        b["zones"] += 1
        for fp in find(z, "filled_polygon"):
            b["fills"].append((text(fp, "layer"), [(num(p[1]), num(p[2])) for p in find(find1(fp, "pts"), "xy")], text(z, "net")))
    edge = [(*xy(g, "start"), *xy(g, "end")) for k in ("gr_line", "gr_rect") for g in find(root, k) if text(g, "layer") == "Edge.Cuts"]
    xs, ys = [v for e in edge for v in (e[0], e[2])], [v for e in edge for v in (e[1], e[3])]
    b["edge"] = (min(xs), min(ys), max(xs), max(ys)) if edge else None
    b["texts"] = texts + [(uq(t[1]), *map(uq, find1(t, "at")[1:]), text(t, "layer")) for t in find(root, "gr_text")]
    return b


def flat(d, work):
    """All facts of a design directory as {key: value}; two directories are compared key by key."""
    d, out = Path(d), {}
    name = next(d.glob("*.kicad_sch")).stem
    try:
        stage = work.tmp()
        export(work, d, stage, ("net",))
        sch = net_facts(stage / f"{name}.net")
        doc = sexpr.parse((d / f"{name}.kicad_sch").read_text())
        for s in find(doc, "symbol"):
            ref = next(uq(p[2]) for p in find(s, "property") if uq(p[1]) == "Reference")
            if not ref.startswith("#"):
                out[f"sch.at.{ref}"] = [str(v) for v in find1(s, "at")[1:]]
        add_net(out, "sch", sch)
        work.drop(stage)
    except (ValueError, Failed) as e:
        out["sch.unreadable"] = type(e).__name__
    nf = d / f"{name}.net"
    if nf.exists():
        add_net(out, "net", net_facts(nf))
    pcb = d / f"{name}.kicad_pcb"
    if pcb.exists():
        b = board_facts(pcb)
        for ref, f in b["fp"].items():
            for k, v in f.items():
                out[f"pcb.fp.{ref}.{k}"] = v
        for p in b["pads"]:
            out.setdefault(f"pcb.pad.{p['ref']}.{p['num']}", []).append((p["net"], p["drill"]))
        out["pcb.edge"], out["pcb.origin"] = b["edge"], b["origin"]
        out["pcb.tracks"] = sha(json.dumps([sorted(s[:6] for s in b["segs"]), sorted(v[:4] for v in b["vias"])]))
        out["pcb.fill"] = sha(json.dumps([f[:2] for f in b["fills"]])) if b["fills"] else "none"
        for t in b["texts"]:
            out[f"pcb.text.{t[0]}.{t[1]}"] = t[2:]
    fab = d / "fab"
    if (fab / "bom.csv").exists():
        for r in read_bom(fab / "bom.csv"):
            for ref in r["Reference"].split(","):
                for k, v in r.items():
                    if k not in ("Reference", "Quantity"):
                        out[f"bom.{ref}.{k}"] = v
            out[f"bom.row.{r['Reference']}"] = r["Quantity"]
    for f, key in (("pos.csv", "pos"), ("assembly_pos.csv", "asm")):
        if (fab / f).exists():
            for r in read_csv(fab / f)[1:]:
                for k, v in zip(("value", "package", "x", "y", "rot", "side"), r[1:]):
                    out[f"{key}.{r[0]}.{k}"] = round(float(v) % (360 if k == "rot" else 1e9), 4) if k in ("x", "y", "rot") else v
    for f in sorted(fab.glob("gerbers/*")):
        out[f"fab.{f.name}"] = sha(plain(f.read_bytes().decode()))
    if (fab / "board.ipc").exists():
        out["fab.board.ipc"] = sha(plain((fab / "board.ipc").read_text()))
    for f in sorted(d.rglob("*")):
        if f.is_file() and f.suffix not in (".kicad_sch", ".kicad_pcb", ".net", ".kicad_prl") and fab not in f.parents:
            out[f"file.{f.relative_to(d).as_posix()}"] = sha(f.read_bytes())
    return out


def read_bom(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def add_net(out, key, n):
    for ref, c in n["comp"].items():
        for k, v in c.items():
            out[f"{key}.comp.{ref}.{k}"] = v
    for pin, name in n["pin"].items():
        out[f"{key}.pin.{pin}"] = "(not connected)" if name.startswith("unconnected-") else name


def diff(a, b):
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if json.dumps(a.get(k)) != json.dumps(b.get(k))}


# ---- do the artifacts agree with each other? copper from geometry

def consistency(work, d):
    """Names of the artifacts that do not agree with the design file they come from (sorted)."""
    d, bad = Path(d), set()
    name = next(d.glob("*.kicad_sch")).stem
    stage = work.tmp()
    export(work, d, stage, ("net",))
    sch = net_facts(stage / f"{name}.net")
    if (d / f"{name}.net").exists() and net_facts(d / f"{name}.net") != sch:
        bad.add("net")
    pcb = d / f"{name}.kicad_pcb"
    if not pcb.exists():
        work.drop(stage)
        return []
    b = board_facts(pcb)
    onboard = {r: c for r, c in sch["comp"].items() if c["fpid"]}
    if set(onboard) != set(b["fp"]):
        bad.add("pcb")
    for r in set(onboard) & set(b["fp"]):
        f = b["fp"][r]
        if any(f[k] != onboard[r].get(k) for k in ("value", "fpid", "dnp", "nobom", "MPN", "Manufacturer", "Tolerance", "Voltage") if k in f
               and not (name == "opamp_buffer" and k == "nobom")):
            bad.add("pcb")
    pads = {}
    for p in b["pads"]:
        if p["num"]:
            pads.setdefault(f"{p['ref']}.{p['num']}", set()).add(p["net"])
    if any(v != {sch["pin"][k]} for k, v in pads.items() if k in sch["pin"]) or any(k not in pads for k in sch["pin"] if k.split(".")[0] in b["fp"]):
        bad.add("pcb")
    fab = d / "fab"
    if fab.is_dir():
        export(work, d, stage, ("bom", "pos", "gerbers", "drill", "ipc", "asm"))
        f2 = stage / "fab"

        def rows(p):
            return sorted((ref, r["Quantity"], *[r[k] for k in ("Value", "Footprint", "DNP", "MPN", "Manufacturer", "Tolerance", "Voltage")])
                          for r in read_bom(p) for ref in r["Reference"].split(","))

        def places(p):
            return sorted((r[0], r[1], r[2], round(float(r[3]), 4), round(float(r[4]), 4), round(float(r[5]) % 360, 2), r[6]) for r in read_csv(p)[1:])
        if rows(fab / "bom.csv") != rows(f2 / "bom.csv"):
            bad.add("bom")
        for f, k in (("pos.csv", "pos"), ("assembly_pos.csv", "asm")):
            if places(fab / f) != places(f2 / f):
                bad.add(k)
        mine, want = (({layer_of(f): f for f in sorted(p.glob("gerbers/*"))}) for p in (fab, f2))
        for k in sorted(set(mine) | set(want)):
            if k not in mine or k not in want:
                bad.add(f"missing:{k}" if k not in mine else f"extra:{k}")
            elif plain(mine[k].read_text()) != plain(want[k].read_text()) and k != "job":
                bad.add(f"fab:{k}")
        if plain((fab / "board.ipc").read_text()) != plain((f2 / "board.ipc").read_text()):
            bad.add("ipc")
    if b["segs"] or b["fills"]:
        opens, shorts = copper(b)
        bad |= {f"open:{n}" for n in opens} | {"short:" + "+".join(s) for s in shorts}
    work.drop(stage)
    return sorted(bad)


def layer_of(f):
    """Layer identity from the file's own X2 attribute, so that file naming does not matter."""
    s = f.read_text()
    if f.suffix == ".gbrjob":
        return "job"
    m = re.search(r"TF\.FileFunction,([^*\n]+)", s)
    if not m:
        return f.name
    return "-".join(x for x in m.group(1).strip().split(",") if x not in ("1", "2", "Top", "Bot") or x in ("Top", "Bot"))


def seg_dist(p, q_):
    (ax, ay, bx, by), (cx, cy, dx, dy) = p, q_

    def pt(x, y, x0, y0, x1, y1):
        l2 = (x1 - x0) ** 2 + (y1 - y0) ** 2
        t = 0 if l2 == 0 else max(0, min(1, ((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / l2))
        return math.hypot(x - x0 - t * (x1 - x0), y - y0 - t * (y1 - y0))

    def side(x, y, x0, y0, x1, y1):
        return (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)
    if side(ax, ay, *q_) * side(bx, by, *q_) < 0 and side(cx, cy, *p) * side(dx, dy, *p) < 0:
        return 0.0
    return min(pt(ax, ay, *q_), pt(bx, by, *q_), pt(cx, cy, *p), pt(dx, dy, *p))


def copper(b):
    """(open nets, shorted net pairs) from geometry alone; the net names written on tracks and vias are ignored."""
    items = []      # (kind, layers, geometry, half width, name)
    for p in b["pads"]:
        if p["layers"] and p["type"] != "np_thru_hole" and p["shape"] == "circle":
            items.append(("seg", p["layers"], (p["x"], p["y"], p["x"], p["y"]), p["w"] / 2, p))
        elif p["layers"] and p["type"] != "np_thru_hole":
            items.append(("pad", p["layers"], (p["x"] - p["w"] / 2, p["y"] - p["h"] / 2, p["x"] + p["w"] / 2, p["y"] + p["h"] / 2), 0, p))
    for s in b["segs"]:
        items.append(("seg", {s[5]}, s[:4], s[4] / 2, None))
    for v in b["vias"]:
        items.append(("seg", {"F.Cu", "B.Cu"}, (v[0], v[1], v[0], v[1]), v[2] / 2, None))
    for layer, pts, _ in b["fills"]:
        items.append(("poly", {layer}, pts, 0, None))
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def inside(x, y, pts):
        r = False
        for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
            if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
                r = not r
        return r

    def rect_edges(r):
        x0, y0, x1, y1 = r
        return [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]

    def touch(a, c):
        if a[0] == "poly":
            a, c = c, a
        if c[0] == "poly":
            pts = c[2]
            edges = [(*p, *q_) for p, q_ in zip(pts, pts[1:] + pts[:1])]
            if a[0] == "poly":
                return False
            if a[0] == "seg":
                return inside(a[2][0], a[2][1], pts) or any(seg_dist(a[2], e) < a[3] - 1e-3 for e in edges)
            x0, y0, x1, y1 = a[2]
            return inside((x0 + x1) / 2, (y0 + y1) / 2, pts) or any(x0 + .05 < x < x1 - .05 and y0 + .05 < y < y1 - .05 for x, y in pts) or \
                any(seg_dist(e, r) == 0 for e in edges for r in rect_edges((x0 + .05, y0 + .05, x1 - .05, y1 - .05)))
        if a[0] == "pad" and c[0] == "pad":
            p, r = a[2], c[2]
            return p[0] < r[2] and r[0] < p[2] and p[1] < r[3] and r[1] < p[3]
        if a[0] == "pad":
            a, c = c, a
        if c[0] == "pad":
            x0, y0, x1, y1 = c[2]
            if x0 <= a[2][0] <= x1 and y0 <= a[2][1] <= y1:
                return True
            return min(seg_dist(a[2], e) for e in rect_edges(c[2])) < a[3] - 1e-3
        return seg_dist(a[2], c[2]) < a[3] + c[3] - 1e-3
    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            if a[1] & items[j][1] and root(i) != root(j) and touch(a, items[j]):
                parent[root(i)] = root(j)
    groups, shorts = {}, set()
    for i, it in enumerate(items):
        if it[4] and it[4]["net"] and not it[4]["net"].startswith("unconnected-"):
            groups.setdefault(it[4]["net"], set()).add(root(i))
    for n, g in groups.items():
        for m, h in groups.items():
            if n < m and g & h:
                shorts.add((n, m))
    return sorted(n for n, g in groups.items() if len(g) > 1), sorted(shorts)


# ---- closed-form consequences (formulas of DESCRIPTION.md section 4)

def value(s):
    m = re.fullmatch(r"([\d.]+)\s*([pnumkKMR]?)(\d*)\s*(F|ohm|Ohm)?", s.strip())
    need(m, f"cannot read value {s!r}")
    mult = {"": 1, "R": 1, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6}[m.group(2)]
    return float(m.group(1) + ("." + m.group(3) if m.group(3) else "")) * mult


LIMITS = {"E4": (1.96, 2.04), "E5": (1400, 1800), "E6": (1400, 1800), "E7": (None, 600e-6), "E9": (4.50, 4.70), "E11": (2.3e-3, 3.5e-3)}


def metrics(v, r6, rail=5.0, vf=2.0):
    """E4..E11 for component values v (dict) in the topology of DESCRIPTION.md section 2."""
    rin = v["R1"] if not r6 else 1 / (1 / v["R1"] + 1 / v["R6"])
    att = 1.0 if not r6 else v["R6"] / (v["R1"] + v["R6"])
    t1, t2 = rin * v["C3"], v["R4"] * v["C5"]
    gain = att * (1 + v["R3"] / v["R2"])
    f1, f2 = 1 / (2 * math.pi * t1), 1 / (2 * math.pi * t2)

    def mag2(f):
        return 1 / ((1 + (f / f1) ** 2) * (1 + (f / f2) ** 2))
    lo, hi = 0.0, 10 * max(f1, f2)
    ref = mag2(10.0)
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if mag2(mid) > ref / 2 else (lo, mid)

    def err(t):
        if abs(t1 - t2) < 1e-9 * t1:
            return (1 + t / t1) * math.exp(-t / t1)
        return (t1 * math.exp(-t / t1) - t2 * math.exp(-t / t2)) / (t1 - t2)
    a, z = 0.0, 100 * (t1 + t2)
    for _ in range(200):
        mid = (a + z) / 2
        a, z = (mid, z) if err(mid) > 0.01 else (a, mid)
    return {"E4": gain * math.sqrt(ref), "E5": f1, "E6": (lo + hi) / 2, "E7": z, "E9": min(2.3 * gain, rail), "E11": (rail - vf) / v["R5"]}


def outside(m):
    return {k for k, x in m.items() if (LIMITS[k][0] is not None and x < LIMITS[k][0]) or x > LIMITS[k][1]}


def consequences(net):
    """(nominal, corner, ratings): requirement ids outside their limits for the values in this netlist. Valid only for the
    documented topology; the caller says whether it applies."""
    names = ("R1", "R2", "R3", "R4", "R5", "R6", "C3", "C5")
    comp = {r: c for r, c in net["comp"].items() if r in names}
    if any(r not in comp for r in names) or any(comp[r]["dnp"] for r in names if r != "R6"):
        raise Failed("formulas do not apply: a part is missing or not fitted")
    v = {r: value(c["value"]) for r, c in comp.items()}
    r6 = not comp["R6"]["dnp"]
    nom, corner = outside(metrics(v, r6)), set()
    for bits in range(2 ** len(names)):
        w = {r: v[r] * (1 + (1 if bits >> i & 1 else -1) * (0.01 if r[0] == "R" else 0.10)) for i, r in enumerate(names)}
        for rail, vf in ((4.9, 2.4), (5.1, 1.8)):
            m = metrics_fast(w, r6, rail, vf)
            corner |= outside(m)
    rate = set()
    worst = {"C1": 13.2, "C2": 5.1, "C3": 5.1, "C4": 5.1, "C5": 5.1, "D1": 13.2}
    for ref, u in worst.items():
        s = net["comp"].get(ref, {}).get("Voltage")
        if s and u > 0.8 * float(s.rstrip("V")) + 1e-9:
            rate.add(f"voltage {ref}")
    lo = {r: 0.99 * v[r] for r in v if r[0] == "R"}
    p = {"R1": 5.1 ** 2 / lo["R1"], "R2": (5.1 / (lo["R2"] + lo["R3"])) ** 2 * lo["R2"], "R3": (5.1 / (lo["R2"] + lo["R3"])) ** 2 * lo["R3"],
         "R4": 5.1 ** 2 / lo["R4"], "R5": (5.1 - 1.8) ** 2 / lo["R5"]}
    rate |= {f"power {r}" for r, w in p.items() if w > 0.050 + 1e-9}
    return nom, corner, rate


_memo = {}


def metrics_fast(w, r6, rail, vf):
    key = (tuple(sorted(w.items())), r6)
    if key not in _memo:
        _memo[key] = metrics(w, r6, 5.0, 2.0)
    m = dict(_memo[key])
    m["E11"] = (rail - vf) / w["R5"]
    return m
