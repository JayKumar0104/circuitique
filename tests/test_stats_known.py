"""Tolerances, corners and faults against closed forms computed here."""
import math
from statistics import NormalDist

import pytest

from circuitique.verify.engines.statistics import StatisticsEngine
from circuitique.verify.model import Status, Validity, Verdict
from circuitique.verify.stats import evaluate as ev
from circuitique.verify.stats import sampler as sm
from test_stats_support import UNIFORM, V, analysis, bench, needs_ngspice, needs_sampler, one, rate, run, stat_req
from test_spice_support import C, J, R, ac, op, step

pytestmark = needs_ngspice
PASS, FAIL, NV, IND = Verdict.PASS, Verdict.FAIL, Verdict.NOT_VERIFIED, Verdict.INDETERMINATE
RC_PARTS = {"J1": J(), "R1": R("10k"), "C1": C("10nF")}
RC_NETS = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]}
RC_TOL = {"R*": {"dist": "uniform", "tolerance": "1 %", "source": "s"}, "C*": {"dist": "uniform", "tolerance": "10 %", "source": "s"}}
CUTOFF = {"id": "F1", "kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "10 Hz", "direction": "low_pass", "min": "1400 Hz", "max": "1800 Hz"}


def quad(f, a, b, n=400):
    """Composite Simpson rule."""
    h = (b - a) / n
    return h / 3 * sum((1 if i in (0, n) else 4 if i % 2 else 2) * f(a + i * h) for i in range(n + 1))


def uniform_divider(t):
    f = lambda k: quad(lambda x: quad(lambda y: (5 * y / (x + y)) ** k, 1 - t, 1 + t, 40), 1 - t, 1 + t, 40) / (2 * t) ** 2
    return f(1), math.sqrt(f(2) - f(1) ** 2)


def uniform_exceeds(t, limit):
    """P(5 R2 / (R1 + R2) > limit): R2 > k R1."""
    k = limit / (5 - limit)
    return quad(lambda x: min(1, max(0, (1 + t - k * x) / (2 * t))), 1 - t, 1 + t, 20000) / (2 * t)


def within(x, p, n, z=4):
    return abs(x / n - p) <= z * math.sqrt(p * (1 - p) / n)


# ---- stat.violation_rate

@needs_sampler
def test_uniform_divider(tmp_path):
    n = 400
    r = one(bench(tmp_path, [V(hi="2.51 V")], [rate(samples=str(n), max_rate="40 %")]))
    a = analysis(r)
    mean, std = uniform_divider(0.01)
    p = uniform_exceeds(0.01, 2.51)
    s = a["sampled"]["value"]
    assert a["counts"] == {"violated": a["counts"]["violated"], "ok": n - a["counts"]["violated"], "unknown": 0, "not_run": 0}
    assert within(a["counts"]["violated"], p, n) and abs(s["mean"] - mean) < 4 * std / math.sqrt(n) and abs(s["std"] / std - 1) < 4 / math.sqrt(2 * n)
    assert 5 * 0.99 / 2 <= s["min"] < s["max"] <= 5 * 1.01 / 2 and "not worst case" in a["sampled"]["note"]
    assert r.verdict is PASS and r.status is Status.COMPLETED and r.validity is Validity.VALID
    # attribution: R1 low and R2 high go with the violations; the two contribute equally
    rows = {x["part"]: x["probability_higher_in_violations"] for x in a["attribution"]["parts"]}
    assert rows["R1"] < 0.3 and rows["R2"] > 0.7
    sens = {x["part"]: x["normalised"] for x in a["sensitivity"]["parts"]}
    assert abs(sens["R1"] + 0.5) < 1e-3 and abs(sens["R2"] - 0.5) < 1e-3 and abs(a["sensitivity"]["linear_sigma"] / std - 1) < 1e-3
    assert r.scope["inputs"] == ["netlist"] and "netlist" == r.scope["inputs"][0] and a["comparison"]["V1"]["sampled"]["n"] == n


@needs_sampler
def test_the_simulated_values_are_the_drawn_values(tmp_path):
    """Every sampled value is recomputed from its draw by hand."""
    b = bench(tmp_path, [V("1 V", "4 V")], [])
    from circuitique.verify.engines.base import Context
    from circuitique.verify.spice.simulate import find
    from circuitique.verify.stats.tolerances import parse_tolerances, resolve
    bn = ev.Bench(Context(b.project, design=b.design, workdir=str(tmp_path), timeout=120), find(), set(), [], 2, 600)
    t = b.project.intent.requirements[0]
    got = resolve(bn.deck("op", [t]), b.design, parse_tolerances(UNIFORM))
    s = sm.Sampler(got.varied, got.groups)
    for i in range(15):
        d = s.draw(11, i)
        p = bn.evaluate(bn.deck("op", [t], d), [t])["V1"]
        assert p.state == "ok" and abs(p.low - 5 * d["R2"] / (d["R1"] + d["R2"])) < 1e-9


@needs_sampler
def test_normal_divider(tmp_path):
    n, s = 300, 0.02 / 3
    b = bench(tmp_path, [V(hi="2.52 V")], [rate(samples=str(n), max_rate="1 %")],
              tolerances={"R*": {"dist": "normal", "tolerance": "2 %", "sigma_at_limit": "3", "source": "s"}})
    r = one(b)
    k = 2.52 / 2.48                                  # violation: R2 > k R1; R2 - k R1 is normal
    p = 1 - NormalDist().cdf((k - 1) / (s * math.sqrt(1 + k * k)))
    a = analysis(r)
    assert within(a["counts"]["violated"], p, n) and r.verdict is FAIL and a["interval"]["lower"] > 0.01
    assert abs(a["sampled"]["value"]["std"] / (2.5 * s * math.sqrt(2) / 2) - 1) < 4 / math.sqrt(2 * n)


@needs_sampler
def test_correlated_resistors_cancel(tmp_path):
    tol = {"R*": {"dist": "normal", "tolerance": "3 %", "sigma_at_limit": "3", "source": "s"},
           "correlation": [{"parts": ["R1", "R2"], "coefficient": "0.9999", "source": "one thin film array"}]}
    r = one(bench(tmp_path, [V("2.499 V", "2.501 V")], [rate(samples="150", max_rate="5 %")], tolerances=tol))
    a = analysis(r)
    # first order: dv = (V / 4) (dR2 / R2 - dR1 / R1)
    std = 5 / 4 * 0.01 * math.sqrt(2 * (1 - 0.9999))
    assert r.verdict is PASS and abs(a["sampled"]["value"]["std"] / std - 1) < 4 / math.sqrt(300)
    assert a["sensitivity"]["variance_shares"].startswith("refused") and a["correlation"][0]["coefficient"] == 0.9999
    # the same parts, independent: the limit is violated most of the time
    (tmp_path / "i").mkdir()
    del tol["correlation"]
    assert one(bench(tmp_path / "i", [V("2.499 V", "2.501 V")], [rate(samples="60")], tolerances=tol)).verdict is FAIL


@needs_sampler
def test_rc_cutoff_distribution(tmp_path):
    n = 120
    r = one(bench(tmp_path, [{**CUTOFF, "min": "1500 Hz"}], [rate(of="F1", samples=str(n), max_rate="10 %")], parts=RC_PARTS, nets=RC_NETS, scenarios=ac(), tolerances=RC_TOL))
    f0 = 1 / (2 * math.pi * 1e-4)
    p = quad(lambda x: min(1, max(0, (1.1 - f0 / 1500 / x) / 0.2)), 0.99, 1.01, 2000) / 0.02
    a = analysis(r)
    assert within(a["counts"]["violated"], p, n) and a["counts"]["unknown"] == 0
    s = a["sampled"]["value"]
    assert f0 / (1.01 * 1.1) * 0.999 < s["min"] < f0 / 1.05 and f0 * 1.05 < s["max"] < f0 / (0.99 * 0.9) * 1.001
    assert r.verdict is FAIL and a["attribution"]["parts"][0]["part"] == "C1" and a["attribution"]["parts"][0]["probability_higher_in_violations"] > 0.95


@needs_sampler
def test_too_few_samples_do_not_decide(tmp_path):
    r = one(bench(tmp_path, [V("2 V", "3 V")], [rate(samples="30", max_rate="5 %")]))
    need = math.ceil(math.log(0.025) / math.log(0.95))
    assert r.verdict is IND and "30 samples cannot decide" in r.reason and f"{need} samples" in r.reason
    assert abs(analysis(r)["interval"]["upper"] - (1 - 0.025 ** (1 / 30))) < 1e-9


@needs_sampler
def test_same_seed_same_result_for_any_number_of_workers(tmp_path):
    def go(name, seed, workers):
        (tmp_path / name).mkdir()
        a = analysis(one(bench(tmp_path / name, [V(hi="2.51 V")], [rate(samples="40", seed=seed, max_rate="50 %")], options={"workers": workers})))
        return a["draws_sha256"], a["counts"], a["sampled"], a["interval"], a["attribution"]
    one_ = go("a", "5", 1)
    assert go("b", "5", 4) == one_ and go("c", "5", 1) == one_
    other = go("d", "6", 2)
    assert other[0] != one_[0] and other[2] != one_[2]


@needs_sampler
def test_requirements_with_the_same_sampling_share_the_simulations(tmp_path):
    two = [V(hi="2.51 V"), {"id": "V2", "kind": "sim.voltage", "at": "J1.2", "min": "2.49 V"}]
    by = run(bench(tmp_path, two, [rate(samples="40", max_rate="60 %"), rate(of="V2", samples="40", max_rate="60 %", rid="S2")]))
    a, b = analysis(by["S"]), analysis(by["S2"])
    assert a["draws_sha256"] == b["draws_sha256"] and a["sampled"]["histogram"] == b["sampled"]["histogram"]
    assert a["simulated_variants"] >= 45 and b["simulated_variants"] < 10


# ---- where the tolerance comes from

def field(t):
    return {"fields": {"Tolerance": t}}


@needs_sampler
def test_tolerance_from_the_field_of_the_actual_part(tmp_path):
    tol = {"R*": {"dist": "uniform", "from": "field", "source": "BOM field"}}
    b = bench(tmp_path, [V(hi="2.51 V")], [rate(samples="20", max_rate="90 %")], tolerances=tol, parts={"J1": J(), "R1": R("10k", **field("5%")), "R2": R("10k", **field("1 %"))})
    got = {x["part"]: (x["tolerance"], x["from"]) for x in analysis(one(b))["distributions"]}
    assert got == {"R1": (0.05, "field of the actual part"), "R2": (0.01, "field of the actual part")}


@needs_sampler
@pytest.mark.parametrize("f1", [{}, field("5"), field("loose"), field("0%")])
def test_missing_or_unreadable_field(tmp_path, f1):
    tol = {"R*": {"dist": "uniform", "from": "field", "source": "BOM field"}}
    r = one(bench(tmp_path, [V(hi="2.51 V")], [rate(samples="20")], tolerances=tol, parts={"J1": J(), "R1": R("10k", **f1), "R2": R("10k", **field("1%"))}))
    assert r.verdict is NV and r.validity is Validity.UNBOUND and "R1" in r.reason


@pytest.mark.parametrize("kind", ["stat.violation_rate", "stat.corners"])
def test_an_actual_part_with_a_wider_field_is_not_the_stated_part(tmp_path, kind):
    if kind == "stat.violation_rate" and sm.missing():
        pytest.skip("spicefault is not installed")
    q = rate(samples="20") if "rate" in kind else stat_req(kind, of="V1")
    r = one(bench(tmp_path, [V(hi="2.6 V")], [q], parts={"J1": J(), "R1": R("10k", **field("5%")), "R2": R("10k")}))
    assert r.verdict is NV and r.validity is Validity.UNBOUND and "5 %" in r.reason


def test_undeclared_parts_are_held_and_required_ones_are_refused(tmp_path):
    tol = {"R1": UNIFORM["R*"]}
    b = bench(tmp_path, [V("2 V", "3 V")], [stat_req("stat.corners", of="V1"), stat_req("stat.corners", "S2", of="V1", require=["R*"]),
                                             stat_req("stat.corners", "S3", of="V1", require=["C*"]), stat_req("stat.corners", "S4", of="V1", parts=["R2"])], tolerances=tol)
    by = run(b)
    assert by["S"].verdict is PASS and any("held at nominal: R2" in c for c in by["S"].caveats) and by["S"].scope["parts_varied"] == ["R1"]
    assert by["S2"].verdict is NV and "R2" in by["S2"].reason and by["S3"].verdict is NV and by["S4"].verdict is NV


def test_ambiguous_tolerance_entries(tmp_path):
    tol = {"R*": UNIFORM["R*"], "R[12]": UNIFORM["R*"]}
    assert one(bench(tmp_path, [V("2 V", "3 V")], [stat_req("stat.corners", of="V1")], tolerances=tol)).verdict is NV


def test_without_the_sampler_only_sampling_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(sm, "versions", lambda: {"spicefault": None, "numpy": None})
    by = run(bench(tmp_path, [V("2.4 V", "2.6 V")], [rate(), stat_req("stat.corners", "C", of="V1"),
                                                      stat_req("fault.response", "F", of=["V1"], faults=["f"], expect="detected")], faults={"f": {"open": "R1.1"}}))
    assert by["S"].verdict is NV and by["S"].status is Status.UNAVAILABLE and by["C"].verdict is PASS and by["F"].verdict is PASS
    assert "unavailable" in StatisticsEngine().probe().detail


# ---- stat.corners

def test_divider_corners_are_the_analytic_extremes(tmp_path):
    by = run(bench(tmp_path, [V("2.47 V", "2.53 V"), V("2.48 V", "2.53 V") | {"id": "V2"}], [stat_req("stat.corners", of="V1"), stat_req("stat.corners", "T", of="V2")]))
    a = analysis(by["S"])
    assert by["S"].verdict is PASS and abs(a["lowest"]["value"] - 5 * 0.99 / 2) < 1e-9 and abs(a["highest"]["value"] - 5 * 1.01 / 2) < 1e-9
    assert a["lowest"]["corner"] == {"R1": "+", "R2": "-"} and a["monotonicity"]["not_monotonic"] == []
    assert any("not guaranteed" in c for c in by["S"].caveats)
    assert by["T"].verdict is FAIL and analysis(by["T"])["violating"] == [{"R1": "+", "R2": "-"}]


def test_rc_cutoff_corners(tmp_path):
    r = one(bench(tmp_path, [CUTOFF], [stat_req("stat.corners", of="F1")], parts=RC_PARTS, nets=RC_NETS, scenarios=ac(), tolerances=RC_TOL))
    a = analysis(r)
    f0 = 1 / (2 * math.pi * 1e-4)
    # the reference level is the response at 10 Hz, which is (1 + (10/f0)^2) below 1: a relative correction of 4e-5 in f
    assert r.verdict is PASS and abs(a["lowest"]["value"] / (f0 / 1.111) - 1) < 5e-4 and abs(a["highest"]["value"] / (f0 / 0.891) - 1) < 5e-4


POWER = {"id": "P", "kind": "sim.power", "part": "R2"}


def load_power(r2, r1=1.2e4):
    return 25 * r2 / (r1 + r2) ** 2


@pytest.mark.parametrize("limit,verdict", [("0.53 mW", IND), ("0.515 mW", FAIL)])
def test_a_maximum_between_the_corners(tmp_path, limit, verdict):
    """The power in a load peaks at R2 = R1, inside the tolerance range of R2: no corner shows it."""
    b = bench(tmp_path, [{**POWER, "max": limit}], [stat_req("stat.corners", of="P")], parts={"J1": J(), "R1": R("12k"), "R2": R("10k")},
              tolerances={"R2": {"dist": "uniform", "tolerance": "40 %", "source": "s"}})
    r = one(b)
    a = analysis(r)
    assert a["monotonicity"]["not_monotonic"] == ["R2"] and r.verdict is verdict
    assert abs(a["highest"]["value"] - max(load_power(6e3), load_power(1.4e4))) < 1e-9 and a["highest"]["value"] < load_power(1.2e4)
    assert ("not monotonic" if verdict is IND else "") in r.reason


def test_more_parts_than_corners_allow(tmp_path):
    parts = {"J1": J(), **{f"R{i}": R("10k") for i in range(1, 11)}}
    nets = {"/IN": ["J1.1", *[f"R{i}.1" for i in range(1, 10)]], "/OUT": [*[f"R{i}.2" for i in range(1, 10)], "R10.1", "J1.2"], "GND": ["R10.2", "J1.3"]}
    by = run(bench(tmp_path, [V("1 V", "5 V")], [stat_req("stat.corners", of="V1"), stat_req("stat.corners", "T", of="V1", parts=["R1", "R10"])], parts=parts, nets=nets))
    assert by["S"].verdict is NV and "1024 corners" in by["S"].reason and by["T"].verdict is PASS and analysis(by["T"])["corners"] == 4


# ---- faults

DIVF = {"o1": {"open": "R1.2"}, "o2": {"open": "R2.1"}, "s1": {"short": ["R1.1", "R1.2"]}, "s2": {"short": ["J1.2", "J1.3"]},
        "d1": {"drift": {"part": "R1", "change": "+20 %"}}, "v1": {"value": {"part": "R1", "value": "100 kohm"}}, "k0": {"stuck": {"source": "VIN", "at": "3 V"}},
        "s10": {"short": ["R2.1", "R2.2"], "resistance": "10 kohm"}, "tiny": {"drift": {"part": "R1", "change": "0.1 %"}},
        "same": {"short": ["R1.2", "R2.1"]}, "none": {"open": "R9.1"}, "dnp": {"open": "R3.1"}, "conn": {"open": "J1.2"}, "ind": {"value": {"part": "R1", "value": "1 uF"}}}


def test_static_faults_against_closed_forms(tmp_path):
    names = ["o1", "o2", "s1", "s2", "d1", "v1", "k0", "s10"]
    r = one(bench(tmp_path, [V("2.45 V", "2.55 V")], [stat_req("fault.response", of=["V1"], faults=names, expect="detected")], faults=DIVF))
    m = analysis(r)["matrix"]
    par = lambda a, b: a * b / (a + b)
    want = {"o1": 5 * 1e4 / (2e4 + 1e9), "o2": 5 * (1e4 + 1e9) / (2e4 + 1e9), "s1": 5 * 1e4 / (1e4 + par(1e4, 0.01)), "s2": 5 * par(1e4, 0.01) / (1e4 + par(1e4, 0.01)),
            "d1": 5 / 2.2, "v1": 5 / 11, "k0": 1.5, "s10": 5 / 3}
    for f, v in want.items():
        assert m[f]["V1"]["class"] == "detected" and abs(m[f]["V1"]["value"][0] - v) < 1e-8 * max(1, abs(v)), f
    assert r.verdict is PASS


def one_fault(tmp_path, name, expect, sims=None, **kw):
    return one(bench(tmp_path, sims or [V("2.45 V", "2.55 V")], [stat_req("fault.response", of=[x["id"] for x in sims or [{"id": "V1"}]], faults=[name], expect=expect, **kw)],
                     faults=DIVF, parts={"J1": J(), "R1": R("10k"), "R2": R("10k"), "R3": R("1k", dnp=True), "R5": R("10k"), "R6": R("10k")},
                     nets={"/IN": ["J1.1", "R1.1", "R5.1"], "/OUT": ["R1.2", "R2.1", "J1.2", "R3.1"], "/W": ["R5.2", "R6.1"], "GND": ["R2.2", "J1.3", "R3.2", "R6.2"]}))


@pytest.mark.parametrize("name,expect,verdict", [
    ("tiny", "tolerated", PASS), ("tiny", "detected", FAIL), ("d1", "tolerated", FAIL), ("d1", "detected", PASS), ("same", "tolerated", NV), ("same", "detected", NV),
    ("none", "tolerated", NV), ("dnp", "tolerated", NV), ("dnp", "detected", NV), ("conn", "tolerated", NV), ("ind", "tolerated", NV)])
def test_response(tmp_path, name, expect, verdict):
    assert one_fault(tmp_path, name, expect).verdict is verdict


def test_all_or_any(tmp_path):
    sims = [V("2.45 V", "2.55 V"), {"id": "W", "kind": "sim.voltage", "at": "R6.1", "min": "2.4 V"}]       # a second divider, independent of the first
    for by, verdict in (("all", FAIL), ("any", PASS)):
        (tmp_path / by).mkdir()
        assert one_fault(tmp_path / by, "d1", "detected", sims, by=by).verdict is verdict
    (tmp_path / "none").mkdir()
    assert one_fault(tmp_path / "none", "tiny", "detected", sims, by="any").verdict is FAIL


def test_a_requirement_that_fails_without_a_fault_says_nothing(tmp_path):
    r = one_fault(tmp_path, "d1", "detected", [V("2.6 V", "2.7 V")])
    assert r.verdict is NV and "without a fault" in r.reason


def test_an_open_that_depends_on_the_assumed_resistance_is_not_an_answer(tmp_path):
    # the open pin feeds 1e10 ohm: with 1e9 in series most of the voltage arrives, with 1e12 hardly any
    b = bench(tmp_path, [V("4 V", "5.1 V")], [stat_req("fault.response", of=["V1"], faults=["o"], expect="tolerated"), stat_req("fault.response", "T", of=["V1"], faults=["o9"], expect="tolerated")],
              faults={"o": {"open": "R1.1"}, "o9": {"open": "R1.1", "resistance": "1e7 ohm"}}, parts={"J1": J(), "R1": R("1k"), "R2": R("10G")})
    by = run(b)
    assert by["S"].verdict is IND and "depends on the resistance" in analysis(by["S"])["matrix"]["o"]["V1"]["why"]
    assert by["T"].verdict is PASS and abs(analysis(by["T"])["matrix"]["o9"]["V1"]["value"][0] - 5 * 1e10 / (1e10 + 1e7 + 1e3)) < 1e-5


def test_an_open_changes_the_stress_at_the_part(tmp_path):
    rating = {"id": "RV", "kind": "rating.voltage", "part": "R2", "rating_from": "field", "derating": "100 %"}
    b = bench(tmp_path, [rating, {"id": "PW", "kind": "sim.power", "part": "R2", "max": "1 mW", "min": "0.1 mW"}],
              [stat_req("fault.response", of=["RV", "PW"], faults=["o2"], expect="tolerated")], faults=DIVF, parts={"J1": J(), "R1": R("10k"), "R2": R("10k", fields={"Voltage": "4V"})})
    m = analysis(one(b))["matrix"]["o2"]
    assert m["RV"]["value"][0] == pytest.approx(5 * 1e4 / (2e4 + 1e9), rel=1e-6)       # not the 5 V of the net it was cut from
    assert m["PW"]["class"] == "detected"


def test_unsimulatable_is_neither_detected_nor_tolerated(tmp_path):
    # a 1 A source into a resistor; with the resistor changed to 1e30 the answer is out of range and the run is refused
    sc = {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "I", "plus": "J1.2", "minus": "J1.3", "dc": "1 A"}}, "analysis": {"type": "op"}}}
    f = {"big": {"value": {"part": "R2", "value": "1e18 ohm"}}}
    for expect in ("detected", "tolerated"):
        (tmp_path / expect).mkdir()
        b = bench(tmp_path / expect, [V("0.5 V", "2 V", at="R2.1")], [stat_req("fault.response", of=["V1"], faults=["big"], expect=expect)], scenarios=sc, faults=f,
                  parts={"J1": J(), "R2": R("1")}, nets={"/OUT": ["R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]})
        r = one(b)
        cell = analysis(r)["matrix"]["big"]["V1"]
        assert cell["class"] in ("unsimulatable", "detected")
        if cell["class"] == "unsimulatable":
            assert r.verdict is IND


def test_coverage_keeps_the_classes_apart(tmp_path):
    sims = [V("2.45 V", "2.55 V"), {"id": "W", "kind": "sim.voltage", "at": "R6.1", "min": "2.4 V"}]       # a second divider, independent of the first
    parts = {"J1": J(), "R1": R("10k"), "R2": R("10k"), "R3": R("1k", dnp=True), "R4": R("1k"), "R5": R("10k"), "R6": R("10k")}
    nets = {"/IN": ["J1.1", "R1.1", "R4.1", "R5.1"], "/OUT": ["R1.2", "R2.1", "J1.2", "R3.1"], "/W": ["R5.2", "R6.1"], "GND": ["R2.2", "J1.3", "R3.2", "R4.2", "R6.2"]}
    qs = [stat_req("fault.coverage", of=["V1", "W"]), stat_req("fault.coverage", "T", of=["V1", "W"], kinds=["open"], min_detected=["R1.1:open", "R2.1:open"]),
          stat_req("fault.coverage", "U", of=["V1", "W"], kinds=["open"], min_detected=["R4.1:open"]),
          stat_req("fault.coverage", "X", of=["V1", "W"], kinds=["open"], min_detected=["R3.1:open"]),
          stat_req("fault.coverage", "Y", of=["V1", "W"], kinds=["open"], min_detected=["R7.1:open"]),
          stat_req("fault.coverage", "Z", of=["V1"], kinds=["open"], parts=["R7"])]
    by = run(bench(tmp_path, sims, qs, parts=parts, nets=nets))
    a = analysis(by["S"])
    cls = {f: c for c, fs in a["classes"].items() for f in fs}
    for f in ("R1.1:open", "R1.1-2:short", "R1:+50%", "R1:-50%", "R2.1:open", "R2.1-2:short", "R2:+50%", "R2:-50%", "VIN:stuck_0"):
        assert cls[f] == "detected", f
    assert cls["R4.1:open"] == "not_noticed" and cls["R4:+50%"] == "not_noticed"     # an ideal supply feeds it
    assert cls["R4.1-2:short"] == "indeterminate"           # and would feed a short as well, which says nothing
    assert cls["R3.1:open"] == cls["R3:+50%"] == "equivalent" and cls["R3.1-2:short"] == "detected"                          # bridging an empty footprint is a fault
    # W has a minimum only: it notices what lowers 2.5 V
    assert sorted(a["requirements"]["W"]["notices"]) == ["R5.1:open", "R5:+50%", "R6.1-2:short", "R6:-50%", "VIN:stuck_0"] and a["notice_nothing"] == []
    assert by["S"].verdict is Verdict.NOT_APPLICABLE and "not a probability" in a["note"]
    assert (by["T"].verdict, by["U"].verdict, by["X"].verdict, by["Y"].verdict, by["Z"].verdict) == (PASS, FAIL, NV, NV, NV)


# ---- faults in time

TAU_SHORT = 1e-8 * 1 / (1 / 1e4 + 1 / 1e3)


def switched(tmp_path, at, lo, hi, fault, max_step="2 us", stop="1 ms", expect="tolerated", kind="sim.tran_value"):
    sc = {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "10 V"}}, "analysis": {"type": "tran", "stop": stop, "max_step": max_step}}}
    b = bench(tmp_path, [{"id": "V1", "kind": kind, "at": "J1.2", "time": f"{at!r} s", "min": f"{lo!r} V", "max": f"{hi!r} V"}],
              [stat_req("fault.response", of=["V1"], faults=["f"], expect=expect)], faults={"f": fault}, parts=RC_PARTS, nets=RC_NETS, scenarios=sc)
    return one(b)


