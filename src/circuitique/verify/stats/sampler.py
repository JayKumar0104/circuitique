"""Random draws come from spicefault (external, MIT): its distributions, correlation and per-sample random streams.

Only the draws and its exact binomial interval and rank statistic are used. Its simulation layer is not: Circuitique puts
the drawn values into its own deck, so what is recorded is what was simulated.
"""
from __future__ import annotations

from importlib import import_module, metadata
import math

QUALIFIED = "0.6.0"


class SamplerError(Exception):
    """The sampler is missing, is not the qualified version, or returned something that is not a draw."""


class _Values:
    """What spicefault asks of a netlist: the nominal value of a component."""

    def __init__(self, values: dict):
        self.values = values

    def value(self, component: str, parameter: str = "value") -> float:
        return self.values[component]


def versions() -> dict:
    out = {}
    for name in ("spicefault", "numpy"):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def missing() -> str:
    """Why sampled requirements cannot be evaluated ('' if they can)."""
    v = versions()["spicefault"]
    if v is None:
        return "the sampler spicefault is not installed (pip install 'circuitique[stats]')"
    if v != QUALIFIED:
        return f"spicefault {v} is installed; {QUALIFIED} is the version whose draws were checked"
    return ""


class Sampler:
    def __init__(self, varied: list, groups: list):
        why = missing()
        if why:
            raise SamplerError(why)
        try:
            lib = import_module("spicefault.variation")
            self._stream = import_module("spicefault.experiments.seeding").sample_stream
            st = import_module("spicefault.reliability.statistics")
        except Exception as e:       # a broken installation must not stop the other requirements
            raise SamplerError(f"spicefault cannot be imported: {type(e).__name__}: {e}") from None
        self._interval, self._auc = st.clopper_pearson_interval, st.auc
        self.varied = list(varied)
        self._nominal = _Values({v.ref: v.nominal for v in varied})
        one = {v.ref: self._variation(lib, v) for v in varied}
        group_of = {r: g for g in groups for r in g.parts}
        order, done = [], set()
        for ref in sorted(one):
            g = group_of.get(ref)
            if g is None:
                order.append(one[ref])
            elif id(g) not in done:
                done.add(id(g))
                order.append(lib.CorrelatedVariation([one[r] for r in g.parts], g.coefficient))
        try:
            self._set = lib.VariationSet(order)
        except ValueError as e:
            raise SamplerError(f"spicefault: {e}") from None
        self._bounds = {v.ref: None if v.entry.dist == "normal" else (v.nominal * (1 - v.tolerance), v.nominal * (1 + v.tolerance)) for v in varied}

    @staticmethod
    def _variation(lib, v):
        if v.entry.dist == "uniform":
            return lib.ToleranceVariation(v.ref, v.tolerance)
        k = v.entry.sigma_at_limit
        return lib.NormalVariation(v.ref, None, v.nominal * v.tolerance / k, truncate=k if v.entry.dist == "truncated_normal" else None)

    def draw(self, seed: int, i: int) -> dict:
        """ref -> value of sample i. It depends on the seed and on i only, not on what else was drawn or on the order."""
        got = {ref: float(x) for (ref, _), x in self._set.sample(self._stream(seed, i), self._nominal).values.items()}
        if set(got) != set(self._bounds):
            raise SamplerError(f"spicefault drew {sorted(got)}, {sorted(self._bounds)} were asked for")
        for ref, x in got.items():
            b = self._bounds[ref]
            if not math.isfinite(x) or (b and not b[0] * (1 - 1e-12) <= x <= b[1] * (1 + 1e-12)):
                raise SamplerError(f"spicefault drew {x!r} for {ref}, which is not in its distribution")
        return got

    def interval(self, k: int, n: int, confidence: float) -> tuple:
        """Clopper-Pearson interval of a proportion, checked against the binomial tails it is defined by."""
        lo, hi = map(float, self._interval(k, n, confidence))
        tail = (1 - confidence) / 2
        if not (0 <= lo <= k / n <= hi <= 1) or (k < n and abs(tail_at_most(k, n, hi) - tail) > 1e-6 * tail) or (
                k > 0 and abs(tail_at_most(n - k, n, 1 - lo) - tail) > 1e-6 * tail):
            raise SamplerError(f"spicefault's interval for {k} of {n} is not a Clopper-Pearson interval")
        return lo, hi

    def auc(self, a: list, b: list) -> float:
        import numpy as np
        return float(self._auc(np.asarray(a, dtype=float), np.asarray(b, dtype=float)))


def tail_at_most(k: int, n: int, p: float) -> float:
    """P(X <= k), X ~ Binomial(n, p)."""
    if p <= 0:
        return 1.0
    if p >= 1:
        return float(k >= n)
    base = math.lgamma(n + 1)
    return math.fsum(math.exp(base - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * math.log(p) + (n - j) * math.log1p(-p)) for j in range(k + 1))
