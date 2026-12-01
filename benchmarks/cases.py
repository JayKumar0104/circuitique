"""The benchmark cases: what is changed, and which facts of the design files may change because of it.

Chosen from mistakes made in real board projects, without looking at any tool. The engineering verdict on each case is in
expected.yaml, which was written before any tool was run. `apply` edits a private copy; `changes` are regular expressions
over the fact names of lib.flat(): every changed fact must match one of them, and each must match at least one changed
fact unless it starts with "?". `expect` gives facts after the change, `inconsistent` the artifacts that no longer agree
with their source (lib.consistency), which is empty for a defect carried consistently through every file.
"""
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

import lib
import sexpr
import tiny
from lib import need
from sexpr import find, find1, q, text, uq

S, O = "sensor_frontend", "opamp_buffer"
CLEAN, EQUIV, DESIGN, ARTIFACT, INFRA, OOS = ("clean control", "equivalent control", "design defect", "artifact inconsistency",
                                              "infrastructure/evidence defect", "out of scope for everything")


@dataclass
class Case:
    id: str
    base: str
    category: str
    cls: str
    description: str
    apply: object = None
    changes: list = field(default_factory=list)
    expect: dict = field(default_factory=dict)
    inconsistent: object = field(default_factory=list)      # None: cannot be evaluated (a file is unreadable)
    formulas: bool = False                                  # check expected.yaml's violated limits against the closed forms
    raw_changed: list = field(default_factory=list)         # files whose bytes must differ though no fact may
    run: dict = field(default_factory=dict)                 # how run.py must run the tools (environment faults, evidence)


CASES = []


def case(*a, **k):
    CASES.append(Case(*a, **k))


class Ctx:
    def __init__(self, work, d, base, cache):
        self.w, self.d, self.base, self.cache = work, Path(d), base, cache

    def f(self, suffix):
        return self.d / (self.base + suffix)

    def fab(self, name):
        return self.d / "fab" / name

    def gerber(self, suffix):
        return self.d / "fab/gerbers" / f"{self.base}-{suffix}"

    def reexport(self, what=lib.ALL, **k):
        if not self.fab("").is_dir():
            what = ("net",)
        if {"gerbers", "drill"} <= set(what):
            shutil.rmtree(self.w.inside(self.d / "fab/gerbers"))
        lib.export(self.w, self.d, self.d, what, **k)

    def docs(self, *which):
        for suf in which:
            yield sexpr.Doc(str(self.f(suf)))

    def rebuild(self, edits, board=True, into=None):
        lib.rebuild(self.w, into or self.d, self.base, edits, self.cache, board)


def both(*fs):
    def go(c):
        for f in fs:
            f(c)
    return go


# ---- edits

def fields(ref, **props):
    """Set symbol and footprint fields, then re-export everything."""
    def go(c):
        set_fields(c, ref, **props)
        c.reexport()
    return go


def set_fields(c, ref, **props):
    for d in c.docs(".kicad_sch", ".kicad_pcb"):
        node = d.by_ref(ref)
        have = {uq(p[1]) for p in find(node, "property")}
        for k, v in props.items():
            if k in have:
                d.set_prop(ref, k, v)
            else:
                need(d.root[0] == "kicad_pcb", f"{ref} has no {k} in the schematic")
        d.save()


def V(ref, *keys):
    """Facts that change when fields of a part change in every file."""
    k = "|".join(keys)
    out = [rf"(sch|net)\.comp\.{ref}\.({k})", rf"pcb\.fp\.{ref}\.({k})", rf"bom\.{ref}\.({k.replace('value', 'Value')})", r"?bom\.row\..*", r"?fab\..*"]
    return out + ([rf"(pos|asm)\.{ref}\.value"] if "value" in keys else [])


GEOM = [r"?pcb\.(tracks|fill)", r"?fab\..*", r"?sch\.at\..*"]


def P(*pins):
    """Facts that change when pins change net consistently in schematic and board."""
    alt = "|".join(re.escape(p) for p in pins)
    return [rf"(sch|net)\.pin\.({alt})", rf"pcb\.pad\.({alt})", *GEOM]


def gone(ref):
    return [rf"(sch|net)\.(comp|pin)\.{ref}\..*", rf"pcb\.(fp|pad|text)\.{ref}\..*", rf"?(bom|pos|asm)\.{ref}\..*", r"?bom\.row\..*", *GEOM]


def moved(ref):
    return [rf"pcb\.fp\.{ref}\.[xy]", rf"pos\.{ref}\.[xy]", rf"?asm\.{ref}\.[xy]", rf"?pcb\.text\.{ref}\..*", *GEOM]


def sch(*subs, spaced=False):
    """spaced: routed with 0.28 mm clearance instead of 0.2 mm. The example's router works on a 0.1 mm grid and on some net lists
    leaves a spacing just below the rule; that would mark the case by a fault that is not part of it."""
    return lambda c: c.rebuild({"make_schematic.py": list(subs), **({"make_board.py": SPACED} if spaced else {})})


SPACED = [("CLEARANCE, EDGE, VIA, DRILL, ZONE_CLEARANCE = 0.2,", "CLEARANCE, EDGE, VIA, DRILL, ZONE_CLEARANCE = 0.28,")]


def brd(*subs):
    return lambda c: c.rebuild({"make_board.py": list(subs)})


def dnp(ref, on):
    def go(c):
        for d in c.docs(".kicad_sch", ".kicad_pcb"):
            n = d.by_ref(ref)
            if d.root[0] == "kicad_sch":
                d.replace(find1(n, "dnp"), f"(dnp {'yes' if on else 'no'})")
            else:
                a = [x for x in find1(n, "attr")[1:] if x != "dnp"] + (["dnp"] if on else [])
                d.replace(find1(n, "attr"), "(attr " + " ".join(a) + ")")
            d.save()
        c.reexport()
    return go


def bom(fn):
    def go(c):
        rows = lib.read_csv(c.fab("bom.csv"))
        lib.write_csv(c.fab("bom.csv"), [rows[0]] + fn([dict(zip(rows[0], r)) for r in rows[1:]]), quote=1)
    return go


def brow(ref, **kw):
    def fn(rows):
        hit = [r for r in rows if ref in r["Reference"].split(",")]
        need(len(hit) == 1, f"BOM row of {ref}")
        need(any(hit[0][k] != v for k, v in kw.items()), "BOM edit changes nothing")
        hit[0].update(kw)
        return [list(r.values()) for r in rows]
    return fn