def test_a_short_in_time_discharges_with_the_faulted_time_constant(tmp_path):
    vf = 10 * 1e3 / 11e3
    for i, t in enumerate((2.05e-4, 2.2e-4, 5e-4)):
        want = vf + (10 - vf) * math.exp(-(t - 2e-4) / TAU_SHORT)
        (tmp_path / str(i)).mkdir()
        r = switched(tmp_path / str(i), t, -1.0, 11.0, {"short": ["J1.2", "J1.3"], "resistance": "1 kohm", "time": "200 us"}, max_step="0.5 us")
        got = analysis(r)["matrix"]["f"]["V1"]["value"][0]
        assert r.verdict is PASS and abs(got / want - 1) < 1.5e-3, (t, got, want)


def test_a_fault_that_goes_away_again(tmp_path):
    vf = 10 * 1e3 / 11e3
    v1 = vf + (10 - vf) * math.exp(-1e-4 / TAU_SHORT)
    want = 10 + (v1 - 10) * math.exp(-1e-4 / 1e-4)
    f = {"short": ["J1.2", "J1.3"], "resistance": "1 kohm", "time": "200 us", "until": "300 us"}
    r = switched(tmp_path, 4e-4, 9.0, 11.0, f, max_step="0.5 us", expect="detected")
    cell = analysis(r)["matrix"]["f"]["V1"]
    assert r.verdict is PASS and cell["class"] == "detected" and abs(cell["value"][0] / want - 1) < 1.5e-3


