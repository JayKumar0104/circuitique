"""A sweep too coarse for the response, run again with more points per decade.

A series R-L-C low pass, the output across C: H = 1 / (1 - w^2 LC + j w RC), with f0 = 1 / (2 pi sqrt(LC)) and Q = sqrt(L / C) / R. Near f0
the phase turns by 180 degrees within about f0 / Q, so on a sweep of too few points per decade it jumps from one point to the next.
Every expected value here (cutoffs, phase steps on the sweep's own points) is worked out from H, not taken from the simulator."""
import cmath
import math

import pytest

from circuitique.verify.engines import ngspice as engine
from circuitique.verify.model import Status, Validity, Verdict
from circuitique.verify.spice import simulate as simmod
from test_spice_support import OPAMP, Bench, C, J, L, R, needs_ngspice, value

pytestmark = needs_ngspice
PASS, FAIL, IND = Verdict.PASS, Verdict.FAIL, Verdict.INDETERMINATE
LH, CF = 10e-3, 22e-9
F0 = 1 / (2 * math.pi * math.sqrt(LH * CF))            # 10.73 kHz
REF = 300.0                                            # well below f0: the pass band, flat within 0.5 dB over the octave below it


def h(f, r):
    w = 2 * math.pi * f
    return 1 / complex(1 - w * w * LH * CF, w * r * CF)


def cutoff(r):
    """Where |H| is 3.0103 dB below |H(REF)|, above the resonance: bisection on the falling side."""
    level = abs(h(REF, r)) * 10 ** (-3.0103 / 20)
    lo, hi = F0 * 1.0001, F0 * 10
    for _ in range(200):
        m = math.sqrt(lo * hi)
        lo, hi = (m, hi) if abs(h(m, r)) > level else (lo, m)
    return lo


def largest_step(r, ppd, start=100.0, stop=1e6):
    """The largest phase step of H between neighbouring points of the sweep ngspice makes (start * 10^(k / ppd)) above REF, in degrees:
    what the measurement checks against 45 degrees."""
    fs = [start * 10 ** (k / ppd) for k in range(round(math.log10(stop / start) * ppd) + 1)]
    return max(abs(math.degrees(cmath.phase(h(b, r) / h(a, r)))) for a, b in zip(fs, fs[1:]) if b > REF)


@pytest.fixture
def runs(monkeypatch):
    """The points per decade of every deck the engine simulates."""
    out = []
    monkeypatch.setattr(engine, "simulate", lambda deck, *a, **k: out.append(deck.scenario.analysis.p["ppd"]) or simmod.simulate(deck, *a, **k))
    return out


def rlc(tmp_path, r, reqs, ppd="50", extra=None, models=None, files=None):
    parts = {"J1": J(), "R1": R(r), "L1": L("10mH"), "C1": C("22nF"), **(extra or {}).get("parts", {})}
    nets = {"IN": ["J1.1", "R1.1"], "M": ["R1.2", "L1.1"], "OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"], **(extra or {}).get("nets", {})}
    sc = {"ac": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0 V", "ac": "1 V"}},
                 "analysis": {"type": "ac", "start": "100 Hz", "stop": "1 MHz", "points_per_decade": ppd}}}
    return Bench(tmp_path, parts, nets, scenarios=sc, requirements=reqs, models=models, files=files)


def cut(lo=None, hi=None, at="J1.2", **kw):
    return {"kind": "sim.ac_cutoff", "at": at, "reference_frequency": "300 Hz", "direction": "low_pass", **({"min": lo} if lo else {}),
            **({"max": hi} if hi else {}), **kw}


def test_the_fixture_is_what_the_tests_say():
    assert 30 < math.sqrt(LH / CF) / 22 < 31                                  # Q
    assert largest_step(22, 50) > 45 and largest_step(22, 100) > 45           # the scenario's runs: too coarse
    assert largest_step(22, 200) < 45 and largest_step(22, 400) < 45          # four times as many points: resolved
    assert largest_step(0.3, 800) > 45 and largest_step(0.3, 1600) > 45 and largest_step(0.3, 2000) > 45      # Q 2250: never resolved
    assert largest_step(600, 50) < 45 and 16.6e3 < cutoff(22) < 16.8e3


def test_a_resonance_too_narrow_for_the_sweep_is_measured_again_with_more_points(tmp_path):
    want = cutoff(22)
    r = rlc(tmp_path, "22", [cut("16 kHz", "17.5 kHz")]).one()
    assert r.verdict is PASS and r.status is Status.COMPLETED and r.validity is Validity.VALID
    assert abs(value(r) / want - 1) < 1e-3
    ref = r.evaluation["refined"]
    assert ref["points_per_decade"] == [50, 200] and ref["outcome"] == "resolved with 200 points per decade"
    assert "the response changes too fast for this sweep (phase step" in ref["reason"] and ref["reason"] in r.reason
    assert "(with 200 points per decade; with the scenario's 50: between" in r.reason and engine.REFINED in r.caveats


