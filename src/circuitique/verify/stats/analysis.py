"""What the simulated variants say beyond a verdict. Every function returns plain data for the report."""
from __future__ import annotations

import itertools
import math

from ..quantity import show
from ..spice.measure import ANALYSES, unit_of
from . import evaluate as ev

AXIS = (-1.0, -0.5, 0.0, 0.5, 1.0)      # fractions of the tolerance at which an axis is sampled
MIN_GROUP = 5                           # violating and conforming samples needed for an association
BINS = 20


def number(p) -> float | None:
    """One number for a point with a single value; None for a range or no number."""
    return p.low if p is not None and p.low is not None and p.low == p.high else None


def moments(xs: list) -> dict:
    n = len(xs)
    if not n:
        return {"n": 0}
    mean = math.fsum(xs) / n
    std = math.sqrt(math.fsum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 else None
    return {"n": n, "mean": mean, "std": std, "min": min(xs), "max": max(xs)}


def histogram(xs: list) -> dict | None:
    if len(xs) < 2 or min(xs) == max(xs):
        return None
    lo, hi = min(xs), max(xs)
    counts = [0] * BINS
    for x in xs:
        counts[min(BINS - 1, int((x - lo) / (hi - lo) * BINS))] += 1
    return {"low": lo, "high": hi, "counts": counts}


def sampled(points: list, limits: tuple) -> dict:
    """Statistics of the measured values of the samples, with the margin in units of the sampled standard deviation."""
    out = {"note": "sampled, not worst case: the extremes of random draws are not bounds"}
    lows = [p.low for p in points if p is not None and p.low is not None and p.known]
    highs = [p.high for p in points if p is not None and p.high is not None and p.known]
    for name, xs, limit, sign in (("low", lows, limits[0], 1), ("high", highs, limits[1], -1)):
        m = moments(xs)
        if limit is not None and m["n"] > 1 and m["std"]:
            m["margin_sigma"] = sign * (m["mean"] - limit) / m["std"]
        out[name] = m
    if lows == highs:
        out["value"] = {**out.pop("low"), **{k: v for k, v in out.pop("high").items() if k != "margin_sigma"}}
        ms = [sign * (out["value"]["mean"] - lim) / out["value"]["std"] for lim, sign in ((limits[0], 1), (limits[1], -1))
              if lim is not None and out["value"].get("std")]
        if ms:
            out["value"]["margin_sigma"] = min(ms)
        out["histogram"] = histogram(lows)
    out["without_a_number"] = len([p for p in points if p is not None and p.known and p.low is None])
    return out


def sensitivity(axes: dict, nominal, varied: list, correlated: bool, std: float | None) -> dict:
    """One-at-a-time, from the points at the two tolerance limits. ``axes``: ref -> {fraction: Point}."""
    y0 = number(nominal)
    rows = []
    for v in varied:
        lo, hi = axes.get(v.ref, {}).get(-1.0), axes.get(v.ref, {}).get(1.0)
        a, b = number(lo), number(hi)
        row = {"part": v.ref, "at_minus_limit": a, "at_plus_limit": b, "normalised": None, "swing": None}
        if a is not None and b is not None:
            row["swing"] = b - a
            if y0:
                row["normalised"] = (b - a) / (2 * v.tolerance * y0)      # d ln y / d ln x, between the limits
            row["sigma_contribution"] = abs(b - a) / (2 * v.tolerance) * v.sigma
        rows.append(row)
    rows.sort(key=lambda r: -abs(r["swing"] or 0))
    out = {"method": "one part at a time, at its two tolerance limits, all others nominal; normalised = relative change of the value per "
                     "relative change of the part", "parts": rows}
    var = [r["sigma_contribution"] for r in rows if r.get("sigma_contribution") is not None]
    if correlated:
        out["variance_shares"] = "refused: some parts are stated to be correlated, so the variance does not split into shares of single parts"
    elif len(var) != len(rows) or not var or not sum(var):
        out["variance_shares"] = "not available: not every part has a number at both limits"
    else:
        total = sum(x * x for x in var)
        out["variance_shares"] = {r["part"]: r["sigma_contribution"] ** 2 / total for r in rows}
        out["linear_sigma"] = math.sqrt(total)
        out["linear_sigma_over_sampled"] = math.sqrt(total) / std if std else None
    return out


def monotonicity(axes: dict, nominal, varied: list) -> dict:
    """Whether the value is monotonic along each axis, at the points of AXIS, with all other parts nominal."""
    rows = []
    for v in varied:
        pts = {**axes.get(v.ref, {}), 0.0: nominal}
        seq = [pts.get(f) for f in AXIS]
        row = {"part": v.ref, "monotonic": None, "why": ""}
        if any(p is None or p.low is None or not p.known for p in seq):
            row["why"] = "not every point has a number"
        else:
            bad = []
            for side in ("low", "high"):
                ys = [getattr(p, side) for p in seq]
                steps = [(b - a, max(p.unc, q.unc, 1e-9 * max(abs(a), abs(b)))) for (a, p), (b, q) in itertools.pairwise(zip(ys, seq))]
                if any(d > u for d, u in steps) and any(d < -u for d, u in steps):
                    bad.append(f"{', '.join(f'{y:.6g}' for y in ys)} at {', '.join(f'{f:+g}' for f in AXIS)} of the tolerance")
            row["monotonic"], row["why"] = not bad, "; ".join(dict.fromkeys(bad))
        rows.append(row)
    return {"method": f"{len(AXIS)} points per part between its limits, all others nominal; interactions and features between the points are not seen",
            "axes": rows, "not_monotonic": [r["part"] for r in rows if r["monotonic"] is False], "unknown": [r["part"] for r in rows if r["monotonic"] is None]}


def attribution(draws: list, points: list, varied: list, groups: list, sampler) -> dict:
    """Which parts' draws go together with the violations. An association in the samples, not a cause."""
    bad = [d for d, p in zip(draws, points) if d and p and p.state == ev.VIOLATED]
    good = [d for d, p in zip(draws, points) if d and p and p.state == ev.OK]
    out = {"label": "association", "violating": len(bad), "conforming": len(good)}
    if len(bad) < MIN_GROUP or len(good) < MIN_GROUP:
        return {**out, "parts": [], "note": f"needs at least {MIN_GROUP} violating and {MIN_GROUP} conforming samples"}
    mates = {r: [x for x in g.parts if x != r] for g in groups for r in g.parts}
    rows = []
    for v in varied:
        auc = sampler.auc([d[v.ref] for d in bad], [d[v.ref] for d in good])
        row = {"part": v.ref, "probability_higher_in_violations": auc, "mean_deviation_violating": math.fsum(d[v.ref] for d in bad) / len(bad) / v.nominal - 1,
               "mean_deviation_conforming": math.fsum(d[v.ref] for d in good) / len(good) / v.nominal - 1}
        if v.ref in mates:
            row["correlated_with"] = mates[v.ref]
        rows.append(row)
    rows.sort(key=lambda r: -abs(r["probability_higher_in_violations"] - 0.5))
    return {**out, "parts": rows, "note": "probability that the part's value is higher in a violating than in a conforming sample (0.5: no association); "
                                          "an association does not show a cause, and correlated parts share theirs"}


def conditions(intent, scenarios: dict, req) -> dict:
    """The operating conditions under which the intent evaluates this quantity, next to the ones it uses anywhere. Factual only."""
    def key(r):
        return (r.kind, *(str(r.params.get(k)) for k in ("at", "ref", "through", "part", "pin", "pins")))

    def facts(sc):
        out = {"temperature": show(sc.temperature, "degC")}
        for s in sc.sources:
            out[f"source {s.name}"] = show(s.dc, {"V": "V", "I": "A"}[s.kind]) if s.shape is None else s.shape[0]
        for ld in sc.loads:
            out[f"load {ld.name}"] = show(ld.value, {"R": "ohm", "C": "F", "L": "H", "I": "A"}[ld.kind])
        return out

    same = [r for r in intent.requirements if r.kind in ANALYSES and key(r) == key(req) and r.scenario in scenarios]
    used = [facts(scenarios[r.scenario]) for r in same]
    anywhere = [facts(s) for s in scenarios.values()]
    out = {}
    for name in sorted({k for f in anywhere for k in f}):
        mine = list(dict.fromkeys(f.get(name, "absent") for f in used))
        rest = [x for x in dict.fromkeys(f.get(name, "absent") for f in anywhere) if x not in mine]
        out[name] = {"covered": mine, "only_in_other_scenarios": rest, "single_value": len(mine) == 1}
    return {"requirement": req.id, "evaluated_by": [r.id for r in same], "conditions": out,
            "missing": [f"{k}: only {v['covered'][0]}" + (f" (the intent also uses {', '.join(v['only_in_other_scenarios'])})" if v["only_in_other_scenarios"] else
                                                          " (the only value in the intent)") for k, v in out.items() if v["single_value"]]}


def point(p) -> dict | None:
    return None if p is None else {"state": p.state, "low": p.low, "high": p.high, "margin": p.margin, "why": p.why}


def comparison(intent, per_req: dict) -> dict:
    """requirement id -> its row of the table nominal / tolerance / corners / faults."""
    out = {}
    for rid, parts in per_req.items():
        r = intent.requirement(rid)
        out[rid] = {"unit": unit_of(r), "limits": {k: str(r.params[k]) for k in ("min", "max") if r.params.get(k) is not None},
                    "nominal": parts.get("nominal"), "sampled": parts.get("sampled"), "corners": parts.get("corners"), "faults": parts.get("faults")}
    return out