def test_an_open_in_time_holds_the_capacitor(tmp_path):
    sc = {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pulse": {"initial": "0 V", "pulsed": "10 V", "delay": "1 us", "rise": "1 ns", "fall": "1 ns", "width": "1 s"}}},
                 "analysis": {"type": "tran", "stop": "500 us", "max_step": "0.5 us"}}}
    b = bench(tmp_path, [{"id": "V1", "kind": "sim.tran_value", "at": "J1.2", "time": "400 us", "min": "9 V"}], [stat_req("fault.response", of=["V1"], faults=["f"], expect="detected")],
              faults={"f": {"open": "R1.2", "time": "101 us"}}, parts=RC_PARTS, nets=RC_NETS, scenarios=sc)
    r = one(b)
    got = analysis(r)["matrix"]["f"]["V1"]["value"][0]
    v0 = 10 * (1 - math.exp(-1e-4 / 1e-4))          # reached at 101 us; then charged through 1e9 ohm only (tau 10 s)
    want = 10 - (10 - v0) * math.exp(-2.99e-4 / 10)
    assert r.verdict is PASS and abs(got / want - 1) < 1.5e-3


def test_the_step_guard_refuses_what_the_step_cannot_resolve(tmp_path):
    # 10 ohm short: tau 0.1 us, step 5 us. Within a few time constants the result is either right or refused, never wrong.
    f = {"short": ["J1.2", "J1.3"], "resistance": "10 ohm", "time": "200 us"}
    tau, vf = 1e-8 / (1 / 1e4 + 1 / 10), 10 * 10 / 10010
    refused = 0
    for i, m in enumerate((0.3, 0.7, 1.0, 2.0, 4.0)):
        (tmp_path / str(i)).mkdir()
        want = vf + (10 - vf) * math.exp(-m)
        r = switched(tmp_path / str(i), 2e-4 + m * tau, want * 0.98, 11.0, f, max_step="5 us")
        cell = analysis(r)["matrix"]["f"]["V1"]
        refused += cell["class"] == "indeterminate"
        assert cell["class"] == "indeterminate" or abs(cell["value"][0] / want - 1) < 0.02, (m, cell, want)
    assert refused >= 1
    (tmp_path / "late").mkdir()
    late = switched(tmp_path / "late", 9e-4, 9.0, 11.0, f, max_step="5 us", expect="detected")
    assert late.verdict is PASS and abs(analysis(late)["matrix"]["f"]["V1"]["value"][0] - vf) < 1e-4


