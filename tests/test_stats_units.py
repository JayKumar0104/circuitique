"""Tolerance section, sampler and exact interval, analysis functions. No simulator needed."""
from fractions import Fraction
import itertools
import math
from statistics import NormalDist

import pytest

from circuitique.model import LoadError
from circuitique.verify.model import Requirement
from circuitique.verify.engines.statistics import StatisticsEngine
from circuitique.verify.project import Intent, Project
from circuitique.verify.stats import analysis as an
from circuitique.verify.stats import sampler as sm
from circuitique.verify.stats.evaluate import OK, UNKNOWN, VIOLATED, Point
from circuitique.verify.stats.faults import parse_fault, parse_faults
from circuitique.verify.stats.tolerances import Entry, Group, Varied, fraction, parse_tolerances
from test_stats_support import needs_sampler, stat_req

U = {"dist": "uniform", "tolerance": "1 %", "source": "s"}


@pytest.mark.parametrize("bad", [
    {"R*": {}}, {"R*": {**U, "x": "1"}}, {"R*": {**U, "dist": "gauss"}}, {"R*": {**U, "source": None}}, {"R*": {**U, "tolerance": "0.01"}},
    {"R*": {**U, "tolerance": "1"}}, {"R*": {**U, "tolerance": "0 %"}}, {"R*": {**U, "tolerance": "-1 %"}}, {"R*": {**U, "tolerance": "100 %"}},
    {"R*": {**U, "tolerance": "nan %"}}, {"R*": {**U, "from": "field"}}, {"R*": {"dist": "uniform", "source": "s"}},
    {"R*": {"dist": "uniform", "source": "s", "from": "guess"}}, {"R*": {**U, "sigma_at_limit": "3"}}, {"R*": {**U, "dist": "normal"}},
    {"R*": {**U, "dist": "normal", "sigma_at_limit": "0"}}, {"*": U}, {"": U}, {"R*": "1 %"}, {"correlation": {}},
    {"correlation": [{"parts": ["R1"], "coefficient": "0.5", "source": "s"}]}, {"correlation": [{"parts": ["R1", "R*"], "coefficient": "0.5", "source": "s"}]},
    {"correlation": [{"parts": ["R1", "R2"], "coefficient": "1", "source": "s"}]}, {"correlation": [{"parts": ["R1", "R2", "R3"], "coefficient": "-0.5", "source": "s"}]},
    {"correlation": [{"parts": ["R1", "R2"], "coefficient": "0.5"}]},
    {"correlation": [{"parts": ["R1", "R2"], "coefficient": "0.5", "source": "s"}, {"parts": ["R2", "R3"], "coefficient": "0.5", "source": "s"}]},
])
def test_tolerance_section_is_strict(bad):
    with pytest.raises(LoadError):
        parse_tolerances(bad)


def test_tolerance_section():
    t = parse_tolerances({"R*": U, "C1": {"dist": "normal", "from": "field", "sigma_at_limit": "3", "source": "s"},
                          "correlation": [{"parts": ["R1", "R2"], "coefficient": "0.9", "source": "s"}]})
    assert t.entries["R*"].tolerance == 0.01 and t.entries["C1"].tolerance is None and t.entries["C1"].field == "Tolerance"
    assert t.groups[0].coefficient == 0.9 and fraction("10%", "x") == 0.1


@pytest.mark.parametrize("bad", [
    {}, {"open": "R1"}, {"open": "net:X"}, {"open": "R1.1", "short": ["R1.1", "R1.2"]}, {"short": ["R1.1"]}, {"short": ["R1.1", "R1.1"]}, {"short": "R1"},
    {"open": "R1.1", "resistance": "1 ohm"}, {"short": ["R1.1", "R1.2"], "resistance": "0 ohm"}, {"open": "R1.1", "time": "0 s"},
    {"open": "R1.1", "until": "1 s"}, {"open": "R1.1", "time": "2 s", "until": "1 s"}, {"drift": {"part": "R1", "change": "0.2"}},
    {"drift": {"part": "R1", "change": "-100 %"}}, {"drift": {"part": "R1", "change": "0 %"}}, {"drift": {"part": "R1"}},
    {"drift": {"part": "R1", "change": "5 %"}, "time": "1 s"}, {"value": {"part": "R1", "value": "-1"}}, {"value": {"part": "R1", "value": "0"}},
    {"value": {"part": "R1", "value": "1 V"}}, {"stuck": {"source": "V1"}}, {"stuck": {"source": "V1", "at": "1 ohm"}}, {"open": "R1.1", "x": "1"},
])
def test_fault_definitions_are_strict(bad):
    with pytest.raises(LoadError):
        parse_fault("F", bad)


