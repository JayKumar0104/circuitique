"""Statistics engine: tolerance, corner and fault analysis of the simulation requirements.

ngspice (external) simulates and spicefault (external, optional) draws the samples and computes the exact interval.
Circuitique puts the values into its own deck, guards every run, and judges. A sample that could not be simulated or
measured is unknown: it counts against a pass and it does not count towards a failure.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import time

from ...model import LoadError
from ..model import Capability, EngineResult, Measurement, RequirementResult, Status, Validity, Verdict
from ..project import ProjectError, need_keys
from ..quantity import parse, show
from ..spice import contract
from ..spice.deck import netlist_flags
from ..spice.measure import ANALYSES, RATING_UNIT, RatingError, read_scenarios, unit_of, validate as validate_sim
from ..spice.simulate import QUALIFIED, find, identity, selftest
from ..stats import analysis as an
from ..stats import evaluate as ev
from ..stats import faults as ft
from ..stats import sampler as sm
from ..stats.tolerances import fraction, parse_tolerances, resolve, text_list
from .base import Context, Engine, not_verified
from .ngspice import REFINED, NgspiceEngine, assumed_by

RATE, CORNERS, RESPONSE, COVERAGE = "stat.violation_rate", "stat.corners", "fault.response", "fault.coverage"
MAX_SAMPLES, MAX_CORNER_PARTS, MAX_AXIS_PARTS = 2000, 8, 30
WORKERS, TIME_LIMIT = 2, 900.0
_KEYS = {
    RATE: (("of", "samples", "seed", "max_rate", "confidence", "tolerances", "require", "parts"), ("of", "samples", "seed", "max_rate", "confidence")),
    CORNERS: (("of", "tolerances", "require", "parts"), ("of",)),
    RESPONSE: (("of", "faults", "expect", "by"), ("of", "faults", "expect")),
    COVERAGE: (("of", "parts", "kinds", "drift", "min_detected"), ("of",)),
}
DEFAULT_KINDS = ("open", "short", "drift", "stuck")


class StatisticsEngine(Engine):
    """Requirement kinds ``stat.*`` and ``fault.*``."""

    name = "statistics"
    origin = "circuitique"
    kinds = tuple(_KEYS)

    def probe(self, project=None) -> Capability:
        exe = find()
        if not exe:
            return Capability(self.name, False, None, None, self.origin, self.kinds, "ngspice was not found (PATH or CIRCUITIQUE_NGSPICE)")
        version, _ = identity(exe)
        if version is None:
            return Capability(self.name, False, None, exe, self.origin, self.kinds, "the program found does not identify itself as ngspice")
        why = sm.missing()
        v = sm.versions()
        detail = (f"ngspice (external, separate process) simulates; spicefault {v['spicefault']} (external) draws the samples and computes the exact "
                  "interval" if not why else f"{RATE} is unavailable: {why}; corners and faults need ngspice only")
        return Capability(self.name, True, f"ngspice {version}, " + ("no sampler" if why else f"spicefault {v['spicefault']}, numpy {v['numpy']}"), exe,
                          self.origin, self.kinds, detail + "; deck variants, guards, corners, faults, analysis and verdicts are Circuitique's own")

    # ---- intent file

    def validate(self, project) -> list:
        scenarios, bad = read_scenarios(project.intent)
        for what, f in (("tolerances", lambda: parse_tolerances(project.intent.tolerances)), ("faults", lambda: ft.parse_faults(project.intent.faults)),
                        ("engine options", lambda: _options(project))):
            try:
                f()
            except LoadError as e:
                bad.append(str(e))
        if not bad:
            bad += NgspiceEngine().validate(project)       # what it refuses to simulate is no basis for a variation either
        if not bad:
            for r in project.intent.requirements:
                if r.kind in self.kinds:
                    try:
                        _read(project, r, scenarios)
                    except LoadError as e:
                        bad.append(str(e))
        return bad

    # ---- run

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
        status, msg = selftest(cap.executable, ctx.scratch("selftest"), min(ctx.timeout, 60.0), ctx.cancel)
        if status is not Status.COMPLETED:
            return _stop(res, requirements, status, msg)
        try:
            dnp, notes = netlist_flags(ctx.project)
        except LoadError as e:
            return _stop(res, requirements, Status.UNSUPPORTED, str(e))
        if version != QUALIFIED:
            notes = [*notes, f"ngspice {version} was not qualified (tested: {QUALIFIED}); only the built-in self-test was passed"]
        opt = _options(ctx.project)
        res.config = {"simulator": "ngspice", "version": version, "binary_sha256": sha, "qualified_version": QUALIFIED, "sampler": sm.versions(),
                      "sampler_qualified": sm.QUALIFIED, "time_limit_s": opt["time_limit"], "requirements": {}}
        base = _base(ctx, requirements)
        run = _Run(ctx, res, base, ev.Bench(ctx, cap.executable, dnp, notes, opt["workers"], opt["time_limit"]))
        rows = []
        for r in requirements:
            if ctx.cancel.is_set():
                rows += not_verified([r], self.name, Status.CANCELLED, "the run was cancelled")
                continue
            rows.append(run.answer(r))
        run.finish(rows)
        res.results = rows
        res.measurements = [m for x in rows for m in x.measurements]
        if ctx.cancel.is_set():
            res.status, res.message = Status.CANCELLED, "the run was cancelled"
        res.runtime_s = time.monotonic() - t0
        return res


def _base(ctx, requirements) -> dict:
    """requirement id -> (verdict, reason) of the requirements that are to be varied, from the simulation engine itself."""
    ids = {x for r in requirements for x in ([r.params["of"]] if isinstance(r.params["of"], str) else r.params["of"])}
    got = NgspiceEngine(corners=False).run(ctx, [t for t in ctx.project.intent.requirements if t.id in ids])      # the variations are this engine's own
    return {x.requirement: (x.verdict, x.reason) for x in got.results}


def _stop(res, requirements, status, why):
    res.status, res.message = status, why
    res.results = not_verified(requirements, res.engine, status, why)
    return res


def _options(project) -> dict:
    w = "engine statistics"
    d = need_keys(dict(project.engines.get("statistics", {})), w, ("enabled", "workers", "time_limit"))
    n = parse(d.get("workers", WORKERS), f"{w}: workers")
    t = parse(d.get("time_limit", TIME_LIMIT), f"{w}: time_limit", "s")
    if n != int(n) or not 1 <= n <= 8:
        raise ProjectError(f"{w}: workers must be a whole number from 1 to 8")
    if not 0 < t <= 24 * 3600:
        raise ProjectError(f"{w}: time_limit must be above 0 and at most 86400 s")
    return {"workers": int(n), "time_limit": t}


def _whole(v, w, lo, hi) -> int:
    x = parse(v, w)
    if isinstance(v, str) and not v.isdigit() or x != int(x) or not lo <= x <= hi:
        raise ProjectError(f"{w}: expected a whole number from {lo} to {hi}")
    return int(v) if isinstance(v, str) else int(x)


def _read(project, r, scenarios) -> dict:
    """The parameters of one requirement, checked."""
    w, p = f"requirement {r.id}", r.params
    need_keys(p, w, *_KEYS[r.kind])
    if r.scenario is not None:
        raise ProjectError(f"{w}: takes no scenario; the requirements it is 'of' have theirs")
    of = [p["of"]] if r.kind in (RATE, CORNERS) else text_list(p["of"], f"{w}: of")
    out: dict = {"of": []}
    for x in of:
        t = project.intent.requirement(x) if isinstance(x, str) else None
        if t is None or t.kind not in ANALYSES:
            raise ProjectError(f"{w}: of: {x!r} is not a sim.* or rating.* requirement of this file")
        bad = validate_sim(t, scenarios)
        if bad:
            raise ProjectError(f"{w}: of: {bad[0]}")
        out["of"].append(t)
    if r.kind in (RATE, CORNERS):
        entries = parse_tolerances(project.intent.tolerances).entries
        out["keys"] = text_list(p["tolerances"], f"{w}: tolerances") if p.get("tolerances") is not None else None
        for k in out["keys"] or ():
            if k not in entries:
                raise ProjectError(f"{w}: tolerances: there is no entry {k!r}")
        for k in ("require", "parts"):
            out[k] = text_list(p[k], f"{w}: {k}") if p.get(k) is not None else []
        if not entries:
            raise ProjectError(f"{w}: the intent file declares no tolerances")
    if r.kind == RATE:
        out["samples"] = _whole(p["samples"], f"{w}: samples", 10, MAX_SAMPLES)
        out["seed"] = _whole(p["seed"], f"{w}: seed", 0, 2 ** 63 - 1)
        out["max_rate"] = fraction(p["max_rate"], f"{w}: max_rate")
        out["confidence"] = fraction(p["confidence"], f"{w}: confidence")
        if not 0.5 <= out["confidence"] <= 0.9999:
            raise ProjectError(f"{w}: confidence must be from 50 % to 99.99 %")
    if r.kind == RESPONSE:
        table = ft.parse_faults(project.intent.faults)
        ids = text_list(p["faults"], f"{w}: faults")
        for f in ids:
            if f not in table:
                raise ProjectError(f"{w}: fault {f!r} is not defined in the faults section")
        out["faults"] = [table[f] for f in ids]
        if p["expect"] not in ("detected", "tolerated"):
            raise ProjectError(f"{w}: expect must be detected or tolerated")
        out["by"] = p.get("by") or "all"
        if out["by"] not in ("all", "any") or (p["expect"] == "tolerated" and p.get("by") is not None):
            raise ProjectError(f"{w}: by must be all or any, and only goes with expect: detected")
        for f in out["faults"]:
            for t in out["of"]:
                a = scenarios[t.scenario].analysis
                if f.time is not None and (a.type != "tran" or not a.p["step"] < f.time < (f.until or a.p["stop"]) <= a.p["stop"]):
                    raise ProjectError(f"{w}: fault {f.id} has a time, so {t.id} needs a transient scenario that contains it")
    if r.kind == COVERAGE:
        out["kinds"] = text_list(p["kinds"], f"{w}: kinds") if p.get("kinds") is not None else list(DEFAULT_KINDS)
        if set(out["kinds"]) - set(DEFAULT_KINDS):
            raise ProjectError(f"{w}: kinds must be among {', '.join(DEFAULT_KINDS)}")
        out["drift"] = fraction(p.get("drift", "50 %"), f"{w}: drift")
        out["parts"] = text_list(p["parts"], f"{w}: parts") if p.get("parts") is not None else []
        out["min_detected"] = text_list(p["min_detected"], f"{w}: min_detected") if p.get("min_detected") is not None else []
    return out


class _Run:
    def __init__(self, ctx, res, base, bench):
        self.ctx, self.res, self.base, self.b = ctx, res, base, bench
        self.intent = ctx.project.intent
        self.scenarios, _ = read_scenarios(self.intent)
        self.tol = parse_tolerances(self.intent.tolerances)
        self.rows: dict = {}             # requirement id -> row of the comparison table
        self._nominal: dict = {}
        self._campaigns: dict = {}
        self._axes: dict = {}
        self.notes: dict = {}            # reason of a point -> what explains it: 'diagnosis', 'refined' (stats.faults.explained)

    def answer(self, r) -> RequirementResult:
        q = _read(self.ctx.project, r, self.scenarios)
        self.scope = {"scenarios": sorted({t.scenario for t in q["of"]}), "of": [t.id for t in q["of"]], "inputs": ["netlist"], "analysis": {}}
        self.caveats: list = []
        self.measures: list = []
        self.limits = {}
        self.assumed: dict = {}
        self.cfg = self.res.config["requirements"][r.id] = {"params": {k: str(v) for k, v in r.params.items()}}
        before = self.b.evaluated
        for t in q["of"]:
            try:
                self.b.limits(t)
            except RatingError as e:
                return self._out(r, Verdict.NOT_VERIFIED, f"{t.id}: {e}", Status.UNSUPPORTED, Validity.UNBOUND if e.unbound else Validity.NONE)
        decks = {}
        for t in q["of"]:
            if t.scenario not in decks:
                decks[t.scenario] = d = self.b.deck(t.scenario, [x for x in q["of"] if x.scenario == t.scenario])
                self.res.extra_inputs.update(d.files)
                self.caveats += [c for c in d.caveats if c not in self.caveats]
                self.scope.setdefault("models", {}).update(d.models)
                self.cfg.setdefault("nominal_deck_sha256", {})[t.scenario] = d.digest() if d.simulatable else None
        for d in decks.values():
            if not d.simulatable:
                why = f"{d.unbound[0][0]}: {d.unbound[0][1]}" if d.unbound else (d.unsupported or [x[1] for x in d.blocked])[0]
                return self._out(r, Verdict.NOT_VERIFIED, f"scenario {d.scenario.name} cannot be simulated with the actual values. {why}", Status.UNSUPPORTED,
                                 Validity.UNBOUND if d.unbound else Validity.NONE)
        # a model that was given what a requirement asks cannot be evidence for it, whatever its inputs are varied by
        self.assumed = {t.id: g for t in q["of"] if (g := assumed_by(self.ctx.project, decks[t.scenario], t.id))}
        nominal = {}
        for name in decks:
            nominal.update(self.nominal(name, [t for t in q["of"] if t.scenario == name]))
        a = self.scope["analysis"]
        a["kind"] = r.kind
        a["base"] = {t.id: {"verdict": v.value, "reason": why} for t in q["of"] for v, why in [self.base.get(t.id, (Verdict.NOT_VERIFIED, "no result"))]}
        a["nominal"] = {k: an.point(p) for k, p in nominal.items()}
        a["conditions"] = [an.conditions(self.intent, self.scenarios, t) for t in q["of"]]
        for k, p in nominal.items():
            self.rows.setdefault(k, {})["nominal"] = an.point(p)
        out = {RATE: self.rate, CORNERS: self.corners, RESPONSE: self.response, COVERAGE: self.coverage}[r.kind](r, q, decks, nominal)
        a["simulated_variants"] = self.b.evaluated - before
        if out.evaluation.get("execution", {}).get("detail"):
            out.evaluation["execution"]["detail"] += f" ({a['simulated_variants']} simulated)"
        return out

    def _out(self, r, verdict, reason, status=Status.COMPLETED, validity=Validity.VALID) -> RequirementResult:
        compared, text, gaps = verdict, reason, []
        if verdict is Verdict.PASS and r.kind != COVERAGE and self.assumed:
            rid, refs = next(iter(self.assumed.items()))
            gaps.append(contract.model(f"the model of {', '.join(refs)} assumes what {rid} asks, so the result is no evidence for it", "", "pass"))
            verdict, reason = Verdict.INDETERMINATE, f"the model of {', '.join(refs)} assumes what {rid} asks, so the result is no evidence for it. Simulated: {reason}"
        if verdict is Verdict.PASS:
            for rid in self.scope["of"]:
                v, why = self.base.get(rid, (Verdict.NOT_VERIFIED, "no result"))
                if v is not Verdict.PASS:
                    gaps.append(contract.model(f"{rid} itself does not pass without a variation or fault ({v.value.replace('_', ' ')})", "", "pass"))
                    verdict = Verdict.INDETERMINATE if v is Verdict.INDETERMINATE else Verdict.NOT_VERIFIED
                    reason = f"{rid} itself does not pass without a variation or fault ({v.value.replace('_', ' ')}: {why}), so this is no pass. Computed: {reason}"
                    break
        ran = status is Status.COMPLETED and compared is not Verdict.NOT_VERIFIED or bool(self.measures)
        evaluation = contract.evaluation(
            executed="ngspice ran the variants of " + ", ".join(self.scope["of"]) if ran else "", measured="simulation output of the variants" if self.measures else "",
            gaps=gaps, compared=compared if compared in (Verdict.PASS, Verdict.FAIL, Verdict.INDETERMINATE) else None, limits=text,
            model_detail="the models of the requirements it is of, as their own results establish them",
            scenario_detail="the variations are the stated distributions, corners or faults: what the project claims, not something shown here",
            assessed=ran)
        cells = [c for x in (self.scope.get("analysis") or {}).get("matrix", {}).values() for c in x.values()]
        extra = next((x for k, x in [*self.notes.items(), *((c["why"], {f: c[f] for f in ("refined", "diagnosis") if f in c}) for c in cells)] if x and k in reason), {})
        evaluation.update(extra)       # what explains the point the reason names: the diagnosis of an undecided value, a finer sweep
        caveats = list(self.caveats) + ([REFINED] if "refined" in extra or any("refined" in c for c in cells) else [])
        return RequirementResult(r.id, verdict, reason, "statistics", validity, status, list(self.measures), dict(self.limits), self.scope, caveats,
                                 evaluation=evaluation)

    def finish(self, rows) -> None:
        table = an.comparison(self.intent, self.rows)
        for x in rows:
            a = x.scope.get("analysis")
            if a:
                a["comparison"] = {k: table[k] for k in x.scope["of"] if k in table}

    # ---- shared simulations

    def nominal(self, scenario, reqs) -> dict:
        key = (scenario, tuple(t.id for t in reqs))
        if key not in self._nominal:
            self._nominal[key] = ft.explained(self.b, self.b.deck(scenario, reqs), reqs, notes=self.notes)
        return self._nominal[key]

    def _point(self, t, overrides) -> ev.Point:
        return ft.explained(self.b, self.b.deck(t.scenario, [t], overrides), [t], notes=self.notes)[t.id]

    def axes(self, t, varied, fractions) -> dict:
        """ref -> {fraction of the tolerance: Point}, one part at a time."""
        have = self._axes.setdefault((t.id, tuple((v.ref, v.tolerance) for v in varied)), {v.ref: {} for v in varied})
        todo = [(v, f) for v in varied for f in fractions if f and f not in have[v.ref]]
        for (v, f), p in zip(todo, self.b.variants([lambda v=v, f=f: self._point(t, {v.ref: v.nominal * (1 + f * v.tolerance)}) for v, f in todo])):
            if p is not None:
                have[v.ref][f] = p
        return have

    def resolved(self, r, q, deck):
        """(Resolved, None) or (None, the answer)."""
        got = resolve(deck, self.ctx.design, self.tol, q["keys"], q["require"], q["parts"] or None)
        if got.problems:
            unbound = any(u for _, u in got.problems)
            return None, self._out(r, Verdict.NOT_VERIFIED, "; ".join(x for x, _ in got.problems[:4]), Status.UNSUPPORTED,
                                   Validity.UNBOUND if unbound else Validity.NONE)
        if not got.varied:
            return None, self._out(r, Verdict.NOT_VERIFIED, "no part of the scenario has a declared tolerance", Status.UNSUPPORTED, Validity.NONE)
        if got.held:
            self.caveats.append("held at nominal: " + ", ".join(f"{ref} ({why})" for ref, why in got.held))
        self.caveats.append("sources, loads and temperature of the scenario are held at their stated values")
        self.caveats += got.notes
        self.scope["parts_varied"] = [v.ref for v in got.varied]
        self.cfg["distributions"] = [v.record() for v in got.varied]
        if got.groups:
            self.caveats.append("a correlation coefficient is that of the underlying normal variables; other distributions keep their own shape")
        self.cfg["correlation"] = [{"parts": g.parts, "coefficient": g.coefficient, "source": g.source} for g in got.groups]
        return got, None

    # ---- stat.violation_rate

    def rate(self, r, q, decks, nominal) -> RequirementResult:
        t, n, seed = q["of"][0], q["samples"], q["seed"]
        why = sm.missing()
        if why:
            return self._out(r, Verdict.NOT_VERIFIED, why, Status.UNAVAILABLE, Validity.NONE)
        got, early = self.resolved(r, q, decks[t.scenario])
        if early:
            return early
        self.cfg.update({"seed": seed, "samples": n, "stream": "spicefault sample_stream(seed, sample index)"})
        try:
            sampler = sm.Sampler(got.varied, got.groups)
            draws, points = self.campaign(t, got, sampler, n, seed)
            count = {s: sum(1 for p in points if p is not None and p.state == s) for s in (ev.OK, ev.VIOLATED)}
            missing = sum(1 for p in points if p is None or p.state == ev.NOT_RUN)
            unknown = n - sum(count.values()) - missing
            bad = count[ev.VIOLATED]
            # every sample without an answer is counted as a violation for the upper bound and as none for the lower bound
            lower = sampler.interval(bad, n, q["confidence"])[0]
            upper = sampler.interval(bad + unknown + missing, n, q["confidence"])[1]
            attribution = an.attribution(draws, points, got.varied, got.groups, sampler)
        except sm.SamplerError as e:
            return self._out(r, Verdict.NOT_VERIFIED, str(e), Status.FAILED, Validity.NONE)
        stats = an.sampled(points, self.b.limits(t))
        a = self.scope["analysis"]
        conf = f"{q['confidence'] * 100:g} %"
        reasons: dict = {}
        for p in points:
            if p is not None and not p.known and p.state != ev.NOT_RUN:
                reasons[p.why[:160]] = reasons.get(p.why[:160], 0) + 1
        a.update({"of": t.id, "samples": n, "seed": seed, "counts": {"violated": bad, "ok": count[ev.OK], "unknown": unknown, "not_run": missing},
                  "interval": {"method": "Clopper-Pearson (exact, two-sided), counts of unknown samples taken both ways", "confidence": q["confidence"],
                               "lower": lower, "upper": upper, "max_rate": q["max_rate"]},
                  "unknown_reasons": dict(sorted(reasons.items(), key=lambda x: -x[1])[:5]), "sampled": stats, "attribution": attribution,
                  "draws_sha256": hashlib.sha256(json.dumps(draws, sort_keys=True).encode()).hexdigest(),
                  "distributions": self.cfg["distributions"], "correlation": self.cfg["correlation"]})
        self.cfg["draws_sha256"] = a["draws_sha256"]
        if len(got.varied) <= MAX_AXIS_PARTS:
            axes = self.axes(t, got.varied, (-1.0, 1.0))
            a["sensitivity"] = an.sensitivity(axes, nominal[t.id], got.varied, bool(got.groups), (stats.get("value") or {}).get("std"))
        else:
            a["sensitivity"] = f"not computed: {len(got.varied)} parts, at most {MAX_AXIS_PARTS}"
        self.rows[t.id]["sampled"] = {**a["counts"], "n": n, "requirement": r.id, **{k: stats[k] for k in ("value", "low", "high") if k in stats},
                                      "note": stats["note"]}
        self.limits = {"max_rate": str(r.params["max_rate"]), "confidence": str(r.params["confidence"])}
        u = unit_of(t)
        self.measures = [Measurement("violations", float(bad), "", t.scenario, f"of {n} samples"),
                         Measurement("samples without an answer", float(unknown + missing), "", t.scenario, "not simulated, not measurable or too close to decide"),
                         Measurement("violation rate, lower bound", lower * 100, "%", t.scenario, f"{conf} exact interval, unknown samples taken as conforming"),
                         Measurement("violation rate, upper bound", upper * 100, "%", t.scenario, f"{conf} exact interval, unknown samples taken as violating")]
        for side in ("value", "low", "high"):
            s = stats.get(side)
            if s and s["n"]:
                for k in ("mean", "std", "min", "max"):
                    if s[k] is not None:
                        self.measures.append(Measurement(f"sampled {side} {k}", s[k], u, t.scenario, "sampled, not worst case"))
                if s.get("margin_sigma") is not None:
                    self.measures.append(Measurement(f"margin of the sampled {side}", s["margin_sigma"], "sigma", t.scenario, "from the sampled mean to the nearest limit"))
        self.caveats.append("sampled extremes are not worst case; the result holds for the stated distributions only, which no tool has checked")
        said = (f"{bad} of {n} samples drawn for {', '.join(v.ref for v in got.varied)} violate {t.id}" + (f", {unknown} have no answer" if unknown else "") + (f", {missing} were not run" if missing else "")
                + f"; {conf} exact interval of the violation rate of the sampled distribution {lower * 100:.4g} to {upper * 100:.4g} %, limit {q['max_rate'] * 100:g} %")
        if lower > q["max_rate"]:
            return self._out(r, Verdict.FAIL, said, validity=Validity.INCOMPLETE if missing else Validity.VALID)
        if missing:
            return self._out(r, Verdict.INDETERMINATE, f"{said}. The campaign is incomplete", self.b.stopped() or Status.TIMEOUT, Validity.INCOMPLETE)
        if upper <= q["max_rate"]:
            return self._out(r, Verdict.PASS, said)
        need = math.ceil(math.log((1 - q["confidence"]) / 2) / math.log1p(-q["max_rate"]))
        hint = f" (without a single violation, {need} samples would be needed)" if need > n else ""
        return self._out(r, Verdict.INDETERMINATE, f"{n} samples cannot decide{hint}: {said}")

    def campaign(self, t, got, sampler, n, seed) -> tuple:
        """(draws, points) of n samples. Requirements of one scenario with the same sampling share the simulations."""
        mates = [t]
        for r in self.intent.requirements:
            if r.kind == RATE:
                q = _read(self.ctx.project, r, self.scenarios)
                o = q["of"][0]
                if o.scenario == t.scenario and (q["samples"], q["seed"]) == (n, seed) and o not in mates and self._same(q, got, o):
                    mates.append(o)
        key = (t.scenario, n, seed, json.dumps([v.record() for v in got.varied]), json.dumps([[g.parts, g.coefficient] for g in got.groups]))
        if (key, t.id) not in self._campaigns:
            draws = [sampler.draw(seed, i) for i in range(n)]

            def one(i):
                deck = self.b.deck(t.scenario, mates, draws[i])
                have = {e.ref: e.value for e in deck.elements if e.ref in draws[i]}
                if deck.simulatable and have != draws[i]:
                    raise AssertionError("the deck does not hold the drawn values")
                return self.b.evaluate(deck, mates)

            rows = self.b.variants([lambda i=i: one(i) for i in range(n)])
            for m in mates:
                self._campaigns[(key, m.id)] = (draws, [None if x is None else x[m.id] for x in rows])
        return self._campaigns[(key, t.id)]

    def _same(self, q, got, o) -> bool:
        other = resolve(self.b.deck(o.scenario, [o]), self.ctx.design, self.tol, q["keys"], q["require"], q["parts"] or None)
        try:
            self.b.limits(o)
        except RatingError:
            return False
        return not other.problems and [v.record() for v in other.varied] == [v.record() for v in got.varied]

    # ---- stat.corners

    def corners(self, r, q, decks, nominal) -> RequirementResult:
        t = q["of"][0]
        got, early = self.resolved(r, q, decks[t.scenario])
        if early:
            return early
        k = len(got.varied)
        if k > MAX_CORNER_PARTS:
            return self._out(r, Verdict.NOT_VERIFIED, f"{k} parts have a tolerance; at most {MAX_CORNER_PARTS} can be enumerated ({2 ** k} corners). Name them with "
                             "'parts', the others are then held at nominal", Status.UNSUPPORTED, Validity.NONE)
        if any(v.entry.dist == "normal" for v in got.varied):
            self.caveats.append("a normal distribution has no limit; its corners are taken at the stated tolerance, which real values exceed at times")
        if got.groups:
            self.caveats.append("corners ignore the stated correlation: some of them are improbable combinations")
        self.caveats.append("the verdict is about the corners: they are not guaranteed to be the extremes when the response is not monotonic or parts interact")
        signs = list(itertools.product((-1.0, 1.0), repeat=k))
        points = self.b.variants([lambda s=s: self._point(t, {v.ref: v.nominal * (1 + f * v.tolerance) for v, f in zip(got.varied, s)}) for s in signs])
        axes = self.axes(t, got.varied, an.AXIS)
        mono = an.monotonicity(axes, nominal[t.id], got.varied)
        lows = [(p.low, s) for p, s in zip(points, signs) if p is not None and p.known and p.low is not None]
        highs = [(p.high, s) for p, s in zip(points, signs) if p is not None and p.known and p.high is not None]
        name = lambda s: {v.ref: "+" if f > 0 else "-" for v, f in zip(got.varied, s)}
        a = self.scope["analysis"]
        a.update({"of": t.id, "corners": len(signs), "distributions": self.cfg["distributions"],
                  "lowest": {"value": min(lows)[0], "corner": name(min(lows)[1])} if lows else None,
                  "highest": {"value": max(highs)[0], "corner": name(max(highs)[1])} if highs else None,
                  "violating": [name(s) for p, s in zip(points, signs) if p is not None and p.state == ev.VIOLATED][:16],
                  "counts": {s: sum(1 for p in points if (p.state if p is not None else ev.NOT_RUN) == s) for s in (ev.OK, ev.VIOLATED, ev.UNKNOWN, ev.UNSIMULATABLE, ev.NOT_RUN)},
                  "monotonicity": mono, "sensitivity": an.sensitivity(axes, nominal[t.id], got.varied, bool(got.groups), None)})
        a["sensitivity"].pop("linear_sigma_over_sampled", None)
        u = unit_of(t)
        self.measures = [Measurement(f"{w} corner", a[w]["value"], u, t.scenario, "at " + ", ".join(f"{x}{y}" for x, y in a[w]["corner"].items()))
                         for w in ("lowest", "highest") if a[w]]
        self.rows[t.id]["corners"] = {"requirement": r.id, "lowest": a["lowest"], "highest": a["highest"], "counts": a["counts"], "not_monotonic": mono["not_monotonic"]}
        inner = [(v.ref, f, axes[v.ref].get(f)) for v in got.varied for f in an.AXIS if f]
        if nominal[t.id].state == ev.VIOLATED:
            return self._out(r, Verdict.FAIL, f"{t.id} is violated with nominal values: {nominal[t.id].why}")
        bad = [(p, name(s)) for p, s in zip(points, signs) if p is not None and p.state == ev.VIOLATED]
        span = f" (corner values {show(min(lows)[0], u)} to {show(max(highs)[0], u)})" if lows and highs else ""
        if bad:
            return self._out(r, Verdict.FAIL, f"{len(bad)} of {len(signs)} corners violate {t.id}{span}; first at {', '.join(x + y for x, y in bad[0][1].items())}: {bad[0][0].why}")
        for ref, f, p in inner:
            if p is not None and p.state == ev.VIOLATED:
                return self._out(r, Verdict.FAIL, f"{t.id} is violated inside the tolerance box, at {ref} {f * 100:+g} % of its tolerance, although no corner violates it: {p.why}")
        if any(p is None or p.state == ev.NOT_RUN for p in [*points, *(p for _, _, p in inner)]):
            return self._out(r, Verdict.INDETERMINATE, f"not every corner was evaluated{span}", self.b.stopped() or Status.TIMEOUT, Validity.INCOMPLETE)
        odd = [p for p in points if not p.known]
        if odd or nominal[t.id].state != ev.OK:
            return self._out(r, Verdict.INDETERMINATE, f"{len(odd)} of {len(signs)} corners have no answer{span}: {odd[0].why}" if odd else
                             f"the nominal circuit has no answer: {nominal[t.id].why}")
        if mono["not_monotonic"]:
            return self._out(r, Verdict.INDETERMINATE, f"all {len(signs)} corners meet {t.id}{span}, but the response is not monotonic along "
                             f"{', '.join(mono['not_monotonic'])}, so the corners do not bound it: {next(x['why'] for x in mono['axes'] if x['monotonic'] is False)}")
        hidden = [(ref, p) for ref, _, p in inner if not p.known]
        if hidden:
            return self._out(r, Verdict.INDETERMINATE, f"all {len(signs)} corners meet {t.id}{span}, but a point between them on the axis of {hidden[0][0]} has no answer: {hidden[0][1].why}")
        return self._out(r, Verdict.PASS, f"all {len(signs)} corners of {', '.join(v.ref for v in got.varied)} meet {t.id}{span}; corners only"
                         + ("" if not mono["unknown"] else f"; monotonicity along {', '.join(mono['unknown'])} could not be checked"))

    # ---- faults

    def _matrix(self, faults, of) -> tuple:
        """fault id -> requirement id -> cell."""
        scen = list(dict.fromkeys(t.scenario for t in of))
        jobs = [(f, s) for f in faults for s in scen]
        got = self.b.variants([lambda f=f, s=s: ft.respond(self.b, f, self.scenarios[s], [t for t in of if t.scenario == s]) for f, s in jobs])
        out: dict = {f.id: {} for f in faults}
        for (f, s), cells in zip(jobs, got):
            for t in of:
                if t.scenario == s:
                    out[f.id][t.id] = cells[t.id] if cells else {"class": ev.NOT_RUN, "why": "not started", "value": None}
        return out

    def _record_faults(self, of, matrix) -> None:
        for t in of:
            row = self.rows[t.id].setdefault("faults", {c: [] for c in ft.CLASSES})
            for fid, cells in matrix.items():
                if t.id in cells and fid not in row[cells[t.id]["class"]]:
                    row[cells[t.id]["class"]].append(fid)

    def response(self, r, q, decks, nominal) -> RequirementResult:
        weak = [t.id for t in q["of"] if nominal[t.id].state != ev.OK]
        if weak:
            return self._out(r, Verdict.NOT_VERIFIED, f"without a fault, {weak[0]} does not pass ({nominal[weak[0]].why}), so its response to one says nothing",
                             Status.COMPLETED, Validity.VALID)
        m = self._matrix(q["faults"], q["of"])
        self._record_faults(q["of"], m)
        a = self.scope["analysis"]
        a.update({"expect": r.params["expect"], "by": q["by"], "faults": {f.id: f.text() for f in q["faults"]}, "matrix": m})
        self.cfg["faults"] = a["faults"]
        self._fault_caveats(q["faults"])
        cells = [(f.id, rid, c) for f in q["faults"] for rid, c in m[f.id].items()]
        absent = [x for x in cells if x[2]["class"] in (ft.NOT_APPLICABLE, ft.EQUIVALENT)]
        if absent:
            return self._out(r, Verdict.NOT_VERIFIED, f"fault {absent[0][0]} does not exist in this circuit or for {absent[0][1]} ({absent[0][2]['why']})",
                             Status.UNSUPPORTED, Validity.NONE)
        expect = r.params["expect"]
        if expect == "tolerated":
            wrong = [x for x in cells if x[2]["class"] == ft.DETECTED]
            good = ft.NOT_NOTICED
        elif q["by"] == "all":
            wrong = [x for x in cells if x[2]["class"] == ft.NOT_NOTICED]
            good = ft.DETECTED
        else:
            good = ft.DETECTED
            wrong = [next(x for x in cells if x[0] == f.id) for f in q["faults"] if all(c["class"] == ft.NOT_NOTICED for c in m[f.id].values())]
            cells = [x for x in cells if not any(c["class"] == ft.DETECTED for c in m[x[0]].values())]
        if wrong:
            f, rid, c = wrong[0]
            return self._out(r, Verdict.FAIL, (f"{rid} is violated with fault {f}: {c['why']}" if expect == "tolerated" else
                                               f"fault {f} is not noticed by {rid if q['by'] == 'all' else 'any of ' + ', '.join(m[f])}: {c['why']}")
                             + (f" ({len(wrong)} such cases)" if len(wrong) > 1 else ""))
        late = [x for x in cells if x[2]["class"] == ev.NOT_RUN]
        if late:
            return self._out(r, Verdict.INDETERMINATE, "not every fault was simulated", self.b.stopped() or Status.TIMEOUT, Validity.INCOMPLETE)
        odd = [x for x in cells if x[2]["class"] != good]
        if odd:
            f, rid, c = odd[0]
            return self._out(r, Verdict.INDETERMINATE, f"fault {f}, {rid}: {c['class']} ({c['why']}), which is neither detected nor tolerated")
        return self._out(r, Verdict.PASS, f"{len(q['faults'])} fault(s) {expect}" + (f" by {'each' if q['by'] == 'all' else 'at least one'} of " if expect == "detected" else " with ")
                         + ", ".join(t.id for t in q["of"]) + "".join(f"; {f.id} is a stated resistance of {f.resistance:g} ohm, not an open connection" for f in q["faults"]
                                                                          if f.kind == "open" and f.resistance is not None and f.resistance < ft.OPEN_FROM))

    def _fault_caveats(self, faults) -> None:
        self.caveats.append("single faults; what a part or a model does when overstressed is not simulated")
        if any(f.kind == "open" for f in faults):
            self.caveats.append(f"an open is a resistance ({' and '.join(f'{x:g}' for x in ft.R_OPEN)} ohm, unless stated); from {ft.OPEN_FROM:g} ohm on, both its sides are "
                                f"also pulled through {ft.R_LEAK:g} ohm to three potentials between the lowest and the highest source voltage, and all answers must agree")
        if any(f.kind == "short" for f in faults):
            self.caveats.append(f"a short is {ft.R_SHORT:g} ohm, unless stated")
        if any(f.time is not None for f in faults):
            self.caveats.append("a fault in time is a switch; it is evaluated again with a quarter of the maximum step and both answers must agree")

    def coverage(self, r, q, decks, nominal) -> RequirementResult:
        usable = [t for t in q["of"] if nominal[t.id].state == ev.OK and t.id not in self.assumed and self.base.get(t.id, (None,))[0] is Verdict.PASS]
        faults = ft.systematic(self.b, decks, q["kinds"], q["drift"], q["parts"])
        ids = {f.id for f in faults}
        named = {x for d in decks.values() for x in (*d.terminals, *d.dnp, *(s.name for s in d.scenario.sources))}
        stray = [x for x in q["parts"] if x not in named]
        if stray:
            return self._out(r, Verdict.NOT_VERIFIED, f"parts names {stray[0]}, which is not a simulated part or a source of the scenario", Status.UNSUPPORTED, Validity.NONE)
        unknown = [x for x in q["min_detected"] if x not in ids]
        if unknown:
            return self._out(r, Verdict.NOT_VERIFIED, f"min_detected names {unknown[0]}, which is not a fault of this circuit (for example: {', '.join(sorted(ids)[:4])})",
                             Status.UNSUPPORTED, Validity.NONE)
        if not usable or not faults or len(faults) > ft.MAX_FAULTS:
            why = (f"no requirement is usable: none passes without a fault, or a model assumes it ({nominal[q['of'][0].id].why})" if not usable else "the circuit has no part to which a fault applies"
                   if not faults else f"{len(faults)} faults, at most {ft.MAX_FAULTS}; restrict kinds or parts")
            return self._out(r, Verdict.NOT_VERIFIED, why, Status.UNSUPPORTED, Validity.NONE)
        left = [t.id for t in q["of"] if t not in usable]
        if left:
            self.caveats.append(f"left out, because they do not pass without a fault or a model assumes them: {', '.join(left)}")
        m = self._matrix(faults, usable)
        self._record_faults(usable, m)
        self._fault_caveats(faults)
        rank = (ft.DETECTED, ev.NOT_RUN, ev.UNSIMULATABLE, ft.INDETERMINATE, ft.NOT_NOTICED, ft.EQUIVALENT, ft.NOT_APPLICABLE)
        overall = {f: next(c for c in rank if any(x["class"] == c for x in cells.values())) for f, cells in m.items()}
        by = {c: sorted(f for f, x in overall.items() if x == c) for c in ft.CLASSES}
        noticed = {t.id: [f for f in m if m[f][t.id]["class"] == ft.DETECTED] for t in usable}
        a = self.scope["analysis"]
        a.update({"faults": {f.id: f.text() for f in faults}, "drift": q["drift"], "classes": by, "counts": {c: len(x) for c, x in by.items()}, "matrix": m,
                  "requirements": {k: {"notices": v, "notices_alone": [f for f in v if not any(f in w for o, w in noticed.items() if o != k)]} for k, v in noticed.items()},
                  "notice_nothing": [k for k, v in noticed.items() if not v],
                  "note": "counts over this list of single faults only; they are not a probability and say nothing about other faults"})
        self.cfg["faults"] = {"drift": q["drift"], "kinds": q["kinds"], "list_sha256": hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()}
        self.measures = [Measurement(f"faults {c}", float(len(by[c])), "", None, f"of {len(faults)} in the list") for c in ft.CLASSES]
        said = f"{len(faults)} single faults: " + ", ".join(f"{len(by[c])} {c.replace('_', ' ')}" for c in ft.CLASSES if by[c])
        if not q["min_detected"]:
            if by[ev.NOT_RUN]:
                return self._out(r, Verdict.NOT_VERIFIED, f"the analysis is incomplete. {said}", self.b.stopped() or Status.TIMEOUT, Validity.INCOMPLETE)
            return self._out(r, Verdict.NOT_APPLICABLE, f"analysis only, no verdict was asked for. {said}")
        self.limits = {"min_detected": ", ".join(q["min_detected"])}
        for cls, verdict in ((ft.NOT_NOTICED, Verdict.FAIL), (ft.EQUIVALENT, Verdict.NOT_VERIFIED), (ft.NOT_APPLICABLE, Verdict.NOT_VERIFIED),
                             (ft.INDETERMINATE, Verdict.INDETERMINATE), (ev.UNSIMULATABLE, Verdict.INDETERMINATE), (ev.NOT_RUN, Verdict.INDETERMINATE)):
            hit = [f for f in q["min_detected"] if overall[f] == cls]
            if hit:
                late = cls == ev.NOT_RUN
                return self._out(r, verdict, f"{', '.join(hit)}: {cls.replace('_', ' ')} ({next(iter(m[hit[0]].values()))['why']}). {said}",
                                 (self.b.stopped() or Status.TIMEOUT) if late else Status.COMPLETED, Validity.INCOMPLETE if late else Validity.VALID)
        if by[ev.NOT_RUN]:
            return self._out(r, Verdict.INDETERMINATE, f"the analysis is incomplete. {said}", self.b.stopped() or Status.TIMEOUT, Validity.INCOMPLETE)
        return self._out(r, Verdict.PASS, f"{len(q['min_detected'])} required faults are detected. {said}")
