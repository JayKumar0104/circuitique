"""Samples, corners and faults that could not be simulated, with a simulator that aborts, lies or hangs. None of it may
improve a verdict. The stand-ins live in a private temporary directory and touch nothing else."""
import threading
import time

import pytest

from circuitique.verify.engines.statistics import StatisticsEngine
from circuitique.verify.model import Status, Validity, Verdict
from circuitique.verify.runner import run_project
from circuitique.verify.stats import sampler as sm
from circuitique.verify.stats.tolerances import Entry, Varied
from test_stats_support import UNIFORM, V, analysis, bench, needs_ngspice, needs_sampler, one, posix, rate, run, stat_req, wrapper
from test_spice_support import J, R

pytestmark = [needs_ngspice, posix]
PASS, FAIL, NV, IND = Verdict.PASS, Verdict.FAIL, Verdict.NOT_VERIFIED, Verdict.INDETERMINATE
VALUES = "r = [float(x) for x in re.findall(r'^r\\d+ \\S+ \\S+ (\\S+)$', deck, re.M)]\nv = 5 * r[1] / (r[0] + r[1])\n"


def draws(n, seed=1, tol=0.01):
    s = sm.Sampler([Varied(f"R{i}", 1e4, tol, Entry("R*", "uniform", tol, "Tolerance", None, "s")) for i in (1, 2)], [])
    return [s.draw(seed, i) for i in range(n)]


def volts(d):
    return 5 * d["R2"] / (d["R1"] + d["R2"])


@needs_sampler
@pytest.mark.parametrize("how", ["sys.exit(1)", "sys.exit(0)", "os.kill(os.getpid(), 9)", "print('singular matrix'); sys.stdout.flush()",
                                 "open('out.raw', 'wb').write(b'Title: x'); sys.exit(0)"])
def test_aborted_samples_count_against_a_pass(tmp_path, monkeypatch, how):
    """The simulator dies exactly when the limit would be violated: the violations must not vanish from the count."""
    n = 20
    bad = sum(volts(d) > 2.505 for d in draws(n))
    assert 2 < bad < n - 2
    wrapper(tmp_path, monkeypatch, VALUES + f"if v > 2.505: {how}")
    a = one(bench(tmp_path, [V(hi="2.505 V")], [rate(samples=str(n), max_rate="18 %")]))
    c = analysis(a)["counts"]
    assert c == {"violated": 0, "ok": n - bad, "unknown": bad, "not_run": 0}, analysis(a)["unknown_reasons"]
    assert a.verdict is IND and analysis(a)["interval"]["lower"] == 0 and analysis(a)["interval"]["upper"] > bad / n
    assert f"{bad} have no answer" in a.reason


@needs_sampler
def test_aborts_do_not_make_a_failure_either(tmp_path, monkeypatch):
    """Here it dies when the limit is met. Counting only the rest, every answer would be a violation."""
    n = 20
    bad = sum(volts(d) > 2.505 for d in draws(n))
    wrapper(tmp_path, monkeypatch, VALUES + "if v <= 2.505 and abs(v - 2.5) > 1e-9: sys.exit(1)")
    a = one(bench(tmp_path, [V(hi="2.505 V")], [rate(samples=str(n), max_rate="20 %")]))
    c = analysis(a)["counts"]
    assert c["violated"] == bad and c["ok"] == 0 and c["unknown"] == n - bad
    # exact tail of the interval that would count the answered samples only: all of them violate
    assert 0.025 ** (1 / bad) > 0.2 > 0.04 and a.verdict is IND


@needs_sampler
def test_all_samples_abort(tmp_path, monkeypatch):
    wrapper(tmp_path, monkeypatch, "sys.exit(1)")
    by = run(bench(tmp_path, [V("1 V", "4 V")], [rate(samples="10", max_rate="99 %", confidence="50 %"), stat_req("stat.corners", "C", of="V1"),
                                                 stat_req("fault.response", "F", of=["V1"], faults=["f"], expect="tolerated"), stat_req("fault.coverage", "G", of=["V1"], min_detected=["R1.1:open"])],
                   faults={"f": {"drift": {"part": "R1", "change": "1 %"}}}))
    assert analysis(by["S"])["counts"]["unknown"] == 10 and by["S"].verdict is IND and by["C"].verdict is IND
    assert by["F"].verdict is NV and by["G"].verdict is NV