def test_fault_ids_are_identifiers():
    with pytest.raises(LoadError):
        parse_faults({"a b": {"open": "R1.1"}})
    f = parse_fault("F", {"short": ["R1.1", "net:X"], "time": "1 ms", "until": "2 ms", "resistance": "10 ohm"})
    assert (f.time, f.until, f.resistance) == (1e-3, 2e-3, 10.0)
    assert parse_fault("F", {"value": {"part": "R1", "value": "100 kohm"}}).unit == "ohm" and parse_fault("F", {"value": {"part": "R1", "value": "100k"}}).unit == ""


OPS = {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}}
GOOD = {"stat.violation_rate": {"of": "V1", "samples": "100", "seed": "1", "max_rate": "5 %", "confidence": "95 %"}, "stat.corners": {"of": "V1"},
        "fault.response": {"of": ["V1"], "faults": ["F"], "expect": "detected"}, "fault.coverage": {"of": ["V1"]}}


def problems(req, tolerances={"R*": U}, options=None):
    v = Requirement("V1", "sim.voltage", "", "", "op", {"at": "J1.2", "min": "1 V"})
    intent = Intent(scenarios=OPS, requirements=[v, req], tolerances=tolerances, faults={"F": {"open": "R1.1"}, "T": {"open": "R1.1", "time": "1 ms"}})
    return StatisticsEngine().validate(Project("t", "/x", "/x/p.yaml", "/x/i.yaml", {}, intent, {"statistics": options or {}}))


@pytest.mark.parametrize("kind", GOOD)
def test_parameters_accepted(kind):
    assert problems(stat_req(kind, **GOOD[kind])) == []


@pytest.mark.parametrize("kind,change", [
    *[("stat.violation_rate", c) for c in ({"of": "S"}, {"of": "nope"}, {"of": ["V1"]}, {"samples": "9"}, {"samples": "2001"}, {"samples": "1e2"}, {"samples": "10.5"},
      {"seed": "-1"}, {"seed": None}, {"max_rate": "0 %"}, {"max_rate": "0.05"}, {"max_rate": "100 %"}, {"confidence": "95"}, {"confidence": "40 %"},
      {"confidence": "100 %"}, {"tolerances": ["C*"]}, {"tolerances": []}, {"require": "R1"}, {"extra": "1"})],
    *[("stat.corners", c) for c in ({"of": None}, {"parts": "R1"}, {"samples": "10"})],
    *[("fault.response", c) for c in ({"faults": ["nope"]}, {"faults": []}, {"expect": "maybe"}, {"of": "V1"}, {"of": []}, {"by": "some"}, {"faults": ["T"]},
      {"expect": "tolerated", "by": "any"})],
    *[("fault.coverage", c) for c in ({"kinds": ["melt"]}, {"drift": "100 %"}, {"drift": "0.5"}, {"min_detected": "R1:open"}, {"of": ["S"]})],
])
def test_parameters_refused(kind, change):
    assert len(problems(stat_req(kind, **{**GOOD[kind], **change}))) == 1


def test_a_scenario_or_missing_tolerances_or_bad_options_are_refused():
    r = stat_req("stat.corners", of="V1")
    r.scenario = "op"
    assert problems(r)
    assert problems(stat_req("stat.corners", of="V1"), tolerances={})
    assert problems(stat_req("stat.corners", of="V1"), options={"workers": "0"}) and problems(stat_req("stat.corners", of="V1"), options={"speed": "1"})


# ---- sampler

def varied(ref, dist="uniform", tol=0.01, nominal=1e4, k=3.0):
    return Varied(ref, nominal, tol, Entry(ref, dist, tol, "Tolerance", None if dist == "uniform" else k, "s"))


def moments(xs):
    m = sum(xs) / len(xs)
    return m, math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