def asm(fn):
    """fn(rows as {ref: [value, package, x, y, rot, side]}, ctx) edits in place."""
    def go(c):
        p = c.fab("assembly_pos.csv")
        rows = {r[0]: r[1:] for r in lib.read_csv(p)[1:]}
        fn(rows, c)
        lib.write_asm(p, [[k, *v] for k, v in rows.items()])
    return go


def n4(x):
    return f"{round(x, 4) + 0:.4f}"


def every(fx, fy):
    def fn(rows, c):
        for r in rows.values():
            r[2], r[3] = n4(fx(float(r[2]))), n4(fy(float(r[3])))
    return fn


def put(ref, i, val):
    def fn(rows, c):
        need(rows[ref][i] != val, "placement edit changes nothing")
        rows[ref][i] = val
    return fn


def anchors(*refs):
    def fn(rows, c):
        b = lib.board_facts(c.f(".kicad_pcb"))
        for r in refs or [r for r in rows]:
            rows[r][2], rows[r][3] = n4(b["fp"][r]["x"] - b["origin"][0]), n4(b["origin"][1] - b["fp"][r]["y"])
    return fn


def exchange(a, b):
    def fn(rows, c):
        for i in (2, 3, 4):
            rows[a][i], rows[b][i] = rows[b][i], rows[a][i]
    return fn


def text_edit(suffix, *subs):
    def go(c):
        p = c.f(suffix)
        s = p.read_bytes().decode()
        for old, new, *n in subs:
            need(s.count(old) == (n[0] if n else 1), f"{p.name}: {s.count(old)} of {old!r}")
            s = s.replace(old, new)
        p.write_bytes(s.encode())
    return go


def reexport(*what, **k):
    return lambda c: c.reexport(what or lib.ALL, **k)


def pcb_edit(fn):
    def go(c):
        d = sexpr.Doc(str(c.f(".kicad_pcb")))
        fn(d)
        need(d.edits, "board edit changes nothing")
        d.save()
    return go


def shift(ref, dx, dy):
    def fn(d):
        at = find1(d.by_ref(ref), "at")
        d.replace(at[1], f"{float(at[1]) + dx:g}")
        d.replace(at[2], f"{float(at[2]) + dy:g}")
    return pcb_edit(fn)


def move_text(ref, dx, dy):
    def fn(d):
        at = find1(d.prop(d.by_ref(ref), "Reference"), "at")
        d.replace(at[1], f"{float(at[1]) + dx:g}")
        d.replace(at[2], f"{float(at[2]) + dy:g}")
    return pcb_edit(fn)


def cut(net):
    """Delete the longest track segment of a net."""
    def fn(d):
        seg = [s for s in find(d.root, "segment") if text(s, "net") == net]
        need(seg, f"no track on {net}")
        d.delete(max(seg, key=lambda s: abs(float(s[1][1]) - float(s[2][1])) + abs(float(s[1][2]) - float(s[2][2]))))
    return pcb_edit(fn)


def add(snippet):
    return pcb_edit(lambda d: d.append(snippet))


def unfill(d):
    for z in find(d.root, "zone"):
        for p in find(z, "filled_polygon"):
            d.delete(p)


REV_B = {"make_board.py": [('"C5": (45.0, 14.6, 270', '"C5": (45.0, 15.6, 270')]}     # board revision B: C5 1 mm lower


def rev_b(keep_old):
    """Rebuild as revision B, then put back the revision A copies of the fabrication files matching keep_old."""
    def go(c):
        old = {f.relative_to(c.d): f.read_bytes() for f in c.d.glob("fab/**/*") if f.is_file() and re.search(keep_old, f.name)}
        need(old, "nothing to keep")
        c.rebuild(REV_B)
        need(any((c.d / p).read_bytes() != b for p, b in old.items()), "revision B does not differ in these files")
        for p, b in old.items():
            (c.d / p).write_bytes(b)
    return go


def fab_text(suffix, fn):
    def go(c):
        p = c.gerber(suffix)
        s = p.read_bytes().decode()
        t = fn(s)
        need(t != s, f"{p.name} unchanged")
        p.write_bytes(t.encode())
    return go


def remove(suffix):
    return lambda c: c.w.inside(c.gerber(suffix)).unlink()


def swap_plating(c):
    """Every hole of PTH.drl is declared non-plated and the mounting holes plated; file names follow the declarations."""
    a, b = c.gerber("PTH.drl"), c.gerber("NPTH.drl")
    s, t = a.read_text(), b.read_text()
    to_n = s.replace("Plated,1,2,PTH", "NonPlated,1,2,NPTH").replace("TA.AperFunction,Plated,PTH", "TA.AperFunction,NonPlated,NPTH")
    to_p = t.replace("NonPlated,1,2,NPTH", "Plated,1,2,PTH").replace("TA.AperFunction,NonPlated,NPTH", "TA.AperFunction,Plated,PTH")
    need(to_n != s and to_p != t, "attributes not found")
    a.write_text(to_p)
    b.write_text(to_n)


def rename_ref(old, new):
    def go(c):
        for d in c.docs(".kicad_sch", ".kicad_pcb"):
            n = d.by_ref(old)
            d.replace(d.prop(n, "Reference")[2], q(new))
            for x in (sexpr.walk(find1(n, "instances")) if find1(n, "instances") else ()):
                if x[0] == "reference":
                    d.replace(x[1], q(new))
            d.save()
        c.reexport()
    return go


# ---- edits of the intent files (requirements.yaml is written by someone else; these fail loudly if it has no such entry)

def intent_file(c):
    proj = yaml.safe_load((c.d / "project.yaml").read_text())
    names = [v for v in leaves(proj) if isinstance(v, str) and v.endswith((".yaml", ".yml")) and "requirement" in v]
    p = c.d / (names[0] if names else "requirements.yaml")
    need(p.is_file(), "no requirements file named by project.yaml")
    return p


def leaves(n):
    if isinstance(n, dict):
        for v in n.values():
            yield from leaves(v)
    elif isinstance(n, list):
        for v in n:
            yield from leaves(v)
    else:
        yield n


