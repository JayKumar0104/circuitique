"""Simulation engine: ngspice (external program) computes; Circuitique builds the deck, guards the run and judges."""
from __future__ import annotations

import copy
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
from ..spice.deck import build_deck, held_weakly, last_point, netlist_flags
from ..spice.measure import (ABS_FLOOR, KINDS, RATING_UNIT, REL_FLOOR, SAFETY, RatingError, Unmeasurable, _ref, as_measurements, beyond_supply, decimate,
                             gaps, judge, limits, measure, precheck, range_violations, rating_limit, read_scenarios, signal, stress, unit_of, validate,
                             validate_component, _db)
from ..spice.simulate import OFFSET, QUALIFIED, find, identity, selftest, simulate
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
            if kind == "sim.floating" and deck.no_dc:
                f.detail = {"diagnosis": copy.deepcopy(deck.no_dc)}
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
                answer(r, Verdict.INDETERMINATE, "not simulated: " + why, Validity.NONE, Status.UNSUPPORTED,
                       _diagnosed(deck) if deck.no_dc else unrun(contract.scenario(why, "correct the design or the scenario", "verdict")))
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
        outside = range_violations(sim)
        if outside or beyond_supply(sim):
            res.findings.append(Finding(self.name, "sim.outside_model_range", f"scenario {name}: {'; '.join([*outside, *beyond_supply(sim)])}", [name], "warning"))
        executed = (f"ngspice {res.config.get('version')}: operating point read back, the analysis run twice (the second finer) and accepted" +
                    (f"; {sim.notes[0]}" if sim.notes else ""))
        marks, rows = [], []
        shifted = [] if moot else self._offsets(ctx, deck, exe)      # where no model is known to apply, nothing can be decided anyway
        balance: set = set()
        for r in todo:
            compared, text, kw = self._judge(ctx, r, sim, marks)
            m = kw.pop("measured", None)
            found = gaps(r, sim, m) if compared is not Verdict.NOT_VERIFIED or m is not None else []
            if m is not None and compared in (Verdict.PASS, Verdict.FAIL):
                gap = self._balance(r, compared, kw["bounds"], shifted, found, sim, m)
                if gap is not None:
                    found.append(gap)
                    balance.add(gap.fact.split(" ")[0])
            given = assumed_by(ctx.project, deck, r.id)
            if given:
                found.append(contract.model(f"the model of {', '.join(given)} is given what this requirement asks (assumes), so the result is no evidence for it",
                                            "evidence for it needs a model that computes it", "pass"))
            doubt = _doubt(sim, r)
            if doubt:
                found.append(contract.scenario(doubt, "'stability: assumed' in the scenario skips the check where that is intended", "verdict"))
            rows.append([r, compared, text, kw, m, found])
        st = self._cover(ctx, deck, sim, exe, dnp, notes, rows) if self.corners else None
        for ref in sorted(balance):
            res.findings.append(Finding(self.name, "sim.open_loop", f"scenario {name}: {ref} has no DC feedback, and results rest on the model's exact zero offset",
                                        [name, ref], "warning"))
        for r, compared, text, kw, m, found in rows:
            validity = kw.pop("validity", Validity.VALID)
            verdict = contract.decide(compared, found)
            measured = ("simulation output at the netlist's values" + (" and at the tolerance corners" if kw.get("corners") else "")) if m is not None else ""
            ev = contract.evaluation(executed=executed, measured=measured, gaps=found, compared=compared, limits=text,
                                     scenario_detail=kw.pop("tolerances", "") or (f"no part of this scenario carries a stated tolerance" if st is not None and not st.parts and not st.problems else ""),
                                     extra={"corners": kw.pop("corners")} if kw.get("corners") else None)
            reason = contract.reason(verdict, compared, found, text)
            held = _held(sim, compared, m, kw.pop("coarse", None))
            if held:       # an explanation of the numerical uncertainty; the verdict stays what it is
                ev["diagnosis"] = held
                reason += ". " + held[0]["summary"] + (f" ({len(held) - 1} more such group{'s' if len(held) > 2 else ''} in the diagnosis)" if len(held) > 1 else "")
            answer(r, verdict, reason, validity, Status.COMPLETED, ev, **kw)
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
        kw["measured"], kw["bounds"], kw["unc"], kw["coarse"] = fine, (lo, hi), unc, coarse
        kw["measurements"] = as_measurements(r, fine, margin, unc)
        marks += [{"requirement": r.id, "unit": unit_of(r), **m, **({"min": lo} if lo is not None else {}), **({"max": hi} if hi is not None else {})}
                  for m in (fine.marks or [{"type": "level"}])]
        if r.kind in RATING_UNIT:
            reason += f" ({kw['limits']['max']})"
        return verdict, reason, kw

    # ---- amplifiers without DC feedback

    def _offsets(self, ctx, deck, exe) -> list:
        """(ref, pin, sign, Sim or None, why) for each input of an amplifier without DC feedback, the analysis run again with 1 mV more
        and 1 mV less in series with it. A model without an offset can rest exactly where its inputs balance (an ideal integrator at
        0 V), or at a rail its own input network chooses; a real part's offset, of either sign, decides instead. A result that changes
        with an offset of that size rests on the model, not on the circuit."""
        out = []
        for ref, ins, _ in deck.open_loop:
            for pin in ins:
                for sign in (1, -1):
                    try:
                        v = deck.with_offset(ref, pin, sign * OFFSET)
                    except ValueError as e:
                        out.append((ref, pin, sign, None, str(e)))
                        continue
                    s = simulate(v, exe, workdir=ctx.scratch("ngspice"), timeout=ctx.timeout, cancel=ctx.cancel, echo=False, stability=False)
                    out.append((ref, pin, sign, s if s.status is Status.COMPLETED else None, s.message))
        return out

    def _balance(self, r, compared, bounds, shifted, found, sim, m):
        """The model gap of a requirement whose answer changes when an amplifier without DC feedback gets 1 mV at an input, whose
        value then lands on the other side of a limit (an output that goes from one rail to the other passes the limits between,
        so a smaller offset may meet them), or that follows the offset while the model is used outside what it was made for (an
        ideal amplifier's output far beyond its supply, which a real part would not follow), else None."""
        if any(g.blocks == "verdict" for g in found):
            return None               # withheld already
        try:
            nodes, refs = corners._probe(sim.deck, r)
        except (LoadError, KeyError, ValueError):
            nodes, refs = set(), set()
        nodes = {n for n in nodes | {x for e in sim.deck.elements if e.ref in refs for x in e.nodes} if n != "0"}

        def moved(s, fine) -> bool:
            if max(abs(fine.low - m.low), abs(fine.high - m.high)) > max(1e-4 * max(abs(m.low), abs(m.high)), ABS_FLOOR.get(m.unit, 0.0), 1e-9):
                return True
            return any(abs(s.op.data[f"v({n})"][0] - sim.op.data[f"v({n})"][0]) > 1e-4 * (1 + abs(sim.op.data[f"v({n})"][0]))
                       for n in nodes if f"v({n})" in s.op.data and f"v({n})" in sim.op.data)

        for ref, pin, sign, s, why in shifted:
            try:
                if s is None:
                    raise LoadError(why or "the run did not complete")
                fine = measure(r, s)
                verdict, text, _, _ = judge(fine, measure(r, s, s.coarse), *bounds)
            except LoadError as e:
                return contract.model(f"{ref} has no DC feedback, and whether this result rests on the model's zero offset could not be computed "
                                      f"({str(e)[:160]})", "give the amplifier DC feedback")
            outside = next((g.fact for g in gaps(r, s, fine) if g.layer == "model" and g.blocks == "verdict"), "")
            if outside and moved(s, fine):
                return contract.model(f"{ref} has no DC feedback, and this result rests on the model's zero offset: with 1 mV {'more' if sign > 0 else 'less'} at "
                                      f"pin {pin}, as a real part may have, {outside}", "give the amplifier DC feedback, or let the circuit drive its inputs "
                                      "apart, at the times the requirement looks at, by more than a real part's offset")
            across = not (fine.decided or m.decided) and any(
                limit is not None and (a - limit) * (b - limit) < 0 for a, b, limit in ((fine.low, m.low, bounds[0]), (fine.high, m.high, bounds[1])))
            if verdict is not compared or across:
                return contract.model(f"{ref} has no DC feedback, and this result rests on the model's zero offset: with 1 mV {'more' if sign > 0 else 'less'} at "
                                      f"pin {pin}, as a real part may have, it is {text}"
                                      + ("" if verdict is not compared else f", on the other side of the limits from "
                                         f"{show(m.low, m.unit, 6) if m.low == m.high else show(m.low, m.unit, 6) + ' to ' + show(m.high, m.unit, 6)} "
                                         "without it, so a smaller offset may meet them"),
                                      "give the amplifier DC feedback, or let the circuit drive its inputs "
                                      "apart, at the times the requirement looks at, by more than a real part's offset")
        return None

    # ---- stated tolerances

    def _cover(self, ctx, deck, sim, exe, dnp, notes, rows):
        """Covers the stated tolerances for every requirement that passes at the netlist's values (see ``spice.corners``): changes the
        rows in place. Returns what is stated, or None if nothing needed it."""
        want = []
        judged = _judged_by(ctx.project)
        for x in rows:
            if x[1] is not Verdict.PASS or x[5] or x[4] is None or x[4].decided:
                continue
            if str(x[0].params.get("tolerances", "")).strip().lower() == "nominal":
                x[3]["tolerances"] = "the requirement is about the netlist's values (tolerances: nominal); the stated tolerances are not covered here"
            elif x[0].id in judged:
                x[3]["tolerances"] = f"the stated tolerances are judged by {', '.join(judged[x[0].id])}, which names it; here it is about the netlist's values"
            else:
                want.append(x)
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
        cache: dict = {}
        name = deck.scenario.name

        def run(fractions: dict, stable: bool):
            key = (tuple(sorted(fractions.items())), stable)
            if key not in cache:
                values = {ref: st.parts[ref][0] * (1 + f) for ref, f in fractions.items()}
                v = build_deck(ctx.design, ctx.project, name, values, dnp=dnp, notes=notes)
                v.thorough = stable           # a state a verdict rests on gets the stability check of the design itself
                cache[key] = simulate(v, exe, workdir=ctx.scratch("ngspice"), timeout=ctx.timeout, cancel=ctx.cancel, stability=stable) \
                    if v.simulatable and not ctx.cancel.is_set() else None
            return cache[key]

        listed = corners.listing(st)
        for x in want:
            r, kw, m = x[0], x[3], x[4]
            lo, hi = kw["bounds"]
            noise = max(kw["unc"], REL_FLOOR * max(abs(m.low), abs(m.high)), ABS_FLOOR.get(m.unit, 0.0))
            parts = corners.reach(deck, r, st.parts)
            if not parts:
                kw["tolerances"] = f"no part with a stated tolerance ({listed}) can move this value"
                continue
            if len(parts) > corners.MAX_PARTS:
                x[5].append(contract.scenario(f"{len(parts)} parts that can move this value carry stated tolerances, more than the corner check takes ({corners.MAX_PARTS})",
                                              f"judge them with a stat.violation_rate of {r.id} (which leaves {r.id} itself at the netlist's values), or state "
                                              f"'tolerances: nominal' on {r.id}"))
                continue
            self._ends_and_corners(ctx, r, x, kw, m, lo, hi, noise, {ref: st.parts[ref] for ref in parts}, run)
        return st

    def _ends_and_corners(self, ctx, r, x, kw, m, lo, hi, noise, parts, run) -> None:
        """Both ends of each part's tolerance, then the corner towards each limit; every value against both limits (see ``_cover``).
        A value beyond a limit is a failure at a combination the tolerances allow: the worst corner if a corner shows it, else the end."""
        names = {"low": "minimum", "high": "maximum"}
        limits = [(side, limit) for side, limit in (("low", lo), ("high", hi)) if limit is not None]
        bound = dict(limits)

        def outside(cm, unc):
            """(side, value, by how much) of the limit the measurement is furthest beyond, by more than its uncertainty, or None."""
            worst = None
            for side, limit in limits:
                value = getattr(cm, side)
                over = (limit - value) if side == "low" else (value - limit)
                if over > max(unc, noise) and (worst is None or over > worst[2]):
                    worst = (side, value, over)
            return worst

        def fail(cm, where, hit) -> None:
            side, value, _ = hit
            kw["measurements"] = kw.get("measurements", []) + [Measurement(f"{r.kind.split('.')[1]} {'min' if side == 'low' else 'max'} at the tolerance corner",
                                                                           value, m.unit, r.scenario, where)]
            x[1], x[2] = Verdict.FAIL, (f"{show(value, cm.unit, 6)} at the tolerance corner {where}, {names[side]} {show(bound[side], cm.unit, 6)} is "
                                       f"violated (at the netlist's values: {x[2]})")

        ends = {}
        for ref in sorted(parts):
            for sign in (1, -1):
                got = self._measure(ctx, r, run({ref: sign * parts[ref][1]}, False))
                if got is None:
                    x[5].append(contract.scenario(f"the run with {ref} at the {'upper' if sign > 0 else 'lower'} end of its stated tolerance could not be measured, so it "
                                                  "is not known whether the requirement holds over the stated tolerances", f"examine them with stat.corners of {r.id}"))
                    return
                ends[(ref, sign)] = got[0]
        rows, held = [], []           # held: (gap) that withholds the pass if nothing fails
        for side, limit in limits:
            fractions, predicted, slack, bent = corners.corner(side, m, ends, parts, noise)
            if bent:
                held.append(contract.scenario(f"the value does not move monotonically with {', '.join(bent)} over the stated tolerance: both ends move it away "
                                              f"from the {names[side]}, so its extreme towards it lies inside the range, where no corner is simulated",
                                              f"examine it with stat.violation_rate of {r.id}, which samples the inside of the range"))
            if not fractions:
                near = (getattr(m, side) - limit) * (1 if side == "low" else -1) <= noise + slack
                rows.append({"side": side, "parts": "all nominal", "value": getattr(m, side), "why": "no stated tolerance moves it beyond its numerical uncertainty",
                             "slack": slack, "within": None if near else True})
                if near:
                    held.append(contract.scenario(f"the stated tolerances of {', '.join(sorted(parts))} move the value by up to {show(slack, m.unit)} in directions too "
                                                  "small to tell apart, which is more than its distance to the limit", f"examine them with stat.corners of {r.id}"))
                continue
            where = corners.describe(fractions)
            s = run(fractions, True)
            got = self._measure(ctx, r, s, (lo, hi)) if s is not None else None
            if got is None:
                held.append(contract.scenario(f"the corner {where} could not be simulated or measured, so it is not known whether the requirement holds "
                                              "over the stated tolerances", f"examine them with stat.corners of {r.id}"))
                continue
            cm, verdict, text, unc, found = got
            value = getattr(cm, side)
            row = {"side": side, "parts": where, "value": value, "predicted": predicted, "slack": slack}
            rows.append(row)
            blocking = [g for g in found if g.blocks == "verdict"]
            if blocking:
                row["within"] = None
                held.append(contract.scenario(f"at the corner {where} {blocking[0].fact}", f"examine the tolerances with stat.corners of {r.id}"))
                continue
            hit = outside(cm, unc)
            if hit is not None:
                row.update(side=hit[0], value=hit[1], within=False)
                fail(cm, where, hit)
                break
            margin = (value - limit) if side == "low" else (limit - value)
            if margin <= max(unc, noise) + slack:
                row["within"] = None
                held.append(contract.scenario(f"at the tolerance corner {where} the value {show(value, cm.unit, 6)} is too close to the "
                                              f"{names[side]} {show(limit, cm.unit, 6)} to decide", f"examine it with stat.corners of {r.id}"))
                continue
            if not corners.linear(side, m, cm, predicted, max(unc, noise)):
                row["within"] = None
                held.append(contract.scenario(f"at the corner {where} the value is {show(value, cm.unit, 6)}, not near the {show(predicted, cm.unit, 6)} that the "
                                              "single changes add up to, so the result is not monotonic and nearly linear over the stated tolerances and the "
                                              "corners need not be its extremes", f"examine every combination with stat.corners of {r.id}"))
                continue
            row["within"] = True
        if x[1] is not Verdict.FAIL:
            # every end is a combination the stated tolerances allow too: one beyond a limit is a failure, once its state is known to be stable
            for (ref, sign), em in sorted(ends.items(), key=lambda kv: -(outside(kv[1], 0.0) or (None, 0.0, 0.0))[2]):
                hit = outside(em, 0.0)
                if hit is None:
                    continue
                where = corners.describe({ref: sign * parts[ref][1]})
                got = self._measure(ctx, r, run({ref: sign * parts[ref][1]}, True), (lo, hi))
                if got is None or [g for g in got[4] if g.blocks == "verdict"]:
                    why = "it could not be simulated again" if got is None else next(g.fact for g in got[4] if g.blocks == "verdict")
                    held.append(contract.scenario(f"at {where} the value is {show(hit[1], em.unit, 6)}, beyond the {names[hit[0]]}, but {why}",
                                                  f"examine the tolerances with stat.corners of {r.id}"))
                    continue
                hit = outside(got[0], got[3])
                if hit is not None:
                    rows.append({"side": hit[0], "parts": where, "value": hit[1], "within": False})
                    fail(got[0], where, hit)
                    break
        if x[1] is not Verdict.FAIL:
            x[5].extend(held)
        kw["corners"] = {"parts": {ref: f"{tol * 100:.4g} % ({where})" for ref, (_, tol, where) in sorted(parts.items())}, "corners": rows,
                         "ends": {f"{ref} {'+' if sign > 0 else '-'}": [em.low, em.high] for (ref, sign), em in sorted(ends.items())},
                         "method": "both ends of every part's tolerance and the corner towards each limit are simulated; every value is compared with both "
                                   "limits, and each corner with the sum of the single changes"}
        if x[1] is Verdict.FAIL:
            return
        kw["measurements"] = kw.get("measurements", []) + [
            Measurement(f"{r.kind.split('.')[1]} {'min' if c['side'] == 'low' else 'max'} at the tolerance corner", c["value"], m.unit, r.scenario, c["parts"])
            for c in rows if c["parts"] != "all nominal"]
        if x[1] is Verdict.PASS and not x[5]:
            kw["tolerances"] = f"the stated tolerances of {', '.join(sorted(parts))} are covered at both ends and at the corners towards the limits"
            low, high = min(e.low for e in ends.values()), max(e.high for e in ends.values())
            seen = "; ".join(f"{names[c['side']]}: {c['parts']}" for c in rows if c["parts"] != "all nominal")
            x[2] = (f"{x[2]}; also at both ends of the stated tolerances ({show(low, m.unit, 6)} to {show(high, m.unit, 6)})"
                    + (f" and at the tolerance corners ({seen})" if seen else ""))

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