@needs_sampler
@pytest.mark.parametrize("dist,k", [("uniform", 0), ("normal", 3), ("truncated_normal", 2)])
def test_distribution_of_the_draws(dist, k):
    s = sm.Sampler([varied("R1", dist, 0.05, k=k)], [])
    n = 8000
    z = [(s.draw(7, i)["R1"] / 1e4 - 1) / 0.05 for i in range(n)]
    nd = NormalDist()
    if dist == "uniform":
        var, cdf = 1 / 3, lambda x: (x + 1) / 2
    elif dist == "normal":
        var, cdf = 1 / 9, lambda x: nd.cdf(3 * x)
    else:
        mass = 2 * nd.cdf(2) - 1
        density = math.exp(-2) / math.sqrt(2 * math.pi)
        var, cdf = (1 - 4 * density / mass) / 4, lambda x: (nd.cdf(2 * x) - nd.cdf(-2)) / mass
    m, sd = moments(z)
    assert abs(m) < 4 * math.sqrt(var / n) and abs(sd / math.sqrt(var) - 1) < 4 / math.sqrt(2 * n)
    assert math.isclose(varied("R1", dist, 0.05, k=k).sigma, 0.05 * math.sqrt(var), rel_tol=1e-9)
    for x in (-0.7, -0.2, 0.3, 0.6):
        p = cdf(x)
        assert abs(sum(v <= x for v in z) / n - p) < 4 * math.sqrt(p * (1 - p) / n)
    if dist != "normal":
        assert max(map(abs, z)) <= 1 + 1e-9
    else:
        assert max(map(abs, z)) > 1            # 'normal' is not truncated: a limit is exceeded at times


@needs_sampler
def test_correlated_draws():
    s = sm.Sampler([varied(f"R{i}", "normal") for i in (1, 2, 3)], [Group(["R1", "R3"], 0.9, "s")])
    n = 6000
    d = [s.draw(3, i) for i in range(n)]

    def rho(a, b):
        ma, sa = moments([x[a] for x in d])
        mb, sb = moments([x[b] for x in d])
        return sum((x[a] - ma) * (x[b] - mb) for x in d) / (n - 1) / sa / sb
    assert abs(rho("R1", "R3") - 0.9) < 4 * (1 - 0.81) / math.sqrt(n) and abs(rho("R1", "R2")) < 4 / math.sqrt(n)


@needs_sampler
def test_draws_depend_on_seed_and_index_only():
    s = sm.Sampler([varied("R1"), varied("R2")], [])
    a = [s.draw(1, i) for i in range(20)]
    assert [s.draw(1, i) for i in reversed(range(20))][::-1] == a and [s.draw(2, i) for i in range(20)] != a
    assert len({x["R1"] for x in a}) == 20


@needs_sampler
@pytest.mark.parametrize("ret", [{("R1", "value"): float("nan")}, {("R1", "value"): 1e4 * 1.02}, {("R2", "value"): 1e4}, {}])
def test_a_draw_outside_its_distribution_is_refused(ret, monkeypatch):
    s = sm.Sampler([varied("R1")], [])

    class D:
        values = ret
    monkeypatch.setattr(s, "_set", type("S", (), {"sample": staticmethod(lambda *a: D)}))
    with pytest.raises(sm.SamplerError):
        s.draw(1, 0)


def exact_tail(k, n, p: Fraction):
    return sum(math.comb(n, j) * p ** j * (1 - p) ** (n - j) for j in range(k + 1))


@needs_sampler
@pytest.mark.parametrize("k,n,c", [(0, 10, 0.95), (1, 30, 0.95), (7, 50, 0.99), (50, 50, 0.9), (25, 60, 0.95), (3, 200, 0.999)])
def test_interval_against_exact_rational_tails(k, n, c):
    lo, hi = sm.Sampler([varied("R1")], []).interval(k, n, c)
    tail = (1 - c) / 2
    if k < n:
        assert abs(float(exact_tail(k, n, Fraction(hi))) / tail - 1) < 1e-8
    else:
        assert hi == 1
    if k > 0:
        assert abs((1 - float(exact_tail(k - 1, n, Fraction(lo)))) / tail - 1) < 1e-8
    else:
        assert lo == 0
    if k == 0:
        assert math.isclose(hi, 1 - tail ** (1 / n), rel_tol=1e-9)