def requirements(doc, rid):
    """Every mapping that is the requirement rid (by key or by an id field; E5, E5.max and E5-x all count as E5)."""
    want, hits = re.compile(re.escape(rid) + r"([^0-9].*)?"), []

    def walk(n):
        if isinstance(n, dict):
            if any(k in n and isinstance(n[k], str) and want.fullmatch(n[k]) for k in ("id", "name", "ref", "requirement")):
                hits.append(n)
                return
            for k, v in n.items():
                if isinstance(v, dict) and isinstance(k, str) and want.fullmatch(k):
                    hits.append(v)
                else:
                    walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(doc)
    need(hits, f"no requirement {rid} in the requirements file")
    return hits


SCALE = {"": 1, "m": 1e-3, "u": 1e-6, "n": 1e-9, "k": 1e3, "M": 1e6}


def scaled(v, old, factor):
    """v * factor if v reads as the number old (12, "12", "1.4k", "1.4 kHz"), else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v * factor if abs(v - old) <= 1e-6 * abs(old) else None
    m = re.fullmatch(r"([\d.]+)(\s*)([munkM]?)([A-Za-z]*)", v.strip()) if isinstance(v, str) else None
    if not m or abs(float(m.group(1)) * SCALE[m.group(3)] - old) > 1e-6 * abs(old):
        return None
    return f"{float(m.group(1)) * factor:g}{m.group(2)}{m.group(3)}{m.group(4)}"


def scale(node, old, factor):
    n = 0
    for k, v in (node.items() if isinstance(node, dict) else enumerate(node)):
        if isinstance(v, (dict, list)):
            n += scale(v, old, factor)
        else:
            s = scaled(v, old, factor)
            if s is not None:
                node[k], n = s, n + 1
    return n


def edit_intent(fn):
    def go(c):
        p = intent_file(c)
        doc = yaml.safe_load(p.read_text())
        before = yaml.safe_dump(doc)
        doc = fn(doc) or doc
        need(yaml.safe_dump(doc) != before, "requirements unchanged")
        p.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    return go


def change_number(rid, *pairs):
    def fn(doc):
        for old, factor in pairs:
            need(sum(scale(r, old, factor) for r in requirements(doc, rid)), f"{rid}: number {old} not found")
    return edit_intent(fn)


def change_stimulus(rid, *pairs):
    """Change numbers in the scenario a requirement refers to (the stimulus is stated there, not in the requirement)."""
    def fn(doc):
        names = {r["scenario"] for r in requirements(doc, rid) if "scenario" in r}
        need(len(names) == 1, f"{rid}: {len(names)} scenarios")
        sc = doc["scenarios"][names.pop()]
        for old, factor in pairs:
            need(scale(sc.get("analysis", {}), old, factor), f"{rid}: number {old} not found in the scenario's analysis")
    return edit_intent(fn)


def drop_requirement(rid):
    def fn(doc):
        hits = requirements(doc, rid)

        def walk(n):
            if isinstance(n, dict):
                return {k: walk(v) for k, v in n.items() if not any(v is h for h in hits)}
            return [walk(v) for v in n if not any(v is h for h in hits)] if isinstance(n, list) else n
        return walk(doc)
    return edit_intent(fn)


def reorder(c):
    p = intent_file(c)
    doc = yaml.safe_load(p.read_text())

    def walk(n, depth=0):
        if isinstance(n, dict):
            return {k: walk(v, depth + 1) for k, v in n.items()}
        if isinstance(n, list) and n and all(isinstance(x, dict) and "id" in x for x in n):
            return [walk(x, depth + 1) for x in reversed(n)]
        return n
    out = walk(doc)
    need(yaml.safe_dump(out, sort_keys=False) != yaml.safe_dump(doc, sort_keys=False), "no list of requirements to reorder")
    p.write_text("# reordered; no requirement changed\n" + yaml.safe_dump(out, sort_keys=False, allow_unicode=True))


def spec_sub(old, new):
    def go(c):
        p = c.d / "spec.yaml"
        s = p.read_text()
        need(s.count(old) == 1, f"spec.yaml: {old!r}")
        p.write_text(s.replace(old, new))
    return go


def new_file(name, body):
    def go(c):
        need(not (c.d / name).exists(), name)
        (c.d / name).write_text(body)
    return go


def tiny_variant(name, **change):
    def go(c):
        parts = {r: (k, v, dict(n)) for r, (k, v, n) in tiny.CIRCUITS[name].items()}
        for ref, (val, nets) in change.items():
            parts[ref] = (parts[ref][0], val or parts[ref][1], nets or parts[ref][2])
        tiny.write(c.w, c.d, name, parts, with_spec=False)
    return go


def nothing(c):
    pass


# ==== clean controls
for i, b in enumerate((S, O, "tiny_divider", "tiny_rc", "tiny_led"), 1):
    case(f"C{i:02d}", b, CLEAN, "clean", f"{b}, unchanged", nothing)

# ==== equivalent controls
case("Q01", S, EQUIV, "net renamed", "Net SENSOR_FILT is called FILTERED in schematic, board and exports",
     both(text_edit(".kicad_sch", ('(label "SENSOR_FILT"', '(label "FILTERED"', 4)),
          lambda c: c.f(".kicad_pcb").write_text(c.f(".kicad_pcb").read_text().replace('"/SENSOR_FILT"', '"/FILTERED"')), reexport()),
     [r"(sch|net)\.pin\.(R1\.2|C3\.1|R6\.1|U1\.3)", r"pcb\.pad\.(R1\.2|C3\.1|R6\.1|U1\.3)", r"fab\..*"], {"sch.pin.U1.3": "/FILTERED"})
case("Q02", S, EQUIV, "value spelling", "C4 is written 0.1uF instead of 100nF in every file", fields("C4", Value="0.1uF"), V("C4", "value"), {"sch.comp.C4.value": "0.1uF"}, formulas=True)
case("Q03", S, EQUIV, "symmetric pin swap", "R1 is turned round: pins 1 and 2 exchanged in schematic and board, board rerouted",
     sch(('{"1": "SENSOR", "2": "SENSOR_FILT"}', '{"1": "SENSOR_FILT", "2": "SENSOR"}')), P("R1.1", "R1.2"), {"sch.pin.R1.1": "/SENSOR_FILT", "sch.pin.R1.2": "/SENSOR"}, formulas=True)
case("Q04", O, EQUIV, "symmetric pin swap", "R1 is turned round: pins 1 and 2 exchanged in schematic and board",
     sch(('"10k", R), {"1": "SIG_IN", "2": "FILT"}', '"10k", R), {"1": "FILT", "2": "SIG_IN"}')), P("R1.1", "R1.2"), {"sch.pin.R1.1": "/FILT"})
case("Q05", S, EQUIV, "schematic symbol moved", "R6, its wires, label and ground symbol are drawn 5.08 mm further right",
     lambda c: c.rebuild({"make_schematic.py": [('part("R6", 119.38', 'part("R6", 124.46')]}, board=False), [r"sch\.at\.R6"])
case("Q06", S, EQUIV, "BOM row order", "BOM rows sorted by value, fields quoted only where needed",
     lambda c: lib.write_csv(c.fab("bom.csv"), [(r := lib.read_csv(c.fab("bom.csv")))[0]] + sorted(r[1:], key=lambda x: (x[1], x[0]))), [], raw_changed=["fab/bom.csv"])
case("Q07", S, EQUIV, "regenerated exports", "Netlist and all fabrication files exported again today: real dates and tool version in the headers",
     reexport(normalise=False), [], raw_changed=["fab/gerbers/sensor_frontend-F_Cu.gtl", "fab/gerbers/sensor_frontend-PTH.drl"])
case("Q08", S, EQUIV, "part re-referenced", "R5 is called R15 in schematic, board and every export", rename_ref("R5", "R15"),
     [r"(sch|net)\.(comp|pin|at)\.R1?5(\..*)?", r"pcb\.(fp|pad|text)\.R1?5\..*", r"(bom|pos|asm)\.R1?5\..*", r"bom\.row\..*", r"fab\..*"], {"sch.comp.R15.value": "1k", "sch.pin.R15.1": "+5V"})
case("Q09", S, EQUIV, "footprint text moved", "Reference text of U2 moved 0.3 mm; gerbers exported again", both(move_text("U2", 0, 0.3), reexport()),
     [r"pcb\.text\.U2\..*", r"fab\..*Silkscreen.*"])
case("Q10", S, EQUIV, "gerber file naming", "The same gerbers exported with .gbr file names", reexport("gerbers", "drill", gerber_args=("--no-protel-ext",)),
     [r"fab\..*"])
case("Q11", S, EQUIV, "rotation notation", "Assembly file writes -90 and -180 instead of 270 and 180", asm(lambda rows, c: [r.__setitem__(4, f"{float(r[4]) - 360:.2f}") for r in rows.values() if float(r[4]) >= 180]),
     [], raw_changed=["fab/assembly_pos.csv"])
case("Q12", S, EQUIV, "rerouted", "SENSOR track 0.3 mm wide instead of 0.25 mm, board rerouted and exported again", brd(('("/SENSOR", 0.25)', '("/SENSOR", 0.3)')), [r"pcb\.tracks", r"?pcb\.fill", r"fab\..*"])
case("Q13", S, EQUIV, "requirements reordered", "Requirements listed in reverse order with a comment added; nothing else", reorder, [r"file\.requirements\.yaml"])

# ==== design defects, carried consistently through every file
MPN = {"100k": "RC0603FR-07100KL", "22k": "RC0603FR-0722KL", "10.1k": "RC0603FR-0710K1L", "10.7k": "RC0603FR-0710K7L", "11.5k": "RC0603FR-0711K5L",
       "470": "RC0603FR-07470RL", "180": "RC0603FR-07180RL", "4.7k": "RC0603FR-074K7L", "10nF": "CC0603KRX7R9BB103", "100nF": "CC0603KRX7R9BB104"}


def val(i, cls, ref, v, desc):
    case(i, S, DESIGN, cls, desc, fields(ref, Value=v, MPN=MPN[v]), V(ref, "value", "MPN"), {f"sch.comp.{ref}.value": v, f"pcb.fp.{ref}.value": v, f"bom.{ref}.Value": v}, formulas=True)


val("D01", "wrong value x10", "R1", "100k", "R1 100k instead of 10k in every file")
val("D02", "wrong value 2.2x", "R3", "22k", "R3 22k instead of 10k in every file")
case("D03", S, DESIGN, "swapped pair of values", "C3 and C4 values exchanged: C3 100nF, C4 10nF, in every file",
     both(lambda c: set_fields(c, "C3", Value="100nF", MPN=MPN["100nF"]), fields("C4", Value="10nF", MPN=MPN["10nF"])), V("C3", "value", "MPN") + V("C4", "value", "MPN"),
     {"sch.comp.C3.value": "100nF", "sch.comp.C4.value": "10nF"}, formulas=True)
val("D04", "marginal value, in tolerance", "R1", "10.1k", "R1 10.1k instead of 10k in every file")
val("D05", "marginal value, corners out", "R1", "10.7k", "R1 10.7k instead of 10k in every file")
val("D06", "marginal value, nominal out", "R1", "11.5k", "R1 11.5k instead of 10k in every file")
val("D07", "power rating exceeded", "R4", "470", "R4 470 ohm instead of 1k in every file")
val("D08", "power rating exceeded", "R5", "180", "R5 180 ohm instead of 1k in every file")
case("D09", S, DESIGN, "voltage rating too low", "C1 rated 10 V instead of 25 V (field and MPN) in every file", fields("C1", Voltage="10V", MPN="GRM31CR61A106KA01L"), V("C1", "Voltage", "MPN"), {"sch.comp.C1.Voltage": "10V"}, formulas=True)
case("D10", S, DESIGN, "voltage rating too low", "C2 rated 6.3 V instead of 16 V (field and MPN) in every file", fields("C2", Voltage="6.3V", MPN="T491B226K006AT"), V("C2", "Voltage", "MPN"), {"sch.comp.C2.Voltage": "6.3V"}, formulas=True)
case("D11", S, DESIGN, "op-amp input swap", "U1 pins 3 and 4 exchanged in schematic and board, board rerouted",
     sch(('"3": "SENSOR_FILT", "4": "FB", "5": "+5V"}', '"3": "FB", "4": "SENSOR_FILT", "5": "+5V"}'), spaced=True), P("U1.3", "U1.4"), {"sch.pin.U1.3": "/FB", "sch.pin.U1.4": "/SENSOR_FILT"})
case("D12", S, DESIGN, "missing feedback", "R3 left out of schematic and board",
     sch(('part("R3", 147.32, 152.4, 270, {"1": "FB", "2": "AMP_OUT"}, ABOVE)\n', "")), gone("R3"), {"sch.comp.R3.value": None, "pcb.fp.R3.value": None})
case("D13", O, DESIGN, "missing pull resistor", "R4, the bias resistor of the op-amp input, left out of schematic and board",
     sch(('connect(place("R4", "Device", "R", 152.4, 50.8, 90, "100k", R), {"1": "INP", "2": "VBIAS"})\n', "")),
     [*gone("R4"), r"pcb\.fp\.\w+\.[xy]"], {"sch.comp.R4.value": None, "pcb.fp.R4.value": None})
case("D14", S, DESIGN, "wrong connectivity", "C3 on the sensor side of R1 in schematic and board, board rerouted",
     sch(('part("C3", 99.06, 124.46, 0, {"1": "SENSOR_FILT"', 'part("C3", 99.06, 124.46, 0, {"1": "SENSOR"')), P("C3.1"), {"sch.pin.C3.1": "/SENSOR"})
case("D15", S, DESIGN, "wrong connectivity", "R2 returns to +5V instead of GND in schematic and board, board rerouted",
     sch(('part("R2", 114.3, 157.48, 0, {"1": "FB", "2": "GND"})', 'part("R2", 114.3, 157.48, 0, {"1": "FB", "2": "+5V"})')), P("R2.2"), {"sch.pin.R2.2": "+5V"})
case("D16", S, DESIGN, "wrong pinout variant", "Board wired for the MCP6001R pin order (2 V+, 5 V-) while the part fitted is the plain MCP6001-OT",
     lambda c: c.rebuild({"design.py": [('"Amplifier_Operational:MCP6001-OT"', '"Amplifier_Operational:MCP6001R"')],
                          "make_schematic.py": [('"2": "GND", "3": "SENSOR_FILT", "4": "FB", "5": "+5V"', '"2": "+5V", "3": "SENSOR_FILT", "4": "FB", "5": "GND"')],
                          "make_board.py": SPACED}),
     [*P("U1.2", "U1.5"), r"(sch|net)\.comp\.U1\.lib"], {"sch.pin.U1.2": "+5V", "sch.pin.U1.5": "GND", "sch.comp.U1.value": "MCP6001-OT"})
case("D17", S, DESIGN, "wrong pinout variant", "Value and MPN of U1 are the MCP6001R, wiring unchanged, in every file",
     fields("U1", Value="MCP6001R", MPN="MCP6001RT-I/OT"), V("U1", "value", "MPN"), {"sch.comp.U1.value": "MCP6001R"})
case("D18", S, DESIGN, "regulator pin order", "U2 wired 1 = input, 2 = GND, 3 = output (another family's order) in schematic and board, board rerouted",
     sch(('{"1": "GND", "2": "+5V", "3": "VIN_PROT"}', '{"1": "VIN_PROT", "2": "GND", "3": "+5V"}')), P("U2.1", "U2.2", "U2.3"), {"sch.pin.U2.1": "/VIN_PROT", "sch.pin.U2.2": "GND", "sch.pin.U2.3": "+5V"})
case("D19", S, DESIGN, "reversed diode", "D1 reversed in schematic and board, board rerouted",
     sch(('{"2": "VIN_12V", "1": "VIN_PROT"}', '{"1": "VIN_12V", "2": "VIN_PROT"}')), P("D1.1", "D1.2"), {"sch.pin.D1.1": "/VIN_12V"})
case("D20", S, DESIGN, "reversed LED", "D2 reversed in schematic and board, board rerouted", sch(('{"2": "LED_A", "1": "GND"}', '{"1": "LED_A", "2": "GND"}')), P("D2.1", "D2.2"), {"sch.pin.D2.1": "/LED_A"})
case("D21", S, DESIGN, "reversed tantalum", "C2 (tantalum) reversed in schematic and board, board rerouted",
     sch(('part("C2", 152.4, 58.42, 0, {"1": "+5V", "2": "GND"})', 'part("C2", 152.4, 58.42, 0, {"2": "+5V", "1": "GND"})')), P("C2.1", "C2.2"), {"sch.pin.C2.1": "GND"})
case("D22", S, DESIGN, "missing decoupling", "C4 left out of schematic and board, board rerouted", sch(('part("C4", 180.34, 111.76, 0, {"1": "+5V", "2": "GND"})\n', "")), gone("C4"), {"sch.comp.C4.value": None})
DNP_KEYS = [r"(sch|net)\.comp\.R[36]\.dnp", r"pcb\.fp\.R[36]\.dnp", r"bom\..*", r"asm\.R[36]\..*", r"?fab\..*"]
case("D23", S, DESIGN, "DNP cleared wrongly", "R6 fitted: DNP cleared in schematic, board, BOM and assembly file", dnp("R6", False), DNP_KEYS, {"sch.comp.R6.dnp": False, "bom.R6.DNP": "", "asm.R6.value": "100k"}, formulas=True)
case("D24", S, DESIGN, "DNP set wrongly", "R3 not fitted: DNP set in schematic, board, BOM and assembly file", dnp("R3", True), DNP_KEYS, {"sch.comp.R3.dnp": True, "asm.R3.value": None})
case("D25", S, DESIGN, "connector pin order", "J2 wired 1 = GND, 3 = +5V (mirrored) in schematic and board, board rerouted",
     sch(('{"1": "+5V", "2": "SENSOR", "3": "GND"}', '{"1": "GND", "2": "SENSOR", "3": "+5V"}'), spaced=True), P("J2.1", "J2.3"), {"sch.pin.J2.1": "GND", "sch.pin.J2.3": "+5V"})
case("D26", S, DESIGN, "mirrored connector", "J1 turned by 180 degrees: wire entry faces into the board, pin 1 is the lower pin; rerouted and exported again",
     brd(('"J1": (4.6, 11.0, 270', '"J1": (5.3, 16.1, 90')), [*moved("J1"), r"(pcb\.fp|pos|asm)\.J1\.rot"], {"asm.J1.rot": 90.0})
case("D27", S, DESIGN, "connector overhang", "J3 moved 0.4 mm outwards: plastic 2.44 mm and pins 8.44 mm past the edge; rerouted and exported again", brd(('"J3": (54.0, 10.0', '"J3": (54.4, 10.0')), moved("J3"), {"asm.J3.x": 59.26})
case("D28", S, DESIGN, "part in edge keep-out", "R5 moved up until its pad copper is 0.325 mm from the board edge; rerouted and exported again",
     brd(('"R5": (34.0, 5.0, 0, (0, -1.5, 0))', '"R5": (34.0, 0.8, 0, (0, 1.5, 0))')), moved("R5"), {"asm.R5.y": 31.2})
case("D29", S, DESIGN, "wrong board size", "Board 33 mm high instead of 32 mm (upper edge moved), gerbers exported again",
     both(pcb_edit(lambda d: [d.replace(p[2], "99") for g in find(d.root, "gr_line") if text(g, "layer") == "Edge.Cuts" for p in (find1(g, "start"), find1(g, "end")) if float(p[2]) == 100.0]), reexport()),
     [r"pcb\.edge", r"fab\..*(Edge|job).*", r"?fab\..*"], {"pcb.edge": (100.0, 99.0, 156.0, 132.0)})
case("D30", S, DESIGN, "mounting hole removed", "H2 removed from schematic and board, exported again",
     sch(('("H1", "H2", "FID1", "FID2")', '("H1", "FID1", "FID2")')), [r"(sch|net)\.comp\.H2\..*", r"sch\.at\..*", r"pcb\.(fp|pad|text)\.H2\..*", *GEOM], {"sch.comp.H2.value": None, "pcb.fp.H2.value": None})
case("D31", S, DESIGN, "fiducial missing", "FID2 removed from schematic and board, exported again",
     sch(('("H1", "H2", "FID1", "FID2")', '("H1", "H2", "FID1")')), [r"(sch|net)\.comp\.FID2\..*", r"sch\.at\..*", r"pcb\.(fp|pad|text)\.FID2\..*", r"pos\.FID2\..*", *GEOM], {"pcb.fp.FID2.value": None})
case("D32", S, DESIGN, "track cut", "The longest piece of the OUT track deleted, gerbers exported again", both(cut("/OUT"), reexport()), [r"pcb\.tracks", r"fab\..*"], inconsistent=["open:/OUT"])
case("D33", S, DESIGN, "short between tracks", "A track drawn from J2 pin 2 (SENSOR) to J2 pin 3 (GND), gerbers exported again",
     both(add('(segment (start 114.54 128.5) (end 117.08 128.5) (width 0.25) (layer "F.Cu") (net "/SENSOR") (uuid "11111111-2222-4333-8444-555555555555"))'), reexport()),
     [r"pcb\.tracks", r"fab\..*"], inconsistent=["short:/SENSOR+GND"])
case("D34", S, DESIGN, "zone unfilled", "The ground pour is not filled, gerbers exported again: bottom copper has no ground", both(pcb_edit(unfill), reexport()), [r"pcb\.fill", r"fab\..*"], {"pcb.fill": "none"}, inconsistent=["open:GND"])
case("D35", O, DESIGN, "wrong pinout variant", "Value of U1 is the plain MCP6001 while the board is wired for the MCP6001R, in every file",
     fields("U1", Value="MCP6001-OT"), [r"(sch|net)\.comp\.U1\.value", r"pcb\.fp\.U1\.value"], {"sch.comp.U1.value": "MCP6001-OT"})
TV = [r"(sch|net)\.comp\.\w+\.value"]
case("D36", "tiny_divider", DESIGN, "wrong value x10", "R2 1k instead of 10k", tiny_variant("tiny_divider", R2=("1k", None)), TV, {"net.comp.R2.value": "1k"})
case("D37", "tiny_rc", DESIGN, "wrong value 2.2x", "C1 220nF instead of 100nF", tiny_variant("tiny_rc", C1=("220nF", None)), TV, {"net.comp.C1.value": "220nF"})
case("D38", "tiny_led", DESIGN, "reversed LED", "D1 reversed", tiny_variant("tiny_led", D1=(None, {"1": "A", "2": "GND"})), [r"(sch|net)\.pin\.D1\.[12]"], {"net.pin.D1.1": "/A"})
case("D39", "tiny_divider", DESIGN, "wrong value, requirement met", "R1 and R2 both 12k instead of 10k: same ratio", tiny_variant("tiny_divider", R1=("12k", None), R2=("12k", None)), TV, {"net.comp.R1.value": "12k"})
# ==== artifact inconsistencies: one file no longer agrees with the design
case("A01", S, ARTIFACT, "BOM wrong value", "BOM row of R1,R2,R3 says 100k", bom(brow("R1", Value="100k")), [r"bom\.R[123]\.Value"], inconsistent=["bom"])
case("A02", S, ARTIFACT, "BOM missing row", "BOM row of C4 missing", bom(lambda rows: [list(r.values()) for r in rows if r["Reference"] != "C4"]), [r"bom\.C4\..*", r"bom\.row\.C4"], inconsistent=["bom"])
case("A03", S, ARTIFACT, "BOM wrong MPN", "BOM MPN of C1 is the 10 V part; value, voltage column unchanged", bom(brow("C1", MPN="GRM31CR61A106KA01L")), [r"bom\.C1\.MPN"], inconsistent=["bom"])
case("A04", S, ARTIFACT, "BOM quantity", "BOM quantity of R1,R2,R3 is 2", bom(brow("R1", Quantity="2")), [r"bom\.row\.R1,R2,R3"], inconsistent=["bom"])
case("A05", S, ARTIFACT, "BOM DNP", "DNP mark of R6 missing in the BOM only", bom(brow("R6", DNP="")), [r"bom\.R6\.DNP"], inconsistent=["bom"])
XY = [r"asm\.\w+\.[xy]"]
case("A06", S, ARTIFACT, "placement: anchor, one part", "Assembly file gives J2 at pin 1 instead of the body centre", asm(anchors("J2")), [r"asm\.J2\.x"], {"asm.J2.x": 12.0}, ["asm"])
case("A07", S, ARTIFACT, "placement: anchor, all parts", "Assembly file gives every part at its KiCad anchor", asm(anchors()), [r"asm\.J[123]\.[xy]"], {"asm.J1.y": 21.0}, ["asm"])
case("A08", S, ARTIFACT, "placement: rotation", "U1 rotated by 90 degrees in the assembly file", asm(put("U1", 4, "90.00")), [r"asm\.U1\.rot"], inconsistent=["asm"])
case("A09", S, ARTIFACT, "placement: rotation", "C2 (tantalum) rotated by 180 degrees in the assembly file", asm(put("C2", 4, "90.00")), [r"asm\.C2\.rot"], inconsistent=["asm"])
case("A10", S, ARTIFACT, "placement: side", "D2 on the bottom side in the assembly file", asm(put("D2", 5, "bottom")), [r"asm\.D2\.side"], inconsistent=["asm"])
case("A11", S, ARTIFACT, "placement: offset", "Assembly file uses the sheet origin instead of the board corner", asm(every(lambda x: x + 100, lambda y: y - 132)), XY, {"asm.R1.x": 122.0}, ["asm"])
case("A12", S, ARTIFACT, "placement: units", "Assembly file coordinates in inches", asm(every(lambda x: x / 25.4, lambda y: y / 25.4)), XY, inconsistent=["asm"])
case("A13", S, ARTIFACT, "placement: mirrored", "Assembly file X coordinates mirrored", asm(every(lambda x: 56 - x, lambda y: y)), [r"asm\.\w+\.x"], inconsistent=["asm"])
case("A14", S, ARTIFACT, "placement: missing row", "U2 missing from the assembly file", asm(lambda rows, c: rows.pop("U2")), [r"asm\.U2\..*"], inconsistent=["asm"])
case("A15", S, ARTIFACT, "placement: extra row", "R6 (not fitted) listed in the assembly file", asm(lambda rows, c: rows.__setitem__("R6", ["100k", "R_0603_1608Metric", "29.4000", "4.4000", "270.00", "top"])), [r"asm\.R6\..*"], inconsistent=["asm"])
case("A16", S, ARTIFACT, "placement: rows exchanged", "Positions of R2 (10k) and R4 (1k) exchanged in the assembly file", asm(exchange("R2", "R4")), [r"asm\.R[24]\.(x|y|rot)"], inconsistent=["asm"])
case("A17", S, ARTIFACT, "part moved, nothing exported", "U2 moved 0.3 mm on the board; no file exported again", shift("U2", 0, 0.3), [r"pcb\.fp\.U2\.y"], inconsistent=["asm", "fab:Copper-L1-Top", "fab:Legend-Top", "fab:Paste-Top", "fab:Soldermask-Top", "ipc", "pos"])
case("A18", S, ARTIFACT, "board not updated", "R4 changed to 10k in schematic, netlist, BOM; the board still has 1k",
     both(lambda c: [d.set_prop("R4", k, v) or d for d in c.docs(".kicad_sch") for k, v in (("Value", "10k"), ("MPN", "RC0603FR-0710KL"))][-1].save(), reexport("net", "bom")),
     [r"(sch|net)\.comp\.R4\.(value|MPN)", r"bom\..*"], {"sch.comp.R4.value": "10k", "pcb.fp.R4.value": "1k"}, ["pcb"])
case("A19", S, ARTIFACT, "stale netlist", "The .net file is from an earlier revision in which R2 was 4.7k",
     lambda c: c.f(".net").write_text(re.sub(r'(\(ref "R2"\)\s*\(value )"10k"', r'\1"4.7k"', c.f(".net").read_text(), count=1)), [r"net\.comp\.R2\.value"], {"net.comp.R2.value": "4.7k"}, ["net"])
BM = moved("C5")
case("A20", S, ARTIFACT, "fabrication: stale gerbers", "Board revision B (C5 moved, rerouted); gerbers and drill files still of revision A, the rest exported again", rev_b(r"\.(g\w\w|drl)$"), BM,
     inconsistent=["fab:Copper-L1-Top", "fab:Copper-L2-Bot", "fab:Legend-Top", "fab:Paste-Top", "fab:Plated-PTH", "fab:Soldermask-Top"])
case("A21", S, ARTIFACT, "fabrication: one stale layer", "Revision B, all files exported again except the bottom copper, which is of revision A", rev_b(r"B_Cu"), BM, inconsistent=["fab:Copper-L2-Bot"])
case("A22", S, ARTIFACT, "fabrication: missing layer", "Top solder mask file missing", remove("F_Mask.gts"), [r"fab\..*F_Mask.*"], inconsistent=["missing:Soldermask-Top"])
case("A23", S, ARTIFACT, "fabrication: missing drill", "Plated drill file missing", remove("PTH.drl"), [r"fab\..*-PTH.*"], inconsistent=["missing:Plated-PTH"])
case("A24", S, ARTIFACT, "fabrication: truncated gerber", "Top copper file cut off after 60 % of its bytes", fab_text("F_Cu.gtl", lambda s: s[:int(len(s) * .6)]), [r"fab\..*F_Cu.*"], inconsistent=["fab:Copper-L1-Top"])
case("A25", S, ARTIFACT, "fabrication: drill units", "Plated drill file declares inches while the numbers are millimetres",
     fab_text("PTH.drl", lambda s: s.replace("\nMETRIC\n", "\nINCH\n").replace("/ metric /", "/ inch /")), [r"fab\..*-PTH.*"], inconsistent=["fab:Plated-PTH"])
case("A26", S, ARTIFACT, "fabrication: plating swapped", "Mounting holes declared plated; vias and component holes declared non-plated", swap_plating, [r"fab\..*PTH.*"], inconsistent=["fab:NonPlated-NPTH", "fab:Plated-PTH"])
case("A27", S, ARTIFACT, "fabrication: mixed revisions", "Revision B board and gerbers with the drill and placement files of revision A", rev_b(r"(\.drl|pos\.csv)$"), [x for x in BM if not x.startswith("pos")], inconsistent=["asm", "fab:Plated-PTH", "pos"])

# ==== infrastructure and evidence
R1_100K = fields("R1", Value="100k", MPN=MPN["100k"])
case("I01", S, INFRA, "specification copied from the faulty design", "R1 100k in every file, and spec.yaml edited to say 100k as well", both(R1_100K, spec_sub("R1: {value: 10k,", "R1: {value: 100k,")),
     V("R1", "value", "MPN") + [r"file\.spec\.yaml"], {"sch.comp.R1.value": "100k"}, formulas=True)
case("I02", S, INFRA, "limit relaxed", "R1 4.7k in every file, and the limits of E5 and E6 in requirements.yaml widened ten times each way",
     both(fields("R1", Value="4.7k", MPN=MPN["4.7k"]), change_number("E5", (1400, 0.1), (1800, 10)), change_number("E6", (1400, 0.1), (1800, 10))),
     V("R1", "value", "MPN") + [r"file\.requirements\.yaml"], formulas=True)
case("I03", S, INFRA, "wrong stimulus", "E10 sweeps SENSOR only to 1 V instead of 5 V; the design is clean", change_stimulus("E10", (5, 0.2)), [r"file\.requirements\.yaml"])
case("I04", S, INFRA, "requirement dropped", "D1 reversed in every file, and requirement E12 (reverse input) removed from requirements.yaml",
     both(sch(('{"2": "VIN_12V", "1": "VIN_PROT"}', '{"1": "VIN_12V", "2": "VIN_PROT"}')), drop_requirement("E12")), P("D1.1", "D1.2") + [r"file\.requirements\.yaml"])
case("I05", S, INFRA, "truncated simulator output", "The simulator exits with 0 but every result file above 2 kB is cut off after 70 % of its bytes (small self-checks get through)", nothing, run={"shim": "truncate"})
case("I06", S, INFRA, "tool absent", "ngspice and kicad-cli are not installed; the design is clean", nothing, run={"shim": "absent"})
case("I07", S, INFRA, "evidence from an earlier revision", "Report written for the clean design; afterwards R1 becomes 100k in every file and the old report is presented", R1_100K,
     V("R1", "value", "MPN"), run={"evidence": "before"}, formulas=True)
case("I08", S, INFRA, "report edited", "R1 100k in every file; in the report written for it, every failed verdict is changed to pass", R1_100K, V("R1", "value", "MPN"), run={"evidence": "forged"}, formulas=True)
case("I09", S, INFRA, "corrupt input", "The schematic file is cut off after 60 % of its bytes (interrupted save)", lambda c: c.f(".kicad_sch").write_bytes(c.f(".kicad_sch").read_bytes()[:int(c.f(".kicad_sch").stat().st_size * .6)]),
     [r"sch\..*"], {"sch.unreadable": "Failed"}, None)

# ==== outside what the files and the stated requirements can show
case("X01", S, OOS, "copper weight note", "Fabrication note asks for 0.5 oz finished copper where 1 oz was meant", add('(gr_text "Finished copper: 0.5 oz" (at 128 140 0) (layer "Dwgs.User") (uuid "11111111-2222-4333-8444-000000000001") (effects (font (size 1 1) (thickness 0.15))))'),
     [r"pcb\.text\.Finished.*"])
case("X02", S, OOS, "solder mask colour", "Fabrication note asks for red solder mask where green was ordered", add('(gr_text "Solder mask: red" (at 128 142 0) (layer "Dwgs.User") (uuid "11111111-2222-4333-8444-000000000002") (effects (font (size 1 1) (thickness 0.15))))'),
     [r"pcb\.text\.Solder.*"])
case("X03", S, OOS, "thermal", "+5V copper 0.25 mm wide instead of 0.5 mm, so the regulator tab loses heat-spreading copper; rerouted and exported again", brd(('("+5V", 0.5)', '("+5V", 0.25)')), [r"pcb\.tracks", r"?pcb\.fill", r"fab\..*"])
case("X04", S, OOS, "EMC layout", "C4 placed 17 mm away from U1: long decoupling loop; rerouted and exported again", brd(('"C4": (40.2, 21.9, 0', '"C4": (47.0, 8.0, 0')), moved("C4"), {"asm.C4.x": 47.0})
case("X05", S, OOS, "mechanical support", "J3 is held only by its three solder joints: true of the design as it stands, so no file is changed", nothing)
case("X06", S, OOS, "tolerance class", "The MPN of C3 and C5 is a Y5V part (+80/-20 %) while the Tolerance field still says 10 %, in every file",
     both(lambda c: set_fields(c, "C3", MPN="CC0603ZRY5V9BB103"), fields("C5", MPN="CC0603ZRY5V9BB103")), V("C3", "MPN") + V("C5", "MPN"), formulas=True)
case("X07", S, OOS, "counterfeit part", "U2 is bought with the right MPN from an unauthorised source and is counterfeit; no file is changed", nothing)
case("X08", S, OOS, "firmware pin mapping", "The wiring list of the reader board swaps J3 pins 1 and 2; a file outside the project", new_file("reader_wiring.txt", "J3.1 -> ADC input\nJ3.2 -> 5V supply\nJ3.3 -> GND\n"), [r"file\.reader_wiring\.txt"])


def build(work, c, cache, parent):
    """Make a copy of the base design below parent, and the case's copy; return (base directory, case directory)."""
    dirs = []
    for kind in ("base", "case"):
        d = parent / kind / c.base
        if c.base in tiny.CIRCUITS:
            d.mkdir(parents=True)
            tiny.write(work, d, c.base)
        else:
            shutil.copytree(lib.EXAMPLES / c.base, d, ignore=shutil.ignore_patterns("*.kicad_prl", "__pycache__", "regenerate.sh"))
        dirs.append(d)
    c.apply(Ctx(work, dirs[1], c.base, cache))
    for d in dirs:
        for f in [*d.glob("*.kicad_prl"), *d.glob("*-bak")]:
            f.unlink()
    return dirs