def _diagnosed(deck) -> dict:
    """The layers of a result that is not simulated because nodes have no DC path to ground, with the diagnosis of each group
    (``deck._diagnose``): its fact in the model layer where a binding leaves out what conducts, else in the scenario layer."""
    found = []
    for kind, why, _ in deck.blocked[:3]:
        if kind != "sim.floating":
            found.append(contract.scenario(why, "correct the design or the scenario", "verdict"))
            continue
        for g in deck.no_dc:
            how = g["remedy"] + (f"; for example, in scenario {deck.scenario.name}: {g['template']}" if g["template"].startswith(("loads", "ground"))
                                 else f"; for example: {g['template']}" if g["template"] else "")
            found.append((contract.model if g["class"] == "model" else contract.scenario)(g["summary"], how, "verdict"))
    ev = contract.evaluation(executed="", measured="", gaps=found, compared=None, assessed=False)
    ev["diagnosis"] = copy.deepcopy(deck.no_dc)
    return ev


def _unsettled(m, c) -> bool:
    """Whether the finer and the other run disagree beyond the floors of ``judge``, so that their difference is the uncertainty."""
    if m.decided or c.decided:
        return m.decided is not c.decided
    diff = max(abs(m.low - c.low), abs(m.high - c.high))
    return SAFETY * diff > max(REL_FLOOR * max(abs(m.low), abs(m.high)), ABS_FLOOR.get(m.unit, 0.0), m.floor)


