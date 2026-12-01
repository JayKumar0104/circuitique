"""Builders shared by the simulation tests (no tests of its own)."""
import pytest

from circuitique.netlist import load_netlist
from circuitique.verify.engines.base import Context
from circuitique.verify.engines.ngspice import NgspiceEngine
from circuitique.verify.model import Requirement
from circuitique.verify.project import Intent, Project
from circuitique.verify.spice import simulate as simmod

STOCK_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"
NGSPICE = simmod.find()
needs_ngspice = pytest.mark.skipif(NGSPICE is None, reason="ngspice is not installed")

OPAMP = """* ideal single pole op-amp
.subckt IDEAL_AMP inp inn out vee
rid inp inn 1e9
e1 x vee inp inn 1e6
r1 x out 1
.ends
.subckt VCVS inp out vee
rid inp vee 1e9
e1 out vee inp vee 5
.ends
.model DTEST D(is=1e-14 n=1)
"""


def q(s):
    return '"' + s + '"'


def netlist(parts, nets, uri=STOCK_URI):
    """parts: {ref: (lib, libpart, value, extra)}, extra may hold footprint, fields {..}, dnp; nets: {name: ["R1.1", ...]}."""
    out = ['(export (version "E") (design (source "x.kicad_sch") (tool "Eeschema 10.0.8")) (components']
    for ref, (lib, lp, value, *rest) in parts.items():
        ex = rest[0] if rest else {}
        fields = "".join(f"(field (name {q(k)}) {q(v)})" for k, v in ex.get("fields", {}).items())
        props = "".join(f"(property (name {q(k)}) (value {q(v)}))" for k, v in ex.get("fields", {}).items())
        if ex.get("dnp"):
            props += '(property (name "dnp"))'
        out.append(f"(comp (ref {q(ref)}) (value {q(value)}) (footprint {q(ex.get('footprint', 'F:P'))}) (fields {fields}) "
                   f"(libsource (lib {q(lib)}) (part {q(lp)})) {props})")
    out.append(f') (libraries (library (logical "Device") (uri {q(uri)}))) (nets')
    for i, (name, pins) in enumerate(nets.items(), 1):
        nodes = "".join(f"(node (ref {q(p.rpartition('.')[0])}) (pin {q(p.rpartition('.')[2])}))" for p in pins)
        out.append(f'(net (code {q(str(i))}) (name {q(name)}) {nodes})')
    out.append("))")
    return "\n".join(out)


def R(value, **kw):
    return ("Device", "R", value, kw)


def C(value, **kw):
    return ("Device", "C", value, kw)


def L(value, **kw):
    return ("Device", "L", value, kw)


def J(value="Conn", **kw):
    return ("Connector_Generic", "Conn_01x03", value, kw)


OPEN_J = {"J1": {"expect_value": "Conn", "open": True}}


class Bench:
    """A small project on disk."""

    def __init__(self, path, parts, nets, *, models=None, scenarios=None, requirements=(), components=None, uri=STOCK_URI, files=None):
        self.path = path
        self.parts, self.nets = dict(parts), {k: list(v) for k, v in nets.items()}
        (path / "x.net").write_text(netlist(parts, nets, uri))
        for n, t in (files or {}).items():
            (path / n).write_text(t) if isinstance(t, str) else (path / n).write_bytes(t)
        reqs = []
        for i, r in enumerate(requirements):
            r = dict(r)
            reqs.append(Requirement(r.pop("id", f"Q{i + 1}"), r.pop("kind"), "", "", r.pop("scenario", next(iter(scenarios or {"": 0}))
                                    if r.get("kind") != "sim.deck_matches_kicad" else None), r))
        intent = Intent(models=dict(OPEN_J) if models is None else models, scenarios=scenarios or {}, requirements=reqs, components=components or {})
        self.project = Project("t", str(path), str(path / "project.yaml"), str(path / "intent.yaml"), {"netlist": str(path / "x.net")}, intent)

    @property
    def design(self):
        return load_netlist(str(self.path / "x.net"))

    def run(self, **kw):
        eng = NgspiceEngine()
        assert eng.validate(self.project) == []
        (self.path / "work").mkdir(exist_ok=True)
        ctx = Context(self.project, design=self.design, workdir=str(self.path / "work"), timeout=kw.pop("timeout", 30), **kw)
        self.res = eng.run(ctx, self.project.intent.requirements)
        self.by = {r.requirement: r for r in self.res.results}
        assert set(self.by) == {r.id for r in self.project.intent.requirements} and len(self.res.results) == len(self.by)
        return self.by

    def one(self, **kw):
        return next(iter(self.run(**kw).values()))


def value(r, name=None):
    return next(m.value for m in r.measurements if name is None or m.name == name)


DIV_PARTS = {"J1": J(), "R1": R("10k"), "R2": R("10k")}
DIV_NETS = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}


def op(dc="5 V", **kw):
    return {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": dc}}, "analysis": {"type": "op"}, **kw}}


def ac(start="10 Hz", stop="100 kHz", ppd="50", **kw):
    return {"ac": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0 V", "ac": "1 V"}},
                   "analysis": {"type": "ac", "start": start, "stop": stop, "points_per_decade": ppd}, **kw}}


def step(stop="1 ms", max_step="1 us", pulsed="1 V", rise="1 ns", delay="10 us", **kw):
    return {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3",
                   "pulse": {"initial": "0 V", "pulsed": pulsed, "delay": delay, "rise": rise, "fall": "1 ns", "width": "10 s"}}},
                   "analysis": {"type": "tran", "stop": stop, "max_step": max_step}, **kw}}


def divider(tmp_path, reqs, parts=None, nets=None, scenarios=None, **kw):
    return Bench(tmp_path, {**DIV_PARTS, **(parts or {})}, nets or DIV_NETS, scenarios=scenarios or op(), requirements=reqs, **kw)


def rc(tmp_path, reqs, scenarios, r="10k", c="10nF", **kw):
    return Bench(tmp_path, {"J1": J(), "R1": R(r), "C1": C(c)},
                 {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]},
                 scenarios=scenarios, requirements=reqs, **kw)