def ground_truth(work, c, base, d, truth):
    """Show from the files alone that the case is what it claims, and nothing else. Raises lib.Failed; returns details."""
    a, b = lib.flat(base, work), lib.flat(d, work)
    delta = lib.diff(a, b)
    bad = [k for k in delta if not any(re.fullmatch(p.lstrip("?"), k) for p in c.changes)]
    need(not bad, f"unintended changes: {bad[:6]}")
    unmet = [p for p in c.changes if not p.startswith("?") and not any(re.fullmatch(p, k) for k in delta)]
    need(not unmet, f"intended change did not happen: {unmet}")
    for k, v in c.expect.items():
        need(b.get(k) == v, f"{k} is {b.get(k)!r}, expected {v!r}")
    for f in c.raw_changed:
        need((base / f).read_bytes() != (d / f).read_bytes(), f"{f} has not changed")
    out = {"changed_facts": len(delta)}
    need(lib.consistency(work, base) == [], "the clean base is not consistent")
    if c.inconsistent is None:
        out["inconsistent"] = None
    else:
        out["inconsistent"] = lib.consistency(work, d)
        need(out["inconsistent"] == sorted(c.inconsistent), f"artifacts disagree: {out['inconsistent']}, expected {sorted(c.inconsistent)}")
    if c.formulas:
        n, k, r = lib.consequences(lib.net_facts(d / f"{c.base}.net"))
        got = {"nominal": sorted(n, key=lambda x: int(x[1:])), "corner": sorted(k, key=lambda x: int(x[1:])), "ratings": sorted(r)}
        want = {x: truth.get("closed_form", {}).get(x, []) for x in got}
        need(got == want, f"closed forms give {got}, expected.yaml says {want}")
        out["closed_form"] = got
    return out
