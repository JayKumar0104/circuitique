"""Builders shared by the statistics tests (no tests of its own)."""
import os
import stat
import sys

import pytest

from circuitique.verify.engines.base import Context
from circuitique.verify.engines.statistics import StatisticsEngine
from circuitique.verify.model import Requirement
from circuitique.verify.stats import sampler
from test_spice_support import DIV_NETS, DIV_PARTS, NGSPICE, Bench, needs_ngspice, op

needs_sampler = pytest.mark.skipif(bool(sampler.missing()), reason="spicefault is not installed")
posix = pytest.mark.skipif(os.name != "posix", reason="needs executable scripts")
UNIFORM = {"R*": {"dist": "uniform", "tolerance": "1 %", "source": "test"}}


def V(lo=None, hi=None, at="J1.2", **kw):
    return {"id": "V1", "kind": "sim.voltage", "at": at, **({"min": lo} if lo else {}), **({"max": hi} if hi else {}), **kw}


def stat_req(kind, rid="S", **params):
    return Requirement(rid, kind, "", "", None, params)


def rate(of="V1", samples="200", seed="1", max_rate="5 %", confidence="95 %", rid="S", **kw):
    return stat_req("stat.violation_rate", rid, of=of, samples=samples, seed=seed, max_rate=max_rate, confidence=confidence, **kw)


def bench(path, sims, stats, *, tolerances=UNIFORM, faults=None, parts=None, nets=None, scenarios=None, options=None, **kw):
    b = Bench(path, parts or DIV_PARTS, nets or DIV_NETS, scenarios=scenarios or op(), requirements=sims, **kw)
    b.project.intent.tolerances = dict(tolerances)
    b.project.intent.faults = dict(faults or {})
    b.project.intent.requirements += stats
    b.project.engines = {"statistics": {k: str(v) for k, v in (options or {}).items()}}
    return b


def run(b, timeout=120.0, **kw):
    eng = StatisticsEngine()
    assert eng.validate(b.project) == []
    (b.path / "work").mkdir(exist_ok=True)
    ctx = Context(b.project, design=b.design, workdir=str(b.path / "work"), timeout=timeout, **kw)
    reqs = [r for r in b.project.intent.requirements if r.kind in eng.kinds]
    b.res = eng.run(ctx, reqs)
    assert [r.requirement for r in b.res.results] == [r.id for r in reqs]
    return {r.requirement: r for r in b.res.results}


def one(b, **kw):
    return next(iter(run(b, **kw).values()))


def analysis(r):
    return r.scope["analysis"]


def wrapper(tmp_path, monkeypatch, body):
    """A stand-in for ngspice in a private directory. ``body`` is Python; ``deck`` is the deck text, ``real()`` runs the real
    program, ``sample`` is true for anything but the self-test and the version query."""
    d = tmp_path / "fake"
    d.mkdir()
    path = d / "ngspice"
    path.write_text(f"#!{sys.executable}\nimport hashlib, os, re, sys, time\nargs = sys.argv[1:]\n"
                    f"def real(): os.execv({NGSPICE!r}, [{NGSPICE!r}, *args])\n"
                    "if '-v' in args: real()\ndeck = open('deck.cir').read()\nsample = len(deck) > 0 and 'DC 10.0' not in deck\n"
                    "if not sample: real()\n" + body + "\nreal()\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", str(path))
    return path


__all__ = ["needs_ngspice", "needs_sampler", "posix"]