# ---- operating conditions, assumed requirements

def test_missing_conditions_are_listed(tmp_path):
    sc = {**op(temperature="25 degC"), "hot": {**op("5.5 V")["op"], "temperature": "85 degC", "loads": {"L": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "1 Mohm"}}}}
    sims = [V("2.4 V", "2.6 V"), {"id": "H", "kind": "sim.current", "through": "R1", "max": "1 A", "scenario": "hot"}]
    c = analysis(one(bench(tmp_path, sims, [stat_req("stat.corners", of="V1")], scenarios=sc)))["conditions"][0]
    assert c["evaluated_by"] == ["V1"] and c["conditions"]["temperature"] == {"covered": ["25 degC"], "only_in_other_scenarios": ["85 degC"], "single_value": True}
    assert any(x.startswith("source VIN: only 5 V") and "5.5 V" in x for x in c["missing"]) and any(x.startswith("load L: only absent") for x in c["missing"])


VCVS_ROLES = {"3": "input", "1": "output", "2": "passive"}     # the symbol has no pin types; the reference pin carries what the circuit sets


def test_a_requirement_the_model_assumes_is_not_shown_by_variation(tmp_path):
    from test_spice_support import OPAMP
    models = {"J1": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "OPX", "include": "m.lib", "subckt": "VCVS", "pins": ["3", "1", "2"], "source": "s", "assumes": ["V1"], "roles": VCVS_ROLES}}
    parts = {"J1": J(), "U1": ("Amp", "OPX", "OPX"), "R1": R("1k"), "R2": R("1k")}
    nets = {"/IN": ["J1.1", "R1.1"], "P": ["R1.2", "U1.3"], "/OUT": ["U1.1", "R2.1", "J1.2"], "GND": ["U1.2", "R2.2", "J1.3"]}
    by = run(bench(tmp_path, [V("24 V", "26 V")], [stat_req("stat.corners", of="V1"), stat_req("fault.coverage", "F", of=["V1"], kinds=["open"])], parts=parts, nets=nets, models=models,
                   files={"m.lib": OPAMP}))
    assert by["S"].verdict is IND and "assumes" in by["S"].reason and by["F"].verdict is NV