@needs_sampler
@pytest.mark.parametrize("wrong", [(0.0, 0.0), (0.1, 0.11), (0.0, 1.0), (0.0, 0.05)])
def test_a_wrong_interval_is_refused(wrong, monkeypatch):
    s = sm.Sampler([varied("R1")], [])
    monkeypatch.setattr(s, "_interval", lambda *a: wrong)
    with pytest.raises(sm.SamplerError):
        s.interval(10, 100, 0.95)


def test_sampler_missing_or_not_qualified(monkeypatch):
    monkeypatch.setattr(sm, "versions", lambda: {"spicefault": None, "numpy": None})
    assert "not installed" in sm.missing()
    monkeypatch.setattr(sm, "versions", lambda: {"spicefault": "9.9", "numpy": None})
    assert "9.9" in sm.missing()
    with pytest.raises(sm.SamplerError):
        sm.Sampler([varied("R1")], [])


# ---- analysis

def P(v, state=OK, unc=0.0):
    return Point(state, "", v, v, None, unc)


def test_monotonicity():
    v = [varied("R1")]

    def mono(ys, unc=0.0):
        return an.monotonicity({"R1": {f: P(y, unc=unc) for f, y in zip(an.AXIS, ys)}}, P(ys[2], unc=unc), v)
    assert mono([1, 2, 3, 4, 5])["not_monotonic"] == [] and mono([5, 4, 3, 2, 1])["not_monotonic"] == [] and mono([1, 1, 1, 1, 1])["not_monotonic"] == []
    assert mono([1, 2, 3, 2, 1])["not_monotonic"] == ["R1"] and mono([1, 2, 1.5, 3, 4])["not_monotonic"] == ["R1"]
    assert mono([1, 2, 1.99, 3, 4], unc=0.1)["not_monotonic"] == []          # within the numerical uncertainty
    got = an.monotonicity({"R1": {-1.0: P(1), 1.0: P(2)}}, P(1.5), v)
    assert got["unknown"] == ["R1"] and got["not_monotonic"] == []
    assert an.monotonicity({"R1": {f: P(1, UNKNOWN) for f in an.AXIS}}, P(1), v)["unknown"] == ["R1"]


def test_sensitivity_of_a_product():
    # y = a^2 b: exponents 2 and 1
    v = [varied("R1", tol=1e-3), varied("R2", tol=1e-3)]
    f = lambda a, b: 5 * (1 + a) ** 2 * (1 + b)
    axes = {"R1": {s: P(f(s * 1e-3, 0)) for s in (-1.0, 1.0)}, "R2": {s: P(f(0, s * 1e-3)) for s in (-1.0, 1.0)}}
    got = an.sensitivity(axes, P(5.0), v, False, None)
    assert [r["part"] for r in got["parts"]] == ["R1", "R2"]
    assert math.isclose(got["parts"][0]["normalised"], 2, rel_tol=1e-9) and math.isclose(got["parts"][1]["normalised"], 1, rel_tol=1e-9)
    assert math.isclose(got["variance_shares"]["R1"], 4 / 5, rel_tol=1e-9)
    assert math.isclose(got["linear_sigma"], 5 * 1e-3 / math.sqrt(3) * math.sqrt(5), rel_tol=1e-9)
    refused = an.sensitivity(axes, P(5.0), v, True, None)
    assert refused["variance_shares"].startswith("refused") and "correlated" in refused["variance_shares"] and "linear_sigma" not in refused


def test_sampled_statistics_count_what_has_no_number():
    pts = [P(1.0), P(2.0), P(3.0), P(9.0, UNKNOWN), Point(VIOLATED, "never settles"), None]
    got = an.sampled(pts, (0.0, 4.0))
    assert got["value"]["n"] == 3 and got["value"]["max"] == 3.0 and got["without_a_number"] == 1 and "not worst case" in got["note"]
    assert math.isclose(got["value"]["margin_sigma"], 2.0)            # mean 2, std 1, limits 0 and 4


def brute_auc(a, b):
    return sum((x > y) + 0.5 * (x == y) for x, y in itertools.product(a, b)) / len(a) / len(b)