@needs_sampler
@pytest.mark.parametrize("change", ["deck.replace('r1 ', 'r9 ')", "re.sub(r'(?m)^(r1 \\S+ \\S+) .*$', r'\\1 10000.0', deck)", "deck.replace('5.0', '5.1')"])
def test_a_simulator_that_did_not_use_the_drawn_values(tmp_path, monkeypatch, change):
    """It simulates another circuit than the deck says (in a directory of its own). The echo of the element values shows it."""
    wrapper(tmp_path, monkeypatch, f"import tempfile\nnew = {change}\nassert new != deck or 'r1 ' in deck\n"
            "d = tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(__file__)))\np = os.path.join(d, 'other.cir')\nopen(p, 'w').write(new)\nargs[-1] = p")
    a = one(bench(tmp_path, [V("1 V", "4 V")], [rate(samples="12", max_rate="50 %")]))
    assert analysis(a)["counts"]["ok"] == 0 and a.verdict is IND


@needs_sampler
def test_hanging_samples_and_the_time_limit(tmp_path, monkeypatch):
    wrapper(tmp_path, monkeypatch, VALUES + "if abs(v - 2.5) > 1e-9: time.sleep(100)")
    t0 = time.monotonic()
    b = bench(tmp_path, [V("1 V", "4 V")], [rate(samples="40", max_rate="99 %", confidence="50 %"), stat_req("stat.corners", "C", of="V1"),
                                            stat_req("fault.coverage", "G", of=["V1"])], options={"time_limit": "12 s"})
    by = run(b, timeout=10)
    c = analysis(by["S"])["counts"]
    assert c["not_run"] > 0 and c["ok"] == 0 and by["S"].verdict is IND and by["S"].validity is Validity.INCOMPLETE and by["S"].status is Status.TIMEOUT
    assert by["C"].verdict is IND and by["G"].verdict is NV and time.monotonic() - t0 < 100


@needs_sampler
def test_a_partial_campaign_is_not_a_pass_even_if_the_numbers_would_allow_it(tmp_path, monkeypatch):
    from circuitique.verify.stats import evaluate as ev
    real, seen = ev.Bench.variants, []

    def most(self, jobs):
        seen.append(len(jobs))
        return [None if i < 2 else x for i, x in enumerate(real(self, jobs))] if len(jobs) == 60 else real(self, jobs)
    monkeypatch.setattr(ev.Bench, "variants", most)
    r = one(bench(tmp_path, [V("1 V", "4 V")], [rate(samples="60", max_rate="50 %")]))
    a = analysis(r)
    assert a["counts"]["not_run"] == 2 and a["interval"]["upper"] < 0.5 and r.verdict is IND and r.validity is Validity.INCOMPLETE and 60 in seen


@needs_sampler
def test_cancel(tmp_path):
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    b = bench(tmp_path, [V("1 V", "4 V")], [rate(samples="2000", max_rate="50 %"), stat_req("stat.corners", "C", of="V1")])
    t0 = time.monotonic()
    by = run(b, cancel=stop)
    assert b.res.status is Status.CANCELLED and time.monotonic() - t0 < 60
    assert by["S"].verdict is not PASS and by["C"].verdict is not PASS


@needs_sampler
def test_a_sampler_that_returns_nonsense(tmp_path, monkeypatch):
    monkeypatch.setattr(sm.Sampler, "draw", lambda self, seed, i: (_ for _ in ()).throw(sm.SamplerError("bad draw")))
    r = one(bench(tmp_path, [V("1 V", "4 V")], [rate()]))
    assert r.verdict is NV and r.status is Status.FAILED and "bad draw" in r.reason


@needs_sampler
def test_negative_draws_are_unknown(tmp_path):
    # sigma 60 %: about one draw in twenty has a negative resistance, which no part has
    tol = {"R2": {"dist": "normal", "tolerance": "90 %", "sigma_at_limit": "1.5", "source": "s"}}
    r = one(bench(tmp_path, [V("-100 V", "100 V")], [rate(samples="80", max_rate="4 %")], tolerances=tol))
    c = analysis(r)["counts"]
    assert c["unknown"] > 0 and c["violated"] == 0 and r.verdict is IND


@pytest.mark.parametrize("kind", ["corner", "axis", "fault"])
def test_one_lost_variant_prevents_a_pass(tmp_path, monkeypatch, kind):
    where = {"corner": "r[0] > 10099 and r[1] > 10099", "axis": "abs(r[0] - 10050) < 1 and r[1] == 10000", "fault": "r[0] == 12000"}[kind]
    wrapper(tmp_path, monkeypatch, VALUES + f"if {where}: sys.exit(1)")
    q = stat_req("fault.response", of=["V1"], faults=["f", "g"], expect="tolerated") if kind == "fault" else stat_req("stat.corners", of="V1")
    r = one(bench(tmp_path, [V("1 V", "4 V")], [q], faults={"f": {"drift": {"part": "R1", "change": "20 %"}}, "g": {"drift": {"part": "R1", "change": "10 %"}}}))
    assert r.verdict is IND