def test_a_variant_outside_a_models_range_is_no_answer(tmp_path):
    # the limit holds everywhere, but at the corners the model is fed more or less than it was stated to be valid for
    from test_spice_support import OPAMP
    models = {"J1": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "OPX", "include": "m.lib", "subckt": "VCVS", "pins": ["3", "1", "2"], "source": "s", "roles": VCVS_ROLES,
                                                                   "valid_range": {"voltage": [{"between": ["3", "2"], "min": "2.49 V", "max": "2.51 V"}]}}}
    parts = {"J1": J(), "U1": ("Amp", "OPX", "OPX"), "R1": R("10k"), "R2": R("10k"), "R3": R("1k")}
    nets = {"/IN": ["J1.1", "R1.1"], "P": ["R1.2", "R2.1", "U1.3"], "/OUT": ["U1.1", "R3.1", "J1.2"], "GND": ["U1.2", "R2.2", "R3.2", "J1.3"]}
    by = run(bench(tmp_path, [V("1 V", "100 V")], [stat_req("stat.corners", of="V1", parts=["R1", "R2"]),
                                                   stat_req("fault.response", "F", of=["V1"], faults=["d"], expect="tolerated")],
                   parts=parts, nets=nets, models=models, files={"m.lib": OPAMP}, faults={"d": {"drift": {"part": "R1", "change": "20 %"}}}))
    assert by["S"].verdict is IND and analysis(by["S"])["counts"]["unknown"] == 2 and "range" in by["S"].reason
    assert by["F"].verdict is IND and analysis(by["F"])["matrix"]["d"]["V1"]["class"] == "indeterminate"


