"""Simulation engine: ngspice (external program) computes; Circuitique builds the deck, guards the run and judges."""
from __future__ import annotations

from fnmatch import fnmatchcase
import os
import time

from ...model import LoadError, decode_input, read_input
from ..evidence import kicad_identity
from ..kicad_cli import KicadCli
from ..project import sheet_files
from ..model import Capability, EngineResult, Finding, RequirementResult, Status, Validity, Verdict
from ..quantity import show
from ..spice import crosscheck
from ..spice.bindings import parse_binding
from ..spice.deck import build_deck, last_point, netlist_flags
from ..spice.measure import (KINDS, RATING_UNIT, RatingError, Unmeasurable, _ref, as_measurements, beyond_supply, decimate, judge, limits, measure,
                             no_evidence, precheck, range_violations, rating_limit, read_scenarios, signal, stress, unit_of, validate, validate_component, _db)
from ..spice.simulate import QUALIFIED, find, identity, selftest, simulate
from .base import Context, Engine, not_verified

CROSS = "sim.deck_matches_kicad"


class NgspiceEngine(Engine):
    """Simulation requirements (``sim.*``) and electrical ratings (``rating.*``) on a deck built from the actual netlist."""

    name = "ngspice"
    origin = "external"
    kinds = KINDS

    def probe(self, project=None) -> Capability:
        exe = find()
        if not exe:
            return Capability(self.name, False, None, None, self.origin, self.kinds, "ngspice was not found (PATH or CIRCUITIQUE_NGSPICE)")
        version, _ = identity(exe)
        detail = ("ngspice (external, separate process) computes; deck construction, model file checks, acceptance rules, measurements "
                  "and verdicts are Circuitique's own")
        if version is None:
            return Capability(self.name, False, None, exe, self.origin, self.kinds, "the program found does not identify itself as ngspice")
        return Capability(self.name, True, version, exe, self.origin, self.kinds, detail)

    def validate(self, project) -> list:
        scenarios, bad = read_scenarios(project.intent)
        for key, raw in project.intent.models.items():
            try:
                parse_binding(key, raw)
            except LoadError as e:
                bad.append(str(e))
                continue
            for rid in (raw.get("assumes") or []):
                if project.intent.requirement(rid) is None:
                    bad.append(f"model {key}: assumes names an unknown requirement {rid!r}")
        for key, raw in project.intent.components.items():
            bad += validate_component(key, raw)
        for r in project.intent.requirements:
            if r.kind in self.kinds:
                bad += validate(r, scenarios)
        return bad

    def run(self, ctx: Context, requirements: list) -> EngineResult:
        t0 = time.monotonic()
        cap = self.probe(ctx.project)
        res = EngineResult(self.name, Status.COMPLETED, version=cap.version, inputs=["netlist"])
        if ctx.design is None:
            return _stop(res, requirements, Status.UNSUPPORTED, ctx.load_errors.get("netlist") or "the project names no netlist")
        if not cap.available:
            return _stop(res, requirements, Status.UNAVAILABLE, cap.detail)
        problems = self.validate(ctx.project)
        if problems:
            return _stop(res, requirements, Status.UNSUPPORTED, "; ".join(problems[:5]))
        version, sha = identity(cap.executable)
        res.config = {"simulator": "ngspice", "version": version, "binary_sha256": sha, "qualified_version": QUALIFIED,
                      "invocation": "-n -b -r out.raw deck.cir", "scenarios": {}}
        cross = [r for r in requirements if r.kind == CROSS]
        sims = [r for r in requirements if r.kind != CROSS]
        if sims:
            status, msg = selftest(cap.executable, ctx.scratch("selftest"), min(ctx.timeout, 20.0), ctx.cancel)
            if status is not Status.COMPLETED:
                return _stop(res, requirements, status, msg)
        extra = [] if version == QUALIFIED else [f"ngspice {version} was not qualified (tested: {QUALIFIED}); only the built-in self-test was passed"]
        try:
            dnp, notes = netlist_flags(ctx.project)
        except LoadError as e:
            return _stop(res, requirements, Status.UNSUPPORTED, str(e))
        order = list(dict.fromkeys(r.scenario for r in sims))
        for name in order:
            group = [r for r in sims if r.scenario == name]
            if ctx.cancel.is_set():
                res.results += not_verified(group, self.name, Status.CANCELLED, "the run was cancelled")
                continue
            self._scenario(ctx, res, name, group, cap.executable, dnp, [*notes, *extra])
        for r in cross:
            res.results.append(self._cross(ctx, res, r))
        if ctx.cancel.is_set():
            res.status, res.message = Status.CANCELLED, "the run was cancelled"
        res.runtime_s = time.monotonic() - t0
        return res

    # ---- one scenario

    def _scenario(self, ctx, res, name, group, exe, dnp, notes) -> None:
        deck = build_deck(ctx.design, ctx.project, name, dnp=dnp, notes=notes)
        res.extra_inputs.update(deck.files)
        scope = {"scenario": name, "parts": list(deck.parts), "models": dict(deck.models), "left_out": list(deck.dnp), "inputs": ["netlist"],
                 "nets": {}}
        cfg = {"temperature_degC": deck.scenario.temperature, "analysis": deck.scenario.analysis.type, "models": dict(deck.models),
               "node_map": {n: deck.labels.get(n, n) for n in ["0", *deck.circuit_nodes()] if n in deck.labels}}
        res.config["scenarios"][name] = cfg
        seen = {f.key for f in res.findings}
        for kind, why, items in deck.blocked:
            f = Finding(self.name, kind, f"scenario {name}: {why}", [name, *items])
            if f.key not in seen:
                res.findings.append(f)

        def answer(r, verdict, reason, validity, status, **kw):
            res.results.append(RequirementResult(r.id, verdict, reason, self.name, validity, status, scope=dict(scope),
                                                 caveats=list(deck.caveats), limits=kw.get("limits", {}), measurements=kw.get("measurements", [])))

        if deck.unbound:
            why = "; ".join(f"{ref}: {w}" for ref, w in deck.unbound[:4]) + (f" (and {len(deck.unbound) - 4} more)" if len(deck.unbound) > 4 else "")
            for r in group:
                answer(r, Verdict.NOT_VERIFIED, f"not simulated, because the deck is not tied to the actual design. {why}", Validity.UNBOUND, Status.UNSUPPORTED)
            return
        if deck.unsupported:
            for r in group:
                answer(r, Verdict.NOT_VERIFIED, "; ".join(deck.unsupported[:4]), Validity.NONE, Status.UNSUPPORTED)
            return
        todo = []
        for r in group:
            early = precheck(r, deck)
            if early:
                answer(r, early[0], early[1], Validity.VALID if early[0] is Verdict.FAIL else Validity.NONE, Status.COMPLETED if early[0] is Verdict.FAIL else Status.UNSUPPORTED, limits=_limit_text(r))
            else:
                todo.append(r)
        if not todo:
            return
        if deck.blocked:
            for r in todo:
                answer(r, Verdict.INDETERMINATE, "not simulated: " + "; ".join(w for _, w, _ in deck.blocked[:3]), Validity.NONE, Status.UNSUPPORTED)
            return
        cfg["deck"], cfg["deck_sha256"] = deck.render(), deck.digest()
        sim = simulate(deck, exe, workdir=ctx.scratch("ngspice"), timeout=ctx.timeout, cancel=ctx.cancel)
        if sim.status is not Status.COMPLETED:
            for r in todo:
                answer(r, Verdict.NOT_VERIFIED, f"the simulation did not produce a usable result. {sim.message}", Validity.NONE, sim.status)
            return
        deck.caveats += sim.notes
        if sim.found:
            res.findings.append(Finding(self.name, "sim.unstable", f"scenario {name}: {sim.found[0][1]}", [name]))
        for why in deck.unfed:
            res.findings.append(Finding(self.name, "sim.unfed_pin", f"scenario {name}: {why}", [name]))
        for why in deck.unranged:
            res.findings.append(Finding(self.name, "sim.no_supply_range", f"scenario {name}: {why}", [name], "warning"))
        outside = range_violations(sim)
        if outside or beyond_supply(sim):
            res.findings.append(Finding(self.name, "sim.outside_model_range", f"scenario {name}: {'; '.join([*outside, *beyond_supply(sim)])}", [name], "warning"))
        marks = []
        for r in todo:
            verdict, reason, kw = self._judge(ctx, r, sim, marks)
            validity, weak = kw.pop("validity", Validity.VALID), kw.pop("weak", "")
            if outside and verdict in (Verdict.PASS, Verdict.FAIL):
                verdict, reason = Verdict.INDETERMINATE, f"a model is used outside its stated range: {'; '.join(outside[:2])}. Simulated: {reason}"
            if weak and verdict is Verdict.PASS:
                verdict, reason = Verdict.INDETERMINATE, f"{weak}. Simulated: {reason}"
            given = assumed_by(ctx.project, deck, r.id)
            if given and verdict is Verdict.PASS:
                verdict, reason = Verdict.INDETERMINATE, f"the model of {', '.join(given)} assumes what this requirement asks, so the result is no evidence for it. Simulated: {reason}"
            doubt = _doubt(sim, r)
            if doubt and verdict in (Verdict.PASS, Verdict.FAIL):
                verdict, reason = Verdict.INDETERMINATE, f"{doubt}. Computed at that point: {reason}"
            answer(r, verdict, reason, validity, Status.COMPLETED, **kw)
            res.measurements += kw.get("measurements", [])
        wave = waveform(sim, todo, marks)
        if wave:
            res.waveforms[name] = wave

    def _judge(self, ctx, r, sim, marks) -> tuple:
        kw = {"limits": _limit_text(r)}
        try:
            if r.kind in RATING_UNIT:
                lo, (hi, how) = None, rating_limit(r, ctx.project, ctx.design)
                kw["limits"] = {"max": f"{show(hi, RATING_UNIT[r.kind])}: {how}"}
            else:
                lo, hi = limits(r)
            fine, coarse = measure(r, sim), measure(r, sim, sim.coarse)
        except RatingError as e:
            return Verdict.NOT_VERIFIED, str(e), {**kw, "validity": Validity.UNBOUND if e.unbound else Validity.NONE}
        except Unmeasurable as e:
            return e.verdict, str(e), kw
        verdict, reason, margin, unc = judge(fine, coarse, lo, hi)
        kw["weak"] = no_evidence(r, sim, fine) if verdict is Verdict.PASS else ""
        kw["measurements"] = as_measurements(r, fine, margin, unc)
        marks += [{"requirement": r.id, "unit": unit_of(r), **m, **({"min": lo} if lo is not None else {}), **({"max": hi} if hi is not None else {})}
                  for m in (fine.marks or [{"type": "level"}])]
        if r.kind in RATING_UNIT:
            reason += f" ({kw['limits']['max']})"
        return verdict, reason, kw

    # ---- KiCad cross-check

    def _cross(self, ctx, res, r) -> RequirementResult:
        sch = ctx.project.artifact("schematic")

        def out(verdict, reason, status, validity=Validity.NONE, caveats=()):
            return RequirementResult(r.id, verdict, reason, self.name, validity, status, scope={"inputs": ["schematic", "netlist"]}, caveats=list(caveats))

        if not sch or not os.path.isfile(sch):
            return out(Verdict.NOT_VERIFIED, "the project names no schematic", Status.UNSUPPORTED)
        res.inputs = sorted({*res.inputs, "schematic"})
        res.config["kicad_cli"] = kicad_identity()      # only with a cross-check: nothing else here depends on it
        kc = KicadCli(ctx.scratch("kicad"), timeout=ctx.timeout, cancel=ctx.cancel)
        if not kc.exe:
            return out(Verdict.NOT_VERIFIED, "kicad-cli was not found", Status.UNAVAILABLE)
        got = kc.netlist(sch, "spice")
        if got.status is not Status.COMPLETED:
            return out(Verdict.NOT_VERIFIED, f"KiCad's SPICE export: {got.message}", got.status)
        try:
            decks = [build_deck(ctx.design, ctx.project, s) for s in read_scenarios(ctx.project.intent)[0].values()]
            excluded = crosscheck.excluded_parts([sch, *sheet_files(sch)])
            n, diff, remarks, left = crosscheck.compare_decks(ctx.design, ctx.project, decode_input(read_input(got.path), got.path, "SPICE export"), decks,
                                                              excluded)
        except LoadError as e:
            return out(Verdict.NOT_VERIFIED, str(e), Status.MALFORMED)
        if n == 0 and not diff:
            return out(Verdict.INDETERMINATE, "; ".join([*left, *remarks]), Status.COMPLETED)
        if left and not diff:
            return out(Verdict.INDETERMINATE, f"{n} parts agree, but {'; '.join(left[:3])}", Status.COMPLETED, Validity.INCOMPLETE, remarks)
        if diff:
            res.findings += [Finding(self.name, CROSS, d, [d]) for d in diff]
            return out(Verdict.FAIL, f"{len(diff)} difference(s); first: {diff[0]}", Status.COMPLETED, Validity.VALID, remarks)
        return out(Verdict.PASS, f"{n} resistors, capacitors and inductors, as simulated, agree in connectivity and value with KiCad's export", Status.COMPLETED, Validity.VALID, remarks)


