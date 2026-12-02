"""Evaluate requirements on one variant of a deck, with every guard of the simulation engine, and many variants in parallel."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import time

from ...model import LoadError
from ..model import Status, Verdict
from ..spice.deck import build_deck
from ..spice.measure import RATING_UNIT, Unmeasurable, gaps, judge, limits, measure, precheck, rating_limit
from ..spice.simulate import simulate

OK, VIOLATED, UNKNOWN, UNSIMULATABLE, NOT_RUN = "ok", "violated", "unknown", "unsimulatable", "not_run"


@dataclass
class Point:
    """The answer of one requirement on one variant. Only ``ok`` and ``violated`` are answers; everything else is unknown."""

    state: str
    why: str = ""
    low: float | None = None       # None when the verdict does not rest on a measured number
    high: float | None = None
    margin: float | None = None
    unc: float = 0.0

    @property
    def known(self) -> bool:
        return self.state in (OK, VIOLATED)


class Bench:
    """What every variant of a run shares."""

    def __init__(self, ctx, exe: str, dnp, notes, workers: int, time_limit: float):
        self.project, self.design, self.exe = ctx.project, ctx.design, exe
        self.dnp, self.notes, self.workers = dnp, notes, workers
        self.workdir = ctx.scratch("stats")
        self.timeout, self.cancel = ctx.timeout, ctx.cancel
        self.deadline = time.monotonic() + time_limit
        self.time_limit = time_limit
        self.evaluated = 0

    def stopped(self) -> Status | None:
        if self.cancel.is_set():
            return Status.CANCELLED
        return Status.TIMEOUT if time.monotonic() > self.deadline else None

    def deck(self, scenario, reqs, overrides=None):
        return build_deck(self.design, self.project, scenario, overrides, dnp=self.dnp, notes=self.notes, requirements=list(reqs))

    def limits(self, r) -> tuple:
        return (None, rating_limit(r, self.project, self.design)[0]) if r.kind in RATING_UNIT else limits(r)

    def evaluate(self, deck, reqs, check=None) -> dict:
        """requirement id -> Point. ``check(sim)`` may name a reason why the simulation is not the one that was meant."""
        def every(state, why):
            return {r.id: Point(state, why) for r in reqs}

        if deck.unbound:
            return every(UNSIMULATABLE, f"{deck.unbound[0][0]}: {deck.unbound[0][1]}")
        if deck.unsupported:
            return every(UNSIMULATABLE, deck.unsupported[0])
        out, todo = {}, []
        for r in reqs:
            early = precheck(r, deck)
            if early:
                out[r.id] = Point(VIOLATED if early[0] is Verdict.FAIL else UNKNOWN, early[1])
            else:
                todo.append(r)
        if not todo:
            return out
        if deck.blocked:
            return {**out, **{r.id: Point(UNSIMULATABLE, deck.blocked[0][1]) for r in todo}}
        # where a model is known not to apply no point is an answer, so whether the state is stable does not matter
        sim = simulate(deck, self.exe, workdir=self.workdir, timeout=self.timeout, cancel=self.cancel,
                       stability=not (deck.unfed or deck.unranged or deck.unroled))
        self.evaluated += 1
        if sim.status is not Status.COMPLETED:
            state = NOT_RUN if sim.status is Status.CANCELLED else UNSIMULATABLE
            return {**out, **{r.id: Point(state, f"{sim.status.value}: {sim.message}") for r in todo}}
        wrong = check(sim) if check else ""
        doubt = wrong or sim.unstable
        for r in todo:
            out[r.id] = self._point(r, sim, doubt)
        return out

    def _point(self, r, sim, doubt) -> Point:
        """The answer of one variant, under the contract of a simulated verdict (``spice.contract``): no number that a gap of the model
        or of the scenario may have made counts either way, and one that only leaves part of the requirement unexamined counts only as
        a violation."""
        try:
            lo, hi = self.limits(r)
            fine, coarse = measure(r, sim), measure(r, sim, sim.coarse)
        except Unmeasurable as e:
            return Point(VIOLATED if e.verdict is Verdict.FAIL and not doubt and not any(g.blocks == "verdict" for g in gaps(r, sim, None)) else UNKNOWN, str(e))
        except LoadError as e:
            return Point(UNKNOWN, str(e))
        verdict, reason, margin, unc = judge(fine, coarse, lo, hi)
        state = {Verdict.PASS: OK, Verdict.FAIL: VIOLATED}.get(verdict, UNKNOWN)
        if doubt and state in (OK, VIOLATED):
            return Point(UNKNOWN, doubt)
        found = gaps(r, sim, fine)
        stop = next((g.fact for g in found if g.blocks == "verdict" or state == OK), "")
        if stop and state in (OK, VIOLATED):
            return Point(UNKNOWN, stop)
        low, high = (None, None) if fine.decided else (fine.low, fine.high)
        return Point(state, reason, low, high, margin, unc)

    def variants(self, jobs: list) -> list:
        """Results of the jobs (callables) in their order; None for a job that was not started because the run was stopped."""
        def guarded(job):
            return None if self.stopped() else job()

        if len(jobs) < 2:
            return [guarded(j) for j in jobs]
        with ThreadPoolExecutor(self.workers) as pool:
            return list(pool.map(guarded, jobs))