def test_a_fault_in_time_is_run_again_with_a_finer_step(tmp_path, monkeypatch):
    from circuitique.verify.stats import faults as ft
    seen = []
    real = ft.converged
    monkeypatch.setattr(ft, "converged", lambda a, b: seen.append((a, b)) or real(a, b))
    f = {"short": ["J1.2", "J1.3"], "resistance": "1 kohm", "time": "200 us"}
    r = switched(tmp_path, 2.2e-4, -1.0, 11.0, f, max_step="10 us")
    (a, b), = seen
    vf = 10 * 1e3 / 11e3
    want = vf + (10 - vf) * math.exp(-2e-5 / TAU_SHORT)
    assert r.verdict is PASS and a.low != b.low and abs(b.low / want - 1) < 5e-3 and analysis(r)["matrix"]["f"]["V1"]["value"] == [b.low, b.high]


def test_a_switch_that_did_not_operate_is_noticed():
    from types import SimpleNamespace as NS
    from circuitique.verify.stats.faults import Fault, _switched
    deck = NS(scenario=NS(analysis=NS(p={"step": 1e-6})))
    t = [i * 1e-6 for i in range(101)]
    check = _switched(Fault("f", "open", "R1.1", time=50e-6))
    sim = lambda v: NS(deck=deck, plot=NS(scale=t, data={"v(f2)": v}))
    assert check(sim([1.0 if x < 50.5e-6 and x < 49.9e-6 else 0.0 for x in t])) == ""
    assert check(sim([1.0] * 101)) and check(sim([0.0] * 101)) and check(sim([1.0 if x < 70e-6 else 0.0 for x in t]))


# ---- what floats after an open

FLOAT_NETS = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "J1.2"], "GND": ["J1.3", "R2.1", "R2.2"]}       # nothing loads /OUT
DC_TRAN = {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "tran", "stop": "1 ms", "max_step": "10 us"}}}


def opened(tmp_path, lo, hi, fault, expect="tolerated", nets=None, parts=None, scenarios=None, sim=None):
    r = one(bench(tmp_path, [sim or V(lo, hi)], [stat_req("fault.response", of=["V1"], faults=["f"], expect=expect)], faults={"f": fault}, nets=nets, parts=parts, scenarios=scenarios))
    return r, analysis(r)["matrix"]["f"]["V1"]


@pytest.mark.parametrize("fault", [{"open": "R1.1"}, {"open": "R1.2"}, {"open": "R1.1", "resistance": "1e9 ohm"}, {"value": {"part": "R1", "value": "1e12 ohm"}}])
@pytest.mark.parametrize("expect", ["tolerated", "detected"])
def test_a_node_that_hangs_on_the_cut_pin_only_has_no_value(tmp_path, fault, expect):
    # nodal: V = (5 L + p Ro) / (L + Ro) with the leak L = 1e9 to p, Ro in series; without a leak V = 5 for any Ro
    assert 5 * 1e9 / (1e9 + 1e9) < 4
    r, cell = opened(tmp_path, "4 V", "5.1 V", fault, expect, nets=FLOAT_NETS)
    assert r.verdict is IND and cell["class"] == "indeterminate" and cell["why"].startswith("floating") and abs(cell["value"][0] - 5) < 1e-6


def test_a_node_that_is_held_by_something_else_is_still_tolerated(tmp_path):
    r, cell = opened(tmp_path, "2 V", "6 V", {"open": "R2.1"})
    assert r.verdict is PASS and abs(cell["value"][0] - 5 * (1e9 + 1e4) / (1e9 + 2e4)) < 1e-6
    (tmp_path / "wide").mkdir()
    assert opened(tmp_path / "wide", "-1 V", "6 V", {"open": "R1.1"}, nets=FLOAT_NETS)[0].verdict is PASS        # any potential of the circuit is within the limits


def test_violated_on_both_sides_is_not_detected(tmp_path):
    # cutting R2 leaves /OUT on 100 Gohm: 0.495 V and 4.55 V without a leak, 0.05 V with one to ground; the limits 0.45..0.46 V lie between
    parts = {"J1": J(), "R1": R("100G"), "R2": R("10G")}
    want = [5 * (r + 1e10) / (r + 1.1e11) for r in (1e9, 1e12)]
    assert all(v > 0.46 for v in want) and 5 * 1e9 / 1.01e11 < 0.45 < 5 / 11 < 0.46
    r, cell = opened(tmp_path, "0.45 V", "0.46 V", {"open": "R2.1"}, "detected", parts=parts)
    assert abs(cell["value"][0] - want[0]) < 1e-3 and r.verdict is IND and "either side" in cell["why"]


def test_an_op_amp_with_its_feedback_cut(tmp_path):
    """The amplifier of 5 V/V stands behind a 10 kohm resistor; with that cut, its input (1 Gohm to ground) floats."""
    from test_spice_support import OPAMP
    models = {"J1": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "OPX", "include": "m.lib", "subckt": "VCVS", "pins": ["3", "1", "2"], "source": "s", "roles": VCVS_ROLES}}
    parts = {"J1": J(), "U1": ("Amp", "OPX", "OPX"), "R1": R("10k"), "R2": R("1k")}
    nets = {"/IN": ["J1.1", "R1.1"], "P": ["R1.2", "U1.3"], "/OUT": ["U1.1", "R2.1", "J1.2"], "GND": ["U1.2", "R2.2", "J1.3"]}
    r = one(bench(tmp_path, [V("10 V", "26 V")], [stat_req("fault.response", of=["V1"], faults=["f"], expect="tolerated")], parts=parts, nets=nets, models=models,
                  files={"m.lib": OPAMP}, faults={"f": {"open": "R1.2"}}))
    assert r.verdict is IND and abs(analysis(r)["matrix"]["f"]["V1"]["value"][0] - 25 * 1e9 / (2e9 + 1e4)) < 1e-3