def _doubt(sim, r) -> str:
    """Why the state requirement ``r`` rests on is not known to be stable. What comes after the last point it looks at does not concern it."""
    end = last_point(r, sim.deck.scenario)
    return next((why for x, why in [*sim.found, *sim.unsure] if x is None or x <= end), "")


def assumed_by(project, deck, requirement: str) -> list:
    """Parts in the deck whose model binding says it assumes this requirement (``assumes``)."""
    return sorted(ref for key, raw in project.intent.models.items() if requirement in ((raw or {}).get("assumes") or [])
                  for ref in deck.parts if fnmatchcase(ref, key))


def _stop(res: EngineResult, requirements, status: Status, why: str) -> EngineResult:
    res.status, res.message = status, why
    res.results = not_verified(requirements, res.engine, status, why)
    return res


def _limit_text(r) -> dict:
    return {k: str(r.params[k]) for k in ("min", "max") if r.params.get(k) is not None}


def waveform(sim, requirements, marks) -> dict | None:
    """Plot data of the probed signals only, at most 600 points."""
    kind = sim.deck.scenario.analysis.type
    if kind == "op":
        return None
    traces: dict = {}
    for r in requirements:
        try:
            if "at" in r.params:
                ref = _ref(r, sim.deck)
                name = r.params["at"] + ("" if ref == sim.deck.scenario.ground else f" - {ref}")
                unit, y = ("dB", [_db(v) for v in signal(r, sim.deck, sim.plot)]) if kind == "ac" else ("V", signal(r, sim.deck, sim.plot))
            else:
                unit, y = RATING_UNIT.get(r.kind, "V"), stress(r, sim.deck, sim.plot)
                name = f"{r.params['part']} {r.kind.split('.')[1]}"
        except LoadError:
            continue
        traces.setdefault(name, (unit, y))
    if not traces:
        return None
    sc = sim.deck.scenario
    label, unit = {"ac": ("frequency", "Hz"), "tran": ("time", "s")}.get(kind) or (
        sc.analysis.p["source"], {"V": "V", "I": "A"}[sc.source(sc.analysis.p["source"]).kind])
    x, ys = decimate(sim.plot.scale, [y for _, y in traces.values()])
    return {"kind": kind, "x_label": label, "x_unit": unit, "x": x,
            "traces": [{"name": n, "unit": u, "y": y} for (n, (u, _)), y in zip(traces.items(), ys)], "annotations": list(marks)}