@needs_sampler
def test_attribution():
    v = [varied("R1"), varied("R2")]
    s = sm.Sampler(v, [])
    draws = [s.draw(5, i) for i in range(60)]
    pts = [P(0, VIOLATED if d["R1"] > 1.005e4 else OK) for d in draws]
    got = an.attribution(draws, pts, v, [Group(["R1", "R2"], 0.5, "s")], s)
    assert got["label"] == "association" and got["parts"][0]["part"] == "R1" and got["parts"][0]["probability_higher_in_violations"] == 1.0
    bad = [d["R2"] for d, p in zip(draws, pts) if p.state == VIOLATED]
    good = [d["R2"] for d, p in zip(draws, pts) if p.state == OK]
    assert math.isclose(got["parts"][1]["probability_higher_in_violations"], brute_auc(bad, good)) and got["parts"][1]["correlated_with"] == ["R1"]
    few = an.attribution(draws, [P(0)] * 60, v, [], s)
    assert few["parts"] == [] and "at least" in few["note"]


def test_the_step_guard():
    from circuitique.verify.stats.faults import converged

    def pt(v, margin, state=OK):
        return Point(state, "", v, v, margin, 0.0)
    fine = pt(1.001, 0.5)
    assert converged(pt(1.0, 0.501), fine) is fine
    assert converged(pt(1.1, 0.4), fine).state == UNKNOWN                      # the value still moves by 10 %
    assert converged(pt(1.0, 0.0011, VIOLATED), fine).state == UNKNOWN         # opposite answers
    assert converged(pt(1.0, 0.0021), pt(1.001, 0.0011)).state == UNKNOWN      # the limit is as close as the error
    assert converged(Point(OK, "", None, None), fine).state == UNKNOWN         # only one of the two has a number
    assert converged(pt(1.0, 0.5, UNKNOWN), fine).state == UNKNOWN and converged(fine, Point("unsimulatable", "x")).state == "unsimulatable"


@needs_sampler
@pytest.mark.parametrize("k,lo,hi", [(0, 0.01, 1 - 0.025 ** 0.01), (0, -0.1, 1 - 0.025 ** 0.01), (100, 0.025 ** 0.01, 1.1), (100, 0.025 ** 0.01, 0.99)])
def test_the_closed_end_of_an_interval_is_checked_too(k, lo, hi, monkeypatch):
    s = sm.Sampler([varied("R1")], [])
    monkeypatch.setattr(s, "_interval", lambda *a: (lo, hi))
    with pytest.raises(sm.SamplerError):
        s.interval(k, 100, 0.95)


def test_levels_and_windows():
    from circuitique.verify.spice.scenario import parse_scenario
    from circuitique.verify.stats.faults import levels, window
    src = lambda **kw: {"kind": "V", "plus": "J1.1", "minus": "J1.3", **kw}
    sc = lambda *sources, **an: parse_scenario("s", {"ground": "J1.3", "sources": {f"V{i}": s for i, s in enumerate(sources)}, "analysis": an or {"type": "op"}})
    pulse = {"initial": "-2 V", "pulsed": "7 V", "delay": "0", "rise": "1 us", "fall": "1 us", "width": "1 ms"}
    assert levels(sc(src(dc="5 V"))) == (0, 5, 2.5) and levels(sc(src(dc="5 V"), src(pulse=pulse))) == (-2, 7, 2.5)
    assert levels(sc({**src(dc="5 V"), "plus": "J1.3", "minus": "J1.1"})) == (-5, 0, -2.5) and levels(sc(src(sine={"offset": "1 V", "amplitude": "3 V", "frequency": "1 kHz"}))) == (-2, 4, 1)
    assert levels(sc({**src(dc="1 A"), "kind": "I"})) == (0, 1, 0.5) and levels(sc(src(pwl=[["0 s", "1 V"], ["1 s", "9 V"]]))) == (0, 9, 4.5)
    assert levels(sc(src(dc="1 V"), type="dc", source="V0", start="-3 V", stop="6 V", step="1 V")) == (-3, 6, 1.5)
    tr = sc(src(dc="5 V"), type="tran", stop="1 ms", max_step="1 us")
    w = lambda **p: window(Requirement("V1", "sim.x", "", "", "s", p), tr)
    assert w(time="2 us") == (2e-6, 2e-6) and w(**{"from": "1 us", "to": "3 us"}) == (1e-6, 3e-6) and w(after="4 us") == (4e-6, 1e-3) and w(until="4 us") == (0.0, 4e-6)