def test_an_open_in_time_is_tried_with_both_resistances(tmp_path):
    parts = {"J1": J(), "R1": R("1k"), "R2": R("10G")}
    r, cell = opened(tmp_path, None, None, {"open": "R1.1", "time": "100 us"}, parts=parts, scenarios=DC_TRAN,
                     sim={"id": "V1", "kind": "sim.tran_value", "at": "J1.2", "time": "500 us", "min": "4 V"})
    assert 5 * 10 / 11 > 4 > 5 * 10 / 1010
    assert r.verdict is IND and "depends on the resistance" in cell["why"] and abs(cell["value"][0] - 5 * 1e10 / 1.1e10) < 1e-3


def test_an_open_in_time_that_leaves_a_node_floating(tmp_path):
    r, cell = opened(tmp_path, None, None, {"open": "R1.2", "time": "100 us"}, nets=FLOAT_NETS, scenarios=DC_TRAN,
                     sim={"id": "V1", "kind": "sim.tran_value", "at": "J1.2", "time": "500 us", "min": "4 V"})
    assert r.verdict is IND and cell["why"].startswith("floating")


# ---- a fault in time must lie where the requirement looks, and act for a while

@pytest.mark.parametrize("sim,fault,cls,verdict", [
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "600 us", "until": "900 us"}, "not_applicable", NV),
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "500 us"}, "not_applicable", NV),
    ({"kind": "sim.tran_bounds", "from": "100 us", "to": "400 us"}, {"time": "450 us"}, "not_applicable", NV),
    ({"kind": "sim.tran_bounds", "from": "100 us", "to": "400 us"}, {"time": "390 us"}, "indeterminate", IND),
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "495 us"}, "indeterminate", IND),
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "300 us", "until": "301 us"}, "indeterminate", IND),
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "480 us"}, "detected", FAIL),
    ({"kind": "sim.tran_value", "time": "500 us"}, {"time": "300 us", "until": "400 us"}, "not_noticed", PASS)])
def test_where_a_fault_in_time_lies(tmp_path, sim, fault, cls, verdict):
    # a resistive divider answers at once: 2.5 V, and 5 / 3 V while 10 kohm lies across R2
    r, cell = opened(tmp_path, None, None, {"short": ["J1.2", "J1.3"], "resistance": "10 kohm", **fault}, scenarios=DC_TRAN, sim={"id": "V1", "at": "J1.2", "min": "2 V", **sim})
    assert (cell["class"], r.verdict) == (cls, verdict)
    if cls in ("detected", "not_noticed"):
        assert abs(cell["value"][0] - (5 / 3 if cls == "detected" else 2.5)) < 1e-6


# ---- faults that the circuit cannot show

@pytest.mark.parametrize("fault,verdict", [({"short": ["J1.1", "J1.3"]}, IND), ({"short": ["J1.1", "J1.3"], "resistance": "10 ohm"}, IND),
                                           ({"short": ["J1.1", "J1.3"], "resistance": "10 kohm"}, PASS), ({"value": {"part": "R3", "value": "1 mohm"}}, IND),
                                           ({"value": {"part": "R3", "value": "2 kohm"}}, PASS), ({"drift": {"part": "R3", "change": "-99.9 %"}}, IND)])
def test_a_short_across_an_ideal_supply_shows_nothing(tmp_path, fault, verdict):
    parts = {"J1": J(), "R1": R("10k"), "R2": R("10k"), "R3": R("1k")}
    nets = {"/IN": ["J1.1", "R1.1", "R3.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3", "R3.2"]}
    r, cell = opened(tmp_path, "2.4 V", "2.6 V", fault, nets=nets, parts=parts)
    assert r.verdict is verdict and abs(cell["value"][0] - 2.5) < 1e-6 and ("ideal source" in cell["why"]) == (verdict is IND)


@pytest.mark.parametrize("pulse,verdict", [(("5 V", "5 V"), NV), (("5 V", "5.1 V"), PASS)])
def test_stuck_at_the_value_it_has_anyway(tmp_path, pulse, verdict):
    sc = step("1 ms", "10 us")
    sc["tr"]["sources"]["VIN"]["pulse"].update(initial=pulse[0], pulsed=pulse[1])
    r, cell = opened(tmp_path, None, None, {"stuck": {"source": "VIN", "at": "5 V"}}, scenarios=sc, sim={"id": "V1", "kind": "sim.tran_value", "at": "J1.2", "time": "900 us", "min": "2.4 V"})
    assert r.verdict is verdict and (cell["class"] == "equivalent") == (verdict is NV)


@pytest.mark.parametrize("at,until,verdict", [("880 us", None, IND), ("880 us", "900 us", IND), ("880 us", "890 us", IND), ("850 us", "880 us", PASS)])
def test_a_fault_that_had_no_time_to_show(tmp_path, at, until, verdict):
    # tau of the fault: 1 uF * (10k || 1k) = 0.91 ms; after 20 us 5 V has fallen by 4.5 * (1 - exp(-0.022)) = 0.1 V, in the end to 0.45 V
    drop = (5 - 5 / 11) * (1 - math.exp(-20e-6 / (1e-6 * 1e7 / 1.1e4)))
    assert 5 - drop > 4.5 > 5 / 11
    r, cell = opened(tmp_path, None, None, {"short": ["J1.2", "J1.3"], "resistance": "1 kohm", "time": at, **({"until": until} if until else {})}, parts={**RC_PARTS, "C1": C("1uF")},
                     nets=RC_NETS, scenarios=DC_TRAN, sim={"id": "V1", "kind": "sim.tran_value", "at": "J1.2", "time": "900 us", "min": "4.5 V"})
    assert r.verdict is verdict and (until or abs(cell["value"][0] - (5 - drop)) < 2e-3)


@pytest.mark.parametrize("pin,verdict", [("5", IND), ("3", FAIL)])
def test_a_pin_that_the_model_does_not_use(tmp_path, pin, verdict):
    """The supply pin of this model is a resistor and nothing else, so the model itself cannot show the loss of the supply; the supply
    range stated in its binding does (the part is then outside it). Its input can."""
    models = {"J1": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "OPX", "include": "m.lib", "subckt": "FOUR", "pins": ["3", "1", "2", "5"], "source": "s", "roles": {**VCVS_ROLES, "2": "ground", "5": "supply"},
                                                                   "valid_range": {"voltage": [{"between": ["5", "2"], "min": "1 V", "max": "20 V"},
                                                                                               {"between": ["1", "2"], "min": "0 V", "max": "30 V"}]}}}     # its output may exceed its supply
    nets = {"/IN": ["J1.1", "R1.1", "U1.5"], "P": ["R1.2", "U1.3"], "/OUT": ["U1.1", "R2.1", "J1.2"], "GND": ["U1.2", "R2.2", "J1.3"]}
    r = one(bench(tmp_path, [V("10 V", "26 V")], [stat_req("fault.response", of=["V1"], faults=["f"], expect="tolerated")], models=models, nets=nets, faults={"f": {"open": f"U1.{pin}"}},
                  parts={"J1": J(), "U1": ("Amp", "OPX", "OPX"), "R1": R("1k"), "R2": R("1k")},
                  files={"m.lib": ".subckt FOUR inp out vee vcc\nrid inp vee 1e6\ne1 out vee inp vee 5\nrv vcc vee 1e7\n.ends\n"}))
    assert r.verdict is verdict and ("outside its stated range" in r.reason) == (pin == "5"), r.reason