def test_unsimulatable_faults_are_a_class_of_their_own(tmp_path, monkeypatch):
    wrapper(tmp_path, monkeypatch, "if '1000000000000.0' in deck or '1000000000.0' in deck: sys.exit(1)")
    by = run(bench(tmp_path, [V("2.4 V", "2.6 V")], [stat_req("fault.coverage", of=["V1"], kinds=["open"]),
                                                      stat_req("fault.coverage", "T", of=["V1"], kinds=["open"], min_detected=["R1.1:open"]),
                                                      stat_req("fault.response", "D", of=["V1"], faults=["o"], expect="detected"),
                                                      stat_req("fault.response", "E", of=["V1"], faults=["o"], expect="tolerated")], faults={"o": {"open": "R1.1"}}))
    assert analysis(by["S"])["counts"]["unsimulatable"] == 2 and analysis(by["S"])["counts"]["detected"] == 0
    assert by["T"].verdict is IND and by["D"].verdict is IND and by["E"].verdict is IND


def test_without_ngspice_everything_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", str(tmp_path / "none"))
    b = bench(tmp_path, [V("1 V", "4 V")], [rate(), stat_req("stat.corners", "C", of="V1")])
    assert all(r.verdict is NV and r.status is Status.UNAVAILABLE for r in run(b).values())
    assert not StatisticsEngine().probe().available


def test_unbound_or_unsimulatable_designs_are_not_verified(tmp_path):
    b = bench(tmp_path, [V("1 V", "4 V")], [stat_req("stat.corners", of="V1"), stat_req("fault.coverage", "F", of=["V1"])], parts={"J1": J(), "R1": R("10k"), "R2": R("a lot")})
    assert all(r.verdict is NV for r in run(b).values())
    (tmp_path / "x").mkdir()
    b = bench(tmp_path / "x", [V("1 V", "4 V")], [stat_req("stat.corners", of="V1")], nets={"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "J1.2"], "GND": ["R2.2", "R2.1", "J1.3"]})
    assert one(b).verdict is not PASS


def test_a_rating_without_data_is_not_verified(tmp_path):
    r = one(bench(tmp_path, [{"id": "RV", "kind": "rating.voltage", "part": "R1", "basis": "derated"}], [stat_req("stat.corners", of="RV")]))
    assert r.verdict is NV and "component data" in r.reason


def test_zero_ohm_parts_are_held(tmp_path):
    parts = {"J1": J(), "R1": R("0"), "R2": R("10k")}
    r = one(bench(tmp_path, [V("4 V", "6 V")], [stat_req("stat.corners", of="V1")], parts=parts))
    assert r.verdict is PASS and any("R1 (0 ohm)" in c for c in r.caveats)


@needs_sampler
def test_in_a_complete_run(tmp_path):
    """Through the runner: evidence identity depends on the seed and the model of what was computed, results are plain data."""
    import json
    import yaml
    from circuitique.verify.project import load_project
    ids = []
    for seed in ("1", "1", "2"):
        b = bench(tmp_path, [], [])
        intent = {"circuitique_intent": 1, "models": {"J1": {"expect_value": "Conn", "open": True}},
                  "scenarios": {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}},
                  "tolerances": UNIFORM, "requirements": [{"id": "V1", "kind": "sim.voltage", "scenario": "op", "at": "J1.2", "max": "2.6 V"},
                                                          {"id": "S", "kind": "stat.violation_rate", "of": "V1", "samples": 30, "seed": int(seed), "max_rate": "20 %", "confidence": "95 %"}]}
        (tmp_path / "intent.yaml").write_text(yaml.safe_dump(intent))
        (tmp_path / "project.yaml").write_text(yaml.safe_dump({"circuitique_project": 1, "name": "t", "intent": "intent.yaml", "artifacts": {"netlist": "x.net"}}))
        rep = run_project(load_project(str(tmp_path / "project.yaml")))
        assert b is not None and {r["id"]: r["verdict"] for r in rep["requirements"]} == {"V1": "pass", "S": "pass"}
        json.dumps(rep, allow_nan=False)
        e = next(x for x in rep["engines"] if x["engine"] == "statistics")["evidence"]
        ids.append((e["id"], e["config"]["requirements"]["S"]["draws_sha256"]))
        assert e["config"]["sampler"]["spicefault"] == sm.QUALIFIED and e["config"]["requirements"]["S"]["seed"] == int(seed)
    assert ids[0] == ids[1] and ids[0][0] != ids[2][0] and ids[0][1] != ids[2][1]