def _held(sim, compared, m, coarse) -> list:
    """For a result that the two runs leave undecided: a diagnosis of every group of nodes held only through junctions or high-impedance
    model paths (``deck.held_weakly``) whose value the two runs put apart. An explanation of the numerical uncertainty, attached to
    the result; the verdict does not change."""
    if compared is not Verdict.INDETERMINATE or m is None or coarse is None or not _unsettled(m, coarse):
        return []
    out = []
    for grp in held_weakly(sim.deck):
        runs = _moved(sim, grp["nodes"])
        if runs:
            out.append(_weak(grp, runs))
    return out


def _moved(sim, nodes) -> list:
    """{net, fine, coarse, at} of each node that the finer and the other run put apart by more than their tolerances could: at the operating
    point, at the start of a transient (the operating point it starts from), at both ends of a sweep. AC: magnitudes."""
    deck = sim.deck
    kind = deck.scenario.analysis.type
    out = []
    for n in nodes:
        a, b = sim.plot.data.get(f"v({n})"), sim.coarse.data.get(f"v({n})")
        if not a or not b:
            continue
        for i in ([0] if kind in ("op", "tran") else [0, -1]):
            x, y = a[i], b[i]
            if abs(x - y) > 1e-4 * max(abs(x), abs(y)) + (1e-12 if kind == "ac" else 1e-6):
                out.append({"net": deck.labels.get(n, n), "fine": abs(x) if kind == "ac" else x, "coarse": abs(y) if kind == "ac" else y, "at": _point(sim, i)})
                break
    return out