def test_a_correlation_with_a_part_that_does_not_exist(tmp_path):
    tol = {**UNIFORM, "correlation": [{"parts": ["R1", "R22"], "coefficient": "0.5", "source": "s"}]}
    r = one(bench(tmp_path, [V("2 V", "3 V")], [stat_req("stat.corners", of="V1")], tolerances=tol))
    assert r.verdict is NV and "R22" in r.reason


# ---- what does not pass by itself does not pass varied

def test_a_nominal_violation_is_no_pass_of_the_rate(tmp_path):
    """The power in R2 is largest at R2 = R1, the nominal point, and only near it above the limit."""
    if sm.missing():
        pytest.skip("spicefault is not installed")
    p = lambda d: 25 * (1 + d) / (2 + d) ** 2 / 1e4
    limit = 624.98e-6
    assert p(0) > limit > p(0.0125) and limit > p(-0.0125)        # |d| < 1.25 % of a uniform +-40 %: about 3 % of the samples violate
    r = one(bench(tmp_path, [{"id": "P", "kind": "sim.power", "part": "R2", "max": "624.98 uW"}], [rate(of="P", samples="60", max_rate="40 %")],
                  tolerances={"R2": {"dist": "uniform", "tolerance": "40 %", "source": "s"}}))
    assert analysis(r)["interval"]["upper"] < 0.4 and r.verdict is NV and "P itself does not pass" in r.reason and analysis(r)["base"]["P"]["verdict"] == "fail"


@pytest.mark.parametrize("verdict,want", [(FAIL, NV), (NV, NV), (IND, IND)])
def test_no_kind_passes_if_the_simulation_engine_does_not(tmp_path, monkeypatch, verdict, want):
    from circuitique.verify.engines.ngspice import NgspiceEngine
    from circuitique.verify.model import RequirementResult
    real = NgspiceEngine.run
    qs = [stat_req("stat.corners", of="V1"), stat_req("fault.response", "F", of=["V1"], faults=["o2"], expect="detected"),
          stat_req("fault.coverage", "G", of=["V1", "W"], kinds=["open"], min_detected=["R1.1:open"])] + ([] if sm.missing() else [rate(rid="M", samples="60", max_rate="20 %")])
    b = bench(tmp_path, [V("2.45 V", "2.55 V"), {**V("2.45 V", "2.55 V"), "id": "W"}], qs, faults=DIVF)
    assert all(r.verdict is PASS for r in run(b).values())

    def spoiled(self, ctx, reqs):
        res = real(self, ctx, reqs)
        res.results = [RequirementResult(x.requirement, verdict, "spoiled", "ngspice") if x.requirement == "V1" else x for x in res.results]
        return res
    monkeypatch.setattr(NgspiceEngine, "run", spoiled)
    by = run(b)
    assert {k: r.verdict for k, r in by.items()} == {k: want for k in by} and all("spoiled" in r.reason for r in by.values())


@pytest.mark.parametrize("change", [{"models": {"J1": {"expect_value": "Conn", "open": True, "assumes": ["v1"]}}},
                                    {"components": {"R*": {"power": {"absolute_maximum": "0.1 W"}, "source": "s"}}}])
def test_what_the_simulation_engine_refuses_is_refused(tmp_path, change):
    from circuitique.verify.engines.base import Context
    from circuitique.verify.engines.ngspice import NgspiceEngine
    b = bench(tmp_path, [V("2.45 V", "2.55 V")], [stat_req("stat.corners", of="V1"), stat_req("fault.response", "F", of=["V1"], faults=["o2"], expect="detected"), rate(rid="M"),
                                                  stat_req("fault.coverage", "G", of=["V1"])], faults=DIVF, **change)
    said = NgspiceEngine().validate(b.project)
    assert said and StatisticsEngine().validate(b.project) == said
    got = StatisticsEngine().run(Context(b.project, design=b.design, workdir=str(tmp_path), timeout=60), [r for r in b.project.intent.requirements if r.id != "V1"])
    assert [r.verdict for r in got.results] == [NV] * 4


# ---- statements about parts

@pytest.mark.parametrize("name,text", [("Tolerance", "20"), ("Tolerance", "K"), ("Tolerance", "+80/-20%"), ("Tolerance", "±5 %/±10 %"), ("Tolerance", "0%"),
                                       ("tolerance", "5%"), ("TOL", "10 %"), ("Tolerance (%)", "20"), ("Grade", "J")])
def test_a_field_that_cannot_be_compared_contradicts_a_stated_tolerance(tmp_path, name, text):
    tol = {"R*": {**UNIFORM["R*"], **({"field": "Grade"} if name == "Grade" else {})}}
    r = one(bench(tmp_path, [V("2 V", "3 V")], [stat_req("stat.corners", of="V1")], tolerances=tol, parts={"J1": J(), "R1": R("10k", fields={name: text}), "R2": R("10k")}))
    assert r.verdict is NV and r.validity is Validity.UNBOUND and "R1" in r.reason


def test_a_custom_field_does_not_hide_the_usual_one(tmp_path):
    tol = {"R*": {**UNIFORM["R*"], "field": "Grade"}}
    parts = {"J1": J(), "R1": R("10k", fields={"Tolerance": "5 %", "Grade": "1 %"}), "R2": R("10k")}
    assert one(bench(tmp_path, [V("2 V", "3 V")], [stat_req("stat.corners", of="V1")], tolerances=tol, parts=parts)).verdict is NV
    (tmp_path / "ok").mkdir()
    parts["R1"] = R("10k", fields={"Tolerance": "±0.5 %"})
    assert one(bench(tmp_path / "ok", [V("2 V", "3 V")], [stat_req("stat.corners", of="V1")], parts=parts)).verdict is PASS


@needs_sampler
def test_unused_entries_and_the_varied_parts_are_named(tmp_path):
    r = one(bench(tmp_path, [V("2.4 V", "2.6 V")], [rate(samples="60", max_rate="20 %")], tolerances={"R1": UNIFORM["R*"], "R44": UNIFORM["R*"]}))
    assert r.verdict is PASS and "samples drawn for R1 violate" in r.reason and "of the sampled distribution" in r.reason
    assert any("match no" in c and "R44" in c for c in r.caveats)
