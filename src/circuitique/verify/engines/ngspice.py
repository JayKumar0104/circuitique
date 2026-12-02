"""Simulation engine: ngspice (external program) computes; Circuitique builds the deck, guards the run and judges."""
from __future__ import annotations

from fnmatch import fnmatchcase
import os
import time

from ...model import LoadError, decode_input, read_input
from ..evidence import kicad_identity
from ..kicad_cli import KicadCli
from ..project import sheet_files
from ..model import Capability, EngineResult, Finding, Measurement, RequirementResult, Status, Validity, Verdict
from ..quantity import show
from ..spice import contract, corners, crosscheck
from ..spice.bindings import parse_binding
from ..spice.deck import build_deck, last_point, netlist_flags
from ..spice.measure import (ABS_FLOOR, KINDS, RATING_UNIT, REL_FLOOR, RatingError, Unmeasurable, _ref, as_measurements, beyond_supply, decimate,
                             gaps, judge, limits, measure, precheck, range_violations, rating_limit, read_scenarios, signal, stress, unit_of, validate,
                             validate_component, _db)
from ..spice.simulate import QUALIFIED, find, identity, selftest, simulate
from .base import Context, Engine, not_verified

CROSS = "sim.deck_matches_kicad"


class NgspiceEngine(Engine):
    """Simulation requirements (``sim.*``) and electrical ratings (``rating.*``) on a deck built from the actual netlist. Every simulated
    result carries the five layers of ``spice.contract``. ``corners``: cover the stated tolerances of the parts (the statistics engine,
    which varies them itself, asks for the nominal answer only)."""

    name = "ngspice"
    origin = "external"
    kinds = KINDS

    def __init__(self, corners: bool = True):
        self.corners = corners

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
                 "nets": {}, "represents": "the netlist: the board is the same circuit only if its copper is shown to implement it"}
        cfg = {"temperature_degC": deck.scenario.temperature, "analysis": deck.scenario.analysis.type, "models": dict(deck.models),
               "node_map": {n: deck.labels.get(n, n) for n in ["0", *deck.circuit_nodes()] if n in deck.labels}}
        res.config["scenarios"][name] = cfg
        seen = {f.key for f in res.findings}
        for kind, why, items in deck.blocked:
            f = Finding(self.name, kind, f"scenario {name}: {why}", [name, *items])
            if f.key not in seen:
                res.findings.append(f)

        def answer(r, verdict, reason, validity, status, evaluation=None, **kw):
            res.results.append(RequirementResult(r.id, verdict, reason, self.name, validity, status, scope=dict(scope), caveats=list(deck.caveats),
                                                 limits=kw.get("limits", {}), measurements=kw.get("measurements", []), evaluation=evaluation or {}))

        def unrun(gap):
            return contract.evaluation(executed="", measured="", gaps=[gap] if gap else [], compared=None, assessed=False)

        if deck.unbound:
            why = "; ".join(f"{ref}: {w}" for ref, w in deck.unbound[:4]) + (f" (and {len(deck.unbound) - 4} more)" if len(deck.unbound) > 4 else "")
            for r in group:
                answer(r, Verdict.NOT_VERIFIED, f"not simulated, because the deck is not tied to the actual design. {why}", Validity.UNBOUND, Status.UNSUPPORTED,
                       unrun(contract.model(why, "bind a model written for the actual part (expect_value, expect_field), or correct the binding")))
            return
        if deck.unsupported:
            for r in group:
                answer(r, Verdict.NOT_VERIFIED, "; ".join(deck.unsupported[:4]), Validity.NONE, Status.UNSUPPORTED,
                       unrun(contract.scenario(deck.unsupported[0], "make the scenario apply to this design", "verdict")))
            return
        todo = []
        for r in group:
            early = precheck(r, deck)
            if not early:
                todo.append(r)
            elif early[0] is Verdict.NOT_VERIFIED:
                answer(r, early[0], early[1], Validity.NONE, Status.UNSUPPORTED, unrun(contract.scenario(early[1], "", "verdict")), limits=_limit_text(r))
            else:
                answer(r, early[0], early[1], Validity.VALID if early[0] is Verdict.FAIL else Validity.NONE, Status.COMPLETED if early[0] is Verdict.FAIL else Status.UNSUPPORTED,
                       contract.connectivity(early[0], early[1]), limits=_limit_text(r))
        if not todo:
            return
        if deck.blocked:
            for r in todo:
                why = "; ".join(w for _, w, _ in deck.blocked[:3])
                answer(r, Verdict.INDETERMINATE, "not simulated: " + why, Validity.NONE, Status.UNSUPPORTED, unrun(contract.scenario(why, "correct the design or the scenario", "verdict")))
            return
        cfg["deck"], cfg["deck_sha256"] = deck.render(), deck.digest()
        # where a model is known not to apply, no number can become a verdict, so whether the state is stable does not matter
        moot = bool(deck.unfed or deck.unranged or deck.unroled)
        if moot and deck.active and not deck.scenario.assume_stable:
            deck.caveats.append("stability was not examined: a model of this scenario is not known to apply, so no result here can be a verdict")
        sim = simulate(deck, exe, workdir=ctx.scratch("ngspice"), timeout=ctx.timeout, cancel=ctx.cancel, stability=not moot)
        if sim.status is not Status.COMPLETED:
            for r in todo:
                answer(r, Verdict.NOT_VERIFIED, f"the simulation did not produce a usable result. {sim.message}", Validity.NONE, sim.status,
                       contract.evaluation(executed="", measured="", gaps=[], compared=None, assessed=False) | {"execution": {"state": contract.NOT_ESTABLISHED, "detail": sim.message}})
            return
        deck.caveats += sim.notes
        if sim.found:
            res.findings.append(Finding(self.name, "sim.unstable", f"scenario {name}: {sim.found[0][1]}", [name]))
        for why in deck.unfed:
            res.findings.append(Finding(self.name, "sim.unfed_pin", f"scenario {name}: {why}", [name]))
        for why in deck.unranged:
            res.findings.append(Finding(self.name, "sim.no_supply_range", f"scenario {name}: {why}", [name], "warning"))
        for ref, pins, how in deck.unroled:
            res.findings.append(Finding(self.name, "sim.pin_role_unknown", f"scenario {name}: {ref}: the role of pin {', '.join(pins)} is not known; state it: {how}",
                                        [name, ref], "warning"))
        for ref, pin, gain, why in sim.balanced:
            res.findings.append(Finding(self.name, "sim.open_loop", f"scenario {name}: {ref} has no DC feedback and rests where its inputs balance" if gain is not None
                                        else f"scenario {name}: {ref} has no DC feedback; {why}", [name, ref], "warning"))
        outside = range_violations(sim)
        if outside or beyond_supply(sim):
            res.findings.append(Finding(self.name, "sim.outside_model_range", f"scenario {name}: {'; '.join([*outside, *beyond_supply(sim)])}", [name], "warning"))
        executed = (f"ngspice {res.config.get('version')}: operating point read back, the analysis run twice (the second finer) and accepted" +
                    (f"; {sim.notes[0]}" if sim.notes else ""))
        marks, rows = [], []
        for r in todo:
            compared, text, kw = self._judge(ctx, r, sim, marks)
            m = kw.pop("measured", None)
            found = gaps(r, sim, m) if compared is not Verdict.NOT_VERIFIED or m is not None else []
            given = assumed_by(ctx.project, deck, r.id)
            if given:
                found.append(contract.model(f"the model of {', '.join(given)} is given what this requirement asks (assumes), so the result is no evidence for it",
                                            "evidence for it needs a model that computes it", "pass"))
            doubt = _doubt(sim, r)
            if doubt:
                found.append(contract.scenario(doubt, "'stability: assumed' in the scenario skips the check where that is intended", "verdict"))
            rows.append([r, compared, text, kw, m, found])
        st = self._cover(ctx, deck, sim, exe, dnp, notes, rows) if self.corners else None
        for r, compared, text, kw, m, found in rows:
            validity = kw.pop("validity", Validity.VALID)
            verdict = contract.decide(compared, found)
            measured = ("simulation output at the netlist's values" + (" and at the tolerance corners" if kw.get("corners") else "")) if m is not None else ""
            ev = contract.evaluation(executed=executed, measured=measured, gaps=found, compared=compared, limits=text,
                                     scenario_detail=kw.pop("tolerances", "") or (f"no part of this scenario carries a stated tolerance" if st is not None and not st.parts and not st.problems else ""),
                                     extra={"corners": kw.pop("corners")} if kw.get("corners") else None)
            answer(r, verdict, contract.reason(verdict, compared, found, text), validity, Status.COMPLETED, ev, **kw)
            res.measurements += kw.get("measurements", [])
        wave = waveform(sim, todo, marks)
        if wave:
            res.waveforms[name] = wave

    def _judge(self, ctx, r, sim, marks) -> tuple:
        """(what the numbers say against the limits, text, extras)."""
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
        kw["measured"], kw["bounds"], kw["unc"] = fine, (lo, hi), unc
        kw["measurements"] = as_measurements(r, fine, margin, unc)
        marks += [{"requirement": r.id, "unit": unit_of(r), **m, **({"min": lo} if lo is not None else {}), **({"max": hi} if hi is not None else {})}
                  for m in (fine.marks or [{"type": "level"}])]
        if r.kind in RATING_UNIT:
            reason += f" ({kw['limits']['max']})"
        return verdict, reason, kw

    # ---- stated tolerances

    def _cover(self, ctx, deck, sim, exe, dnp, notes, rows):
        """Covers the stated tolerances for every requirement that passes at the netlist's values (see ``spice.corners``): changes the
        rows in place. Returns what is stated, or None if nothing needed it."""
        want = [x for x in rows if x[1] is Verdict.PASS and not x[5] and x[4] is not None and not x[4].decided]
        if not want:
            return None
        st = corners.stated(deck, ctx.design, ctx.project.intent)
        if not st.parts and not st.problems:
            return st
        if st.problems:
            fact = "the stated tolerance of " + "; ".join(f"{ref}: {why}" for ref, why in st.problems[:3]) + " cannot be used, so it is not known whether the requirement holds at its ends"
            for x in want:
                x[5].append(contract.scenario(fact, "write the tolerance as a percentage in the part's Tolerance field, or state it in the intent's tolerances section"))
            return st
        if len(st.parts) > corners.MAX_PARTS:
            for x in want:
                x[5].append(contract.scenario(f"{len(st.parts)} parts carry stated tolerances, more than the corner check takes ({corners.MAX_PARTS})",
                                              f"examine the tolerances with stat.violation_rate of {x[0].id}"))
            return st
        cache: dict = {}
        name = deck.scenario.name

        def run(fractions: dict, stable: bool):
            key = (tuple(sorted(fractions.items())), stable)
            if key not in cache:
                values = {ref: st.parts[ref][0] * (1 + f) for ref, f in fractions.items()}
                v = build_deck(ctx.design, ctx.project, name, values, dnp=dnp, notes=notes)
                cache[key] = simulate(v, exe, workdir=ctx.scratch("ngspice"), timeout=ctx.timeout, cancel=ctx.cancel, stability=stable) \
                    if v.simulatable and not ctx.cancel.is_set() else None
            return cache[key]

        listed = corners.listing(st)
        singles: dict = {}
        for ref, (_, tol, _) in sorted(st.parts.items()):
            singles[ref] = run({ref: tol}, False)
        for x in want:
            r, kw, m = x[0], x[3], x[4]
            lo, hi = kw["bounds"]
            noise = max(kw["unc"], REL_FLOOR * max(abs(m.low), abs(m.high)), ABS_FLOOR.get(m.unit, 0.0))
            single = {}
            for ref, s in singles.items():
                got = self._measure(ctx, r, s)
                if got is None:
                    x[5].append(contract.scenario(f"the run with {ref} at the end of its stated tolerance could not be measured, so it is not known whether the "
                                                  "requirement holds over the stated tolerances", f"examine them with stat.corners of {r.id}"))
                    break
                single[ref] = got[0]
            else:
                out = []
                for side, limit in (("low", lo), ("high", hi)):
                    if limit is None:
                        continue
                    fractions, predicted, slack = corners.corner(side, m, single, st.parts, noise)
                    if not fractions:
                        near = (getattr(m, side) - limit) * (1 if side == "low" else -1) <= noise + slack
                        out.append({"side": side, "parts": "all nominal", "value": getattr(m, side), "why": "no stated tolerance moves it beyond its numerical uncertainty",
                                    "slack": slack, "within": None if near else True})
                        if near:
                            x[5].append(contract.scenario(f"the stated tolerances of {listed} move the value by up to {show(slack, m.unit)} in directions too small "
                                                          "to tell apart, which is more than its distance to the limit", f"examine them with stat.corners of {r.id}"))
                            break
                        continue
                    s = run(fractions, True)
                    got = self._measure(ctx, r, s, (lo, hi)) if s is not None else None
                    where = corners.describe(fractions)
                    if got is None:
                        x[5].append(contract.scenario(f"the corner {where} could not be simulated or measured, so it is not known whether the requirement holds "
                                                      "over the stated tolerances", f"examine them with stat.corners of {r.id}"))
                        break
                    cm, verdict, text, unc, found = got
                    value = getattr(cm, side)
                    row = {"side": side, "parts": where, "value": value, "predicted": predicted, "slack": slack}
                    blocking = [g for g in found if g.blocks == "verdict"]
                    if blocking:
                        x[5].append(contract.scenario(f"at the corner {where} {blocking[0].fact}", f"examine the tolerances with stat.corners of {r.id}"))
                        break
                    margin = (value - limit) if side == "low" else (limit - value)
                    if margin < -max(unc, noise):
                        row["within"] = False
                        out.append(row)
                        x[1], x[2] = Verdict.FAIL, f"{show(value, cm.unit, 6)} at the tolerance corner {where}, {'minimum' if side == 'low' else 'maximum'} {show(limit, cm.unit, 6)} is violated (at the netlist's values: {x[2]})"
                        break
                    if margin <= max(unc, noise) + slack:
                        row["within"] = None
                        out.append(row)
                        x[5].append(contract.scenario(f"at the tolerance corner {where} the value {show(value, cm.unit, 6)} is too close to the "
                                                      f"{'minimum' if side == 'low' else 'maximum'} {show(limit, cm.unit, 6)} to decide", f"examine it with stat.corners of {r.id}"))
                        break
                    if not corners.linear(side, m, cm, predicted, max(unc, noise)):
                        row["within"] = None
                        out.append(row)
                        x[5].append(contract.scenario(f"at the corner {where} the value is {show(value, cm.unit, 6)}, not near the {show(predicted, cm.unit, 6)} that the "
                                                      "single changes add up to, so the result is not monotonic and nearly linear over the stated tolerances and the "
                                                      "corners need not be its extremes", f"examine every combination with stat.corners of {r.id}"))
                        break
                    row["within"] = True
                    out.append(row)
                kw["corners"] = {"parts": {ref: f"{tol * 100:.4g} % ({where})" for ref, (_, tol, where) in sorted(st.parts.items())}, "corners": out,
                                 "method": "one run per part at the end of its tolerance gives the direction it moves the result; the corner towards each limit is "
                                           "simulated and compared with the sum of the single changes"}
                kw["measurements"] = kw.get("measurements", []) + [
                    Measurement(f"{r.kind.split('.')[1]} {'min' if c['side'] == 'low' else 'max'} at the tolerance corner", c["value"], m.unit, r.scenario, c["parts"])
                    for c in out if c["parts"] != "all nominal"]
                if x[1] is Verdict.PASS and not x[5]:
                    kw["tolerances"] = f"the stated tolerances of {listed} are covered at the corners towards the limits"
                    seen = "; ".join(f"{'minimum' if c['side'] == 'low' else 'maximum'}: {c['parts']}" for c in out if c["parts"] != "all nominal")
                    x[2] = f"{x[2]}; also at the tolerance corners ({seen})" if seen else f"{x[2]}; no stated tolerance moves it"
        return st

    def _measure(self, ctx, r, s, bounds=None):
        """(Measured, verdict, text, uncertainty, gaps) of a variant of the deck, or None where it gives no number."""
        if s is None or s.status is not Status.COMPLETED:
            return None
        try:
            fine, coarse = measure(r, s), measure(r, s, s.coarse)
        except LoadError:
            return None
        if bounds is None:
            return fine, None, "", 0.0, []
        verdict, text, _, unc = judge(fine, coarse, *bounds)
        found = gaps(r, s, fine)
        doubt = _doubt(s, r)
        if doubt:
            found.append(contract.scenario(doubt, "", "verdict"))
        return fine, verdict, text, unc, found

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