def _point(sim, i) -> str:
    a = sim.deck.scenario.analysis
    if a.type == "op":
        return "at the operating point"
    if a.type == "tran":
        return "at 0 s, the operating point the transient starts from"
    x = sim.plot.scale[i]
    if a.type == "ac":
        return f"at {show(x, 'Hz')} (AC magnitude)"
    src = sim.deck.scenario.source(a.p["source"])
    return f"at {a.p['source']} = {show(x, 'A' if src is not None and src.kind == 'I' else 'V')}"


def _weak(grp: dict, runs: list) -> dict:
    """The diagnosis of a group of nodes held only through junctions, with what the two runs gave there."""
    nets = ", ".join(grp["nets"])
    junctions = [h["pin"] for h in grp["held_by"] if h["via"] == "junction"]
    paths = [h["pin"] for h in grp["held_by"] if h["via"] != "junction"]
    through = " and ".join(x for x in (f"{', '.join(junctions)} (junctions)" if junctions else "",
                                       f"{', '.join(paths)} (model pins whose path inside the model is no low resistance)" if paths else "") if x)
    seen = "; ".join(f"{x['net']} is {show(x['fine'], 'V', 4)} in the finer run and {show(x['coarse'], 'V', 4)} in the other, {x['at']}" for x in runs)
    public = {k: v for k, v in grp.items() if k != "nodes"}       # deck node names mean nothing outside the deck
    return {"kind": "held_by_junctions", "class": "design", **public, "runs": runs,
            "missing": f"a resistor, inductor or source path that sets the DC level of {nets}",
            "remedy": f"if {nets} is meant to have a defined DC level, the design lacks a path that sets it (a bias resistor); if the circuit relies on "
                      "leakage there, no simulated verdict can rest on it",
            "template": "",
            "summary": f"{nets} is held only through {through}: no path of resistors, inductors or sources joins it to ground, so its DC level is set by "
                       "currents that the models represent only roughly (junction leakage, and the conductance gmin that ngspice adds across every "
                       f"junction and sets differently in the two runs); {seen}"}


def _judged_by(project) -> dict:
    """requirement id -> the stat requirements whose 'of' names it: their tolerances are judged there, the requirement itself is nominal."""
    out: dict = {}
    for q in project.intent.requirements:
        if q.kind in ("stat.violation_rate", "stat.corners"):
            of = q.params.get("of")
            for t in ([of] if isinstance(of, str) else of or []):
                out.setdefault(str(t), []).append(q.id)
    return out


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