def test_a_resonance_narrower_than_the_finest_sweep_allowed_stays_undecided(tmp_path):
    r = rlc(tmp_path, "0.3", [cut("16 kHz", "17.5 kHz")]).one()
    assert r.verdict is IND and r.measurements == []
    ref = r.evaluation["refined"]
    assert ref["points_per_decade"] == [50, 200, 800] and ref["outcome"].startswith("not resolved: with 800 points per decade too: between")
    assert r.reason.startswith(ref["reason"]) and engine.REFINED in r.caveats


def test_at_the_most_points_a_scenario_may_have_nothing_is_run_again(tmp_path, runs):
    r = rlc(tmp_path, "0.3", [cut("16 kHz", "17.5 kHz")], ppd="2000").one()
    assert r.verdict is IND and "refined" not in r.evaluation and engine.REFINED not in r.caveats and set(runs) == {2000}
    assert "the response changes too fast for this sweep" in r.reason


def test_without_the_phase_step_nothing_is_refined(tmp_path, runs):
    by = rlc(tmp_path, "600", [cut("13 kHz", "15 kHz"), cut("13 kHz", "15 kHz", reference_frequency="100 kHz")]).run()
    assert by["Q1"].verdict is PASS and abs(value(by["Q1"]) / cutoff(600) - 1) < 1e-3          # Q 1.12: nothing happens between two points
    assert by["Q2"].verdict is IND and "refined" not in by["Q2"].evaluation          # withheld, but for another reason
    assert all("refined" not in x.evaluation for x in by.values()) and set(runs) == {50}


def test_two_requirements_share_the_finer_runs(tmp_path, runs):
    by = rlc(tmp_path, "22", [cut("16 kHz", "17.5 kHz"), cut("10 kHz", "16 kHz")]).run()
    assert by["Q1"].verdict is PASS and by["Q2"].verdict is FAIL and abs(value(by["Q2"]) / cutoff(22) - 1) < 1e-3
    assert sorted(runs) == [50, 200]                 # one run of the scenario and one finer, for both


def test_a_model_outside_what_is_established_still_withholds(tmp_path):
    # a buffer model whose supply range nobody states: the refined number is kept, the verdict stays withheld by the model layer
    extra = {"parts": {"U1": ("Amp", "VCVS", "VCVS"), "R9": R("10k")}, "nets": {"OUT": ["L1.2", "C1.1", "U1.1"], "BUF": ["U1.2", "R9.1", "J1.2"],
                                                                                  "GND": ["C1.2", "J1.3", "U1.3", "R9.2"]}}
    models = {"J1": {"expect_value": "Conn", "open": True},
              "U1": {"expect_value": "VCVS", "include": "m.lib", "subckt": "VCVS", "pins": ["1", "2", "3"], "source": "test", "fidelity": "gain 5",
                     "roles": {"1": "input", "2": "output", "3": "ground"}}}
    r = rlc(tmp_path, "22", [cut("16 kHz", "17.5 kHz")], extra=extra, models=models, files={"m.lib": OPAMP}).one()
    assert r.verdict is IND and r.evaluation["refined"]["outcome"] == "resolved with 200 points per decade"
    assert r.evaluation["model"]["state"] == "not_established" and abs(value(r) / cutoff(22) - 1) < 1e-3


def test_a_fault_cell_too_coarse_for_its_sweep_is_measured_again(tmp_path):
    # nominal: 22 + 600 ohm in series, Q 1.08, cutoff 14.1 kHz. The fault shorts the 600 ohm (0.01 ohm): Q 30.6, cutoff 16.7 kHz, beyond the
    # 15 kHz the requirement allows; at the scenario's 50 points per decade the resonance is a phase step and the cell would be undecided
    from test_stats_support import analysis, bench, one, stat_req
    parts = {"J1": J(), "R1": R("22"), "RD": R("600"), "L1": ("Device", "L", "10mH"), "C1": C("22nF")}
    nets = {"IN": ["J1.1", "R1.1"], "D": ["R1.2", "RD.1"], "M": ["RD.2", "L1.1"], "OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]}
    sc = {"ac": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0 V", "ac": "1 V"}},
                 "analysis": {"type": "ac", "start": "100 Hz", "stop": "1 MHz", "points_per_decade": "50"}}}
    b = bench(tmp_path, [{"id": "B", **cut("13 kHz", "15 kHz")}], [stat_req("fault.response", "F", of=["B"], faults=["RD_short"], expect="detected")],
              faults={"RD_short": {"short": ["RD.1", "RD.2"]}}, parts=parts, nets=nets, scenarios=sc)
    assert 13e3 < cutoff(622) < 15e3 and cutoff(22.01) > 15e3
    r = one(b)
    cell = analysis(r)["matrix"]["RD_short"]["B"]
    assert cell["class"] == "detected" and r.verdict is PASS and engine.REFINED in r.caveats
    assert cell["refined"]["points_per_decade"] == [50, 200] and cell["refined"]["outcome"] == "resolved with 200 points per decade"
    assert "phase step" in cell["refined"]["reason"] and abs(cell["value"][0] / cutoff(22.01) - 1) < 1e-3
