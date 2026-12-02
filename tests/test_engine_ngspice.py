"""The simulation engine end to end. Every expected value is a closed form, computed here, never taken from the simulator."""
import math
import os
import sys
import threading

import pytest

from circuitique.verify.engines.ngspice import NgspiceEngine
from circuitique.verify.model import Status, Validity, Verdict
from circuitique.verify.runner import run_project
from test_spice_support import NGSPICE, OPAMP, Bench, C, J, L, R, ac, divider, needs_ngspice, op, rc, step, value

pytestmark = needs_ngspice
PASS, FAIL, NV, IND = Verdict.PASS, Verdict.FAIL, Verdict.NOT_VERIFIED, Verdict.INDETERMINATE


def V(lo=None, hi=None, at="J1.2", **kw):
    return {"kind": "sim.voltage", "at": at, **({"min": lo} if lo else {}), **({"max": hi} if hi else {}), **kw}


# ---- known answers

def test_divider(tmp_path):
    r = divider(tmp_path, [V("2.49 V", "2.51 V")]).one()
    assert r.verdict is PASS and r.validity is Validity.VALID and r.status is Status.COMPLETED
    assert abs(value(r) - 2.5) < 1e-9
    assert abs(value(r, "margin") - 0.01) < 1e-9 and r.scope["inputs"] == ["netlist"] and r.limits == {"min": "2.49 V", "max": "2.51 V"}


def test_divider_with_load_and_current_and_power(tmp_path):
    b = divider(tmp_path, [V("1 V", "2 V"), {"kind": "sim.current", "through": "R1", "max": "1 A"}, {"kind": "sim.power", "part": "R1", "max": "1 W"},
                           {"kind": "sim.current", "through": "VIN", "sign": "signed", "min": "0 A"}, {"kind": "sim.current", "through": "R1", "pin": "2", "max": "0 A"}],
                scenarios=op(loads={"RL": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "10 kohm"}}))
    by = b.run()
    i = 5 / 15e3
    assert abs(value(by["Q1"]) - 5 / 3) < 1e-9
    assert abs(value(by["Q2"]) - i) < 1e-12 and abs(value(by["Q3"]) - i * i * 1e4) < 1e-12 and abs(value(by["Q4"]) - i) < 1e-12
    assert abs(value(by["Q5"]) + i) < 1e-12 and all(r.verdict is PASS for r in by.values())


@pytest.mark.parametrize("kind,val,v", [("I", "1 mA", 5 * 0.5 - 1e-3 * 5e3), ("I", "-1 mA", 2.5 + 5)])
def test_current_load_direction(tmp_path, kind, val, v):
    r = divider(tmp_path, [V("-100 V", "100 V")], scenarios=op(loads={"IL": {"kind": kind, "a": "J1.2", "b": "J1.3", "value": val}})).one()
    assert abs(value(r) - v) < 1e-6


def test_current_source_pushes_out_of_plus(tmp_path):
    sc = {"op": {"ground": "J1.3", "sources": {"I1": {"kind": "I", "plus": "J1.2", "minus": "J1.3", "dc": "1 mA"}}, "analysis": {"type": "op"}}}
    r = divider(tmp_path, [V("9.9 V", "10.1 V")], scenarios=sc).one()
    assert r.verdict is PASS and abs(value(r) - 10) < 1e-6


def test_rc_low_pass_gain_and_cutoff(tmp_path):
    b = rc(tmp_path, [{"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "V/V", "min": "0.5", "max": "1"},
                      {"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "10 kHz", "unit": "dB", "max": "-10 dB"},
                      {"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "10 Hz", "direction": "low_pass", "min": "1.5 kHz", "max": "1.7 kHz"}], ac())
    by = b.run()
    fc = 1 / (2 * math.pi * 1e-4)
    g = lambda f: 1 / math.hypot(1, f / fc)
    assert abs(value(by["Q1"]) / g(1e3) - 1) < 1e-5 and abs(value(by["Q2"]) - 20 * math.log10(g(1e4))) < 1e-3
    # the reference is the response at 10 Hz, so the level is 3.0103 dB below that, not below 0 dB
    want = fc * math.sqrt(10 ** 0.30103 * (1 + (10 / fc) ** 2) - 1)
    assert abs(value(by["Q3"]) / want - 1) < 1e-3 and all(r.verdict is PASS for r in by.values())


def test_rc_high_pass_cutoff(tmp_path):
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "C1": C("10nF")}, {"/IN": ["J1.1", "C1.1"], "/OUT": ["R1.1", "C1.2", "J1.2"], "GND": ["R1.2", "J1.3"]},
              scenarios=ac(), requirements=[{"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "100 kHz", "direction": "high_pass",
                                             "min": "1.5 kHz", "max": "1.7 kHz"}])
    r = b.one()
    fc = 1 / (2 * math.pi * 1e-4)
    assert r.verdict is PASS and abs(value(r) / fc - 1) < 1e-3


def test_rc_step(tmp_path):
    tau, t0 = 1e-4, 10e-6 + 0.5e-9
    b = rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "110 us", "min": "0.6 V", "max": "0.7 V"},
                      {"kind": "sim.settling_time", "at": "J1.2", "after": "10 us", "until": "900 us", "final": "1 V", "band": "1 %", "max": "500 us"},
                      {"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "1 ms", "min": "-0.1 V", "max": "1.1 V"},
                      {"kind": "sim.overshoot", "at": "J1.2", "after": "10 us", "initial": "0 V", "final": "1 V", "max": "1 %"},
                      {"kind": "sim.settling_time", "at": "J1.2", "after": "10 us", "until": "900 us", "final": "end", "band": "10 mV", "max": "460 us"}],
           step())
    by = b.run()
    assert abs(value(by["Q1"]) - (1 - math.exp(-(110e-6 - t0) / tau))) < 1e-5
    # band: 1 % of the change from v(10 us) to 1 V
    assert abs(value(by["Q2"]) - (t0 - 10e-6 + tau * math.log(100))) < 0.02e-6
    assert abs(value(by["Q3"], "tran_bounds max") - (1 - math.exp(-(1e-3 - t0) / tau))) < 1e-5
    assert abs(value(by["Q4"])) < 1e-4       # an RC step only rises: nothing goes beyond the value it settles at
    end = 1 - math.exp(-(900e-6 - t0) / tau)
    assert abs(value(by["Q5"]) - (t0 - 10e-6 - tau * math.log(1 - end + 0.01))) < 0.05e-6
    assert [by[f"Q{i}"].verdict for i in range(1, 6)] == [PASS] * 4 + [FAIL if value(by["Q5"]) > 460e-6 else PASS]


def test_rlc_overshoot(tmp_path):
    # series R-L-C, zeta = R/2 * sqrt(C/L); peak overshoot exp(-pi zeta / sqrt(1 - zeta^2))
    r, l, c = 200.0, 1e-3, 10e-9
    b = Bench(tmp_path, {"J1": J(), "R1": R("200"), "L1": L("1mH"), "C1": C("10nF")},
              {"/IN": ["J1.1", "R1.1"], "M": ["R1.2", "L1.1"], "/OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]},
              scenarios=step(stop="200 us", max_step="0.05 us"),
              requirements=[{"kind": "sim.overshoot", "at": "J1.2", "after": "10 us", "initial": "0 V", "final": "1 V", "max": "30 %"}])
    z = r / 2 * math.sqrt(c / l)
    x = b.one()
    assert x.verdict is FAIL and abs(value(x) - 100 * math.exp(-math.pi * z / math.sqrt(1 - z * z))) < 0.02


# the test models have no positive supply: their reference pin carries the output's return current, which the circuit sets (passive)
def gain_stage(tmp_path, r3="10k", r2="10k", reqs=None, **kw):
    models = {"J1": {"expect_value": "Conn", "open": True},
              "U1": {"expect_value": "OPX", "include": "m.lib", "subckt": "IDEAL_AMP", "pins": ["3", "4", "1", "2"], "source": "ideal",
                     "fidelity": "ideal", "roles": {"3": "input", "4": "input", "1": "output", "2": "passive"}, **kw.pop("binding", {})}}
    parts = {"J1": J(), "U1": ("Amp", "OPX", kw.pop("part_value", "OPX")), "R2": R(r2), "R3": R(r3), "R1": R("1k")}
    nets = {"/IN": ["J1.1", "R1.1"], "P": ["R1.2", "U1.3"], "FB": ["U1.4", "R2.1", "R3.1"], "OUT": ["U1.1", "R3.2", "J1.2"], "GND": ["J1.3", "R2.2", "U1.2"]}
    return Bench(tmp_path, parts, nets, models=kw.pop("models", models), scenarios=kw.pop("scenarios", op("1 V")),
                 requirements=reqs or [V("1.99 V", "2.01 V")], files=kw.pop("files", {"m.lib": OPAMP}), **kw)


def test_gain_stage_with_ideal_model(tmp_path):
    r = gain_stage(tmp_path).one()
    a = 1e6                                         # non-inverting gain A / (1 + A/2), source resistance negligible
    assert r.verdict is PASS and abs(value(r) - a / (1 + a / 2)) < 1e-5
    assert any("ideal" in c for c in r.caveats) and "IDEAL_AMP" in r.scope["models"]["U1"]


def test_gain_stage_wrong_resistor_fails(tmp_path):
    r = gain_stage(tmp_path, r3="100k").one()
    assert r.verdict is FAIL and abs(value(r) - 11) < 1e-3


def test_diode_against_independent_solution(tmp_path):
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "D1": ("Device", "D", "1N4148")},
              {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "D1.2", "J1.2"], "GND": ["D1.1", "J1.3"]}, scenarios=op("5 V", temperature="27 degC"),
              models={"J1": {"expect_value": "Conn", "open": True},
                      "D1": {"expect_value": "1N4148", "include": "m.lib", "model": "DTEST", "type": "D", "pins": ["2", "1"], "source": "test"}},
              files={"m.lib": OPAMP}, requirements=[V("0.6 V", "0.8 V"), {"kind": "sim.current", "through": "D1", "pin": "2", "max": "10 mA"}])
    by = b.run()
    vt = 1.380649e-23 * 300.15 / 1.602176634e-19
    lo, hi = 0.0, 1.0                               # bisection on (5 - v)/1k = is (exp(v/vt) - 1)
    for _ in range(200):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if (5 - m) / 1e3 > 1e-14 * math.expm1(m / vt) else (lo, m)
    assert abs(value(by["Q1"]) - lo) < 2e-5 and abs(value(by["Q2"]) - (5 - lo) / 1e3) < 1e-7
    assert by["Q1"].verdict is PASS and by["Q2"].verdict is PASS


def test_dc_sweep(tmp_path):
    sc = op("0 V", analysis={"type": "dc", "source": "VIN", "start": "-2 V", "stop": "8 V", "step": "0.5 V"})
    by = divider(tmp_path, [{"kind": "sim.dc_sweep_bounds", "at": "J1.2", "from": "-2 V", "to": "8 V", "min": "-1.1 V", "max": "4.1 V"},
                            {"kind": "sim.dc_sweep_bounds", "at": "J1.2", "max": "1 V", "from": "0 V", "to": "1.9 V"},
                            {"kind": "sim.dc_sweep_bounds", "at": "J1.2", "max": "3.9 V"}], scenarios=sc).run()
    assert abs(value(by["Q1"], "dc_sweep_bounds min") + 1) < 1e-9 and abs(value(by["Q1"], "dc_sweep_bounds max") - 4) < 1e-9
    assert abs(value(by["Q2"], "dc_sweep_bounds max") - 0.95) < 1e-9
    assert [by[k].verdict for k in ("Q1", "Q2", "Q3")] == [PASS, PASS, FAIL]


def test_initial_condition(tmp_path):
    sc = step(pulsed="0.000001 V", initial={"J1.2": "2 V"})
    r = rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "100 us", "min": "0.7 V", "max": "0.8 V"}], sc).one()
    assert r.verdict is PASS and abs(value(r) - 2 * math.exp(-1)) < 1e-4


# ---- defects of the design

@pytest.mark.parametrize("parts,v", [({"R1": R("100k")}, 5 * 10 / 110), ({"R2": R("1k")}, 5 / 11), ({"R1": R("1M")}, 5 * 10 / 1010), ({"R1": R("4k7")}, 5 / 1.47)])
def test_wrong_value_fails(tmp_path, parts, v):
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], parts).one()
    assert r.verdict is FAIL and abs(value(r) / v - 1) < 1e-9


def test_wrong_connectivity_fails(tmp_path):
    nets = {"/IN": ["J1.1", "R1.1", "R2.1"], "/OUT": ["R1.2", "J1.2"], "GND": ["R2.2", "J1.3"]}
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], nets=nets).one()
    assert r.verdict is FAIL and abs(value(r) - 5) < 1e-6


@pytest.mark.parametrize("drop,v", [("R2.1", 5.0), ("R1.2", 0.0)])
def test_open_pin_fails(tmp_path, drop, v):
    nets = {k: [p for p in n if p != drop] for k, n in {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}.items()}
    nets["unconnected-(x)"] = [drop]
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], nets=nets).one()
    assert r.verdict is FAIL and any("not connected" in c for c in r.caveats)
    assert abs(value(r) - v) < 1e-6 if v else r.measurements == [] and "no source reaches" in r.reason


def test_pin_missing_from_the_netlist_is_an_open(tmp_path):
    nets = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "J1.2"], "GND": ["R2.2", "J1.3"]}
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], nets=nets).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND      # a resistor with one pin is not recognised as one


def test_probe_shorted_to_ground(tmp_path):
    nets = {"/IN": ["J1.1", "R1.1"], "GND": ["R1.2", "R2.1", "J1.2", "R2.2", "J1.3"]}
    by = divider(tmp_path, [V("2.4 V", "2.6 V"), V("-1 V", "1 V"), V(None, "6 V"), V("-3 V", "-1 V")], nets=nets).run()
    assert [by[f"Q{i}"].verdict for i in range(1, 5)] == [FAIL, IND, IND, FAIL]
    assert "same net" in by["Q1"].reason and "trivially" in by["Q2"].reason


def test_source_shorted_by_the_design(tmp_path):
    nets = {"GND": ["J1.1", "R1.1", "R2.2", "J1.3"], "/OUT": ["R1.2", "R2.1", "J1.2"]}
    b = divider(tmp_path, [V("2.4 V", "2.6 V"), V("2.4 V", "5 V", at="J1.1")], nets=nets)
    by = b.run()
    assert by["Q1"].verdict is IND and "shorted" in by["Q1"].reason
    assert by["Q2"].verdict is FAIL
    assert [f.kind for f in b.res.findings] == ["sim.source_shorted"] and "J1.1" in b.res.findings[0].message


def test_two_sources_merged_by_the_design(tmp_path):
    sc = op(sources={"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}, "VB": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "3 V"}})
    nets = {"/IN": ["J1.1", "R1.1", "R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}
    b = divider(tmp_path, [V("2.4 V", "5 V")], nets=nets, scenarios=sc)
    r = b.one()
    assert r.verdict is IND and "loop" in r.reason and b.res.findings[0].kind == "sim.source_loop"


def test_floating_node_is_never_a_number(tmp_path):
    b = Bench(tmp_path, {"J1": J(), "C1": C("1uF"), "C2": C("1uF")}, {"/IN": ["J1.1", "C1.1"], "/OUT": ["C1.2", "C2.1", "J1.2"], "GND": ["C2.2", "J1.3"]},
              scenarios=op(), requirements=[V("-100 V", "100 V")])
    r = b.one()
    assert r.verdict is IND and "no DC path" in r.reason and b.res.findings[0].kind == "sim.floating"


def test_current_source_into_an_open_net_is_never_a_number(tmp_path):
    sc = op(loads={"IL": {"kind": "I", "a": "J1.2", "b": "J1.3", "value": "1 mA"}})
    nets = {"/IN": ["J1.1", "R1.1"], "X": ["R1.2", "R2.1"], "/OUT": ["J1.2"], "GND": ["R2.2", "J1.3"]}
    r = divider(tmp_path, [V("-100 V", "100 V")], nets=nets, scenarios=sc).one()
    assert r.verdict is IND


def test_nothing_connected_to_the_probe(tmp_path):
    nets = {"/IN": ["J1.1", "R1.1"], "X": ["R1.2", "R2.1"], "/OUT": ["J1.2"], "GND": ["R2.2", "J1.3"]}
    assert divider(tmp_path, [V("-1 V", "1 V")], nets=nets).one().verdict is IND


@pytest.mark.parametrize("gone", ["J1.2", "J1.1", "J1.3"])
def test_anchor_on_no_net(tmp_path, gone):
    nets = {k: [p for p in n if p != gone] for k, n in {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}.items()}
    for extra in ({}, {"unconnected-(J1-Pad)": [gone]}):
        r = divider(tmp_path, [V("2.4 V", "2.6 V")], nets={**nets, **extra}).one()
        assert r.verdict is NV and r.measurements == []


def test_dnp_part_is_left_out(tmp_path):
    parts = {"R3": R("10k", dnp=True)}
    nets = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2", "R3.1"], "GND": ["R2.2", "J1.3", "R3.2"]}
    by = divider(tmp_path, [V("2.4 V", "2.6 V"), {"kind": "sim.current", "through": "R3", "max": "1 A"}], parts, nets).run()
    r = by["Q1"]
    assert r.verdict is PASS and abs(value(r) - 2.5) < 1e-9 and r.scope["left_out"] == ["R3"] and any("do-not-populate" in c for c in r.caveats)
    assert by["Q2"].verdict is NV
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], {"R3": R("10k")}, nets).one()
    assert r.verdict is FAIL and abs(value(r) - 5 / 3) < 1e-9


def test_zero_ohm_is_stated(tmp_path):
    r = divider(tmp_path, [V("4.9 V", "5.1 V")], {"R1": R("0R")}).one()
    assert r.verdict is PASS and any("0 ohm" in c for c in r.caveats)


def test_stated_short(tmp_path):
    models = {"J1": {"expect_value": "Conn", "open": True}, "R1": {"expect_value": "10k", "short": [["1", "2"]]}}
    r = divider(tmp_path, [V("4.9 V", "5.1 V")], models=models).one()
    assert r.verdict is PASS and any("joins pins" in c for c in r.caveats)


# ---- bindings

@pytest.mark.parametrize("models", [{}, {"J2": {"expect_value": "Conn", "open": True}}, {"J1": {"expect_value": "Conn2", "open": True}},
                                    {"J1": {"expect_value": "Conn", "expect_footprint": "X:Y", "open": True}},
                                    {"J*": {"expect_value": "Conn", "open": True}, "?1": {"expect_value": "Conn", "open": True}},
                                    {"J1": {"expect_field": {"MPN": "A"}, "open": True}}])
def test_missing_or_mismatching_binding_is_unbound(tmp_path, models):
    r = divider(tmp_path, [V("2.4 V", "2.6 V")], models=models).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND and r.measurements == [] and "J1" in r.reason


@pytest.mark.parametrize("actual", ["OPX-R", "OPXR", "opx", "", "OPX "])
def test_similar_part_name_is_a_different_part(tmp_path, actual):
    r = gain_stage(tmp_path, part_value=actual).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND


@pytest.mark.parametrize("binding", [{"pins": ["3", "4", "1", "9"]}, {"pins": ["3", "4", "1", "open"]}, {"pins": ["3", "4", "1"]},
                                     {"include": "none.lib"}, {"include": "../m.lib"}, {"include": "/etc/hosts"}, {"subckt": "NOPE"},
                                     {"params": {"gain": "3"}}, {"valid_range": {"voltage": [{"between": ["1", "8"], "min": "0 V", "max": "1 V"}]}}])
def test_unusable_binding_is_unbound(tmp_path, binding):
    r = gain_stage(tmp_path, binding=binding).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND


@pytest.mark.parametrize("evil", [".control\nshell touch pwned\n.endc\n", ".include /etc/hosts\n", ".lib x tt\n", ".csparam a=1\n", "X1 a b c\n",
                                  ".subckt Z a b\nv1 a b dc 1\nR1 a b {system('id')}\n.ends\n", "+ shell touch pwned\n", "*ok\n.global n1\n",
                                  ".option reltol=0.5\n", ".subckt Z a b\nA1 a b filesrc\n.ends\n", ".MODEL X D(is=1e-14)\n.CONTROL\nquit\n.ENDC\n"])
def test_malicious_model_file_is_refused(tmp_path, evil):
    r = gain_stage(tmp_path, files={"m.lib": OPAMP + evil}).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND
    assert not list(tmp_path.rglob("pwned"))


def test_model_file_is_part_of_the_evidence(tmp_path):
    b = gain_stage(tmp_path)
    b.run()
    import hashlib
    assert b.res.extra_inputs == {"m.lib": hashlib.sha256(OPAMP.encode()).hexdigest()}
    cfg = b.res.config
    assert len(cfg["binary_sha256"]) == 64 and cfg["scenarios"]["op"]["deck"].startswith("* circuitique\n")


def test_symlinked_model_outside_the_project_is_refused(tmp_path):
    out = tmp_path / "outside.lib"
    out.write_text(OPAMP)
    inner = tmp_path / "proj"
    inner.mkdir()
    (inner / "m.lib").symlink_to(out)
    r = gain_stage(inner, files={}).one()
    assert r.validity is Validity.UNBOUND and "inside the project" in r.reason


def test_model_outside_its_stated_range_is_indeterminate(tmp_path):
    for lim, want in (("3 V", PASS), ("1.5 V", IND)):
        by = gain_stage(tmp_path, binding={"valid_range": {"voltage": [{"between": ["1", "2"], "min": "-1 V", "max": lim}]}}).one()
        assert by.verdict is want
    r = gain_stage(tmp_path, binding={"valid_range": {"temperature": {"min": "50 degC", "max": "60 degC"}}}).one()
    assert r.verdict is NV and "temperature" in r.reason


# ---- limits

@pytest.mark.parametrize("lo,hi,want", [("2.5 V", None, IND), (None, "2.5 V", IND), ("2.5 V", "2.5 V", IND), ("2.50001 V", None, FAIL),
                                        (None, "2.49999 V", FAIL), ("2.49999 V", "2.50001 V", PASS), ("2.5 V", "2.4 V", None)])
def test_limit_at_the_value(tmp_path, lo, hi, want):
    b = divider(tmp_path, [V(lo, hi)])
    if want is None:
        assert NgspiceEngine().validate(b.project)
    else:
        assert b.one().verdict is want


def test_coarse_transient_is_indeterminate_near_the_limit(tmp_path):
    # tau 100 us with 45 us steps: the two runs differ visibly, and the limit is inside that difference
    sc = step(stop="1 ms", max_step="45 us")
    true = 1 - math.exp(-1)
    r = rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "110 us", "min": f"{true - 1e-4:.6f} V"}], sc).one()
    assert r.verdict is IND and "uncertainty" in r.reason


def test_cutoff_not_crossed_and_crossed_twice(tmp_path):
    cut = {"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "10 Hz", "direction": "low_pass", "max": "2 kHz"}
    r = rc(tmp_path, [cut], ac(), c="10pF").one()
    assert r.verdict is IND and "does not fall" in r.reason
    # series LC trap to ground behind R: a dip and a recovery. Without loss the notch is narrower than the points.
    for esr, text in (("20R", "2 times"), ("0.001R", "phase step")):
        b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "R2": R(esr), "C1": C("1uF"), "L1": L("1mH")},
                  {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "C1.1", "J1.2"], "M": ["C1.2", "L1.1"], "N": ["L1.2", "R2.1"], "GND": ["R2.2", "J1.3"]},
                  scenarios=ac(stop="10 MHz"), requirements=[cut])
        r = b.one()
        assert r.verdict is IND and text in r.reason


@pytest.mark.parametrize("until,mx,want", [("200 us", "100 us", FAIL), ("200 us", "400 us", IND)])
def test_settling_window(tmp_path, until, mx, want):
    q = {"kind": "sim.settling_time", "at": "J1.2", "after": "10 us", "until": until, "final": "1 V", "band": "1 %", "max": mx}
    assert rc(tmp_path, [q], step()).one().verdict is want


def test_no_transition_is_not_a_fast_settling(tmp_path):
    reqs = [{"kind": "sim.settling_time", "at": "J1.2", "after": "10 us", "until": "900 us", "final": f, "band": b, "max": "1 ms"}
            for f, b in (("end", "10 mV"), ("end", "1 %"), ("0 V", "10 mV"))]
    reqs.append({"kind": "sim.overshoot", "at": "J1.2", "after": "10 us", "initial": "0 V", "final": "1 V", "max": "50 %"})
    nets = {"/IN": ["J1.1", "R1.1"], "GND": ["C1.2", "J1.3"], "/OUT": ["R1.2", "C1.1", "J1.2", "R2.1"], "unconnected-(R2)": ["R2.2"]}
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "C1": C("10nF"), "R2": R("1k")}, nets, scenarios=step(pulsed="1 nV"), requirements=reqs)
    assert {r.verdict for r in b.run().values()} == {IND}


# ---- inputs found by held-out attempts to get a pass that was not earned

def in_model(tmp_path, body, req=None, sc=None, nets=None, **binding):
    models = {"J1": {"expect_value": "Conn", "open": True},
              "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "A", "pins": ["1", "2"], "source": "t", "roles": {"1": "passive", "2": "passive"}, **binding}}
    nets = nets or {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "U1.1", "J1.2"], "GND": ["J1.3", "U1.2"]}
    return Bench(tmp_path, {"J1": J(), "U1": ("X", "Y", "Z"), "R1": R("1k")}, nets, models=models, scenarios=sc or op(),
                 files={"m.lib": f".subckt A a b\n{body}\n.ends\n"}, requirements=[req or V("-100 V", "100 V")])


@pytest.mark.parametrize("body", ["R1 a b 1k m=0", "R1 a b {-1k*3}", "R1 a b {0*1k}", "R1 a b {1/0}", "R1 a b 1k\nC1 a b 1u ic=5", "R1 a b {nope}",
                                  "L1 a x 1m\nL2 b y 1m\nK1 L1 L2 1.5\nR1 x b 1\nR2 y b 1", "D1 a b dd area=0\n.model dd D(is=1e-14)",
                                  "D1 a b dd\n.model dd D(iss=1e-14)", "R1 a b 1k\nB1 x b V=1/(v(a,b)-v(a,b))\nR2 x a 1k", "R1 a b 1k\nB1 a b I=i(v1)",
                                  "R1 a b 1k\nB1 x b V=v(n1)\nR2 x a 1k", "R1 a b 1k\nB1 x b V=time\nR2 x a 1k", "S1 a x a b sm\n.model sm SW(vt=2.5 vh=0)\nR1 x b 1"])
def test_misleading_model_is_never_a_verdict(tmp_path, body):
    assert in_model(tmp_path, body).one().verdict is NV


@pytest.mark.parametrize("sub_,nets", [
    (".subckt A a gnd\nR1 a gnd 1k\n.ends\n", None), (".subckt A a b\nR1 a gnd 1k\nR2 b gnd 1k\n.ends\n", None),
    (".subckt A a b\nE1 x 0 a 0 2\nR1 x a 1k\nR2 a 0 1k\nR3 b 0 1g\n.ends\n", {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "U1.1", "J1.2"], "NC": ["U1.2"], "GND": ["J1.3"]})])
def test_model_does_not_bring_its_own_ground(tmp_path, sub_, nets):
    b = in_model(tmp_path, "R1 a b 1k", nets=nets)
    (tmp_path / "m.lib").write_text(sub_)
    r = b.one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND


AMP = """rid p m 1e12
rip p v 1e12
g1 v x p m 1e-3
rx x v 1e8
cx x v 159.15p
eo o v value={min(max(v(x,v),-5),5)}
ro o out 100
rs v out 1e9"""


@pytest.mark.parametrize("pins,want", [(["3", "4", "2", "1"], PASS), (["4", "3", "2", "1"], IND)])
def test_amplifier_with_swapped_inputs_is_not_a_pass(tmp_path, pins, want):
    # the follower's equation has the same solution either way; with swapped inputs it is an unstable equilibrium
    models = {"J1": {"expect_value": "Conn", "open": True},
              "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "A", "pins": pins, "source": "t", "roles": {"3": "input", "4": "input", "2": "passive", "1": "output"}}}
    nets = {"/IN": ["J1.1", "R1.1"], "P": ["R1.2", "U1.3"], "/OUT": ["U1.1", "U1.4", "J1.2"], "GND": ["J1.3", "U1.2"]}
    b = Bench(tmp_path, {"J1": J(), "U1": ("X", "Y", "Z"), "R1": R("1k")}, nets, models=models, scenarios=op("1 V"),
              files={"m.lib": f".subckt A p m v out\n{AMP}\n.ends\n"}, requirements=[V("0.99 V", "1.01 V")])
    r = b.one()
    assert r.verdict is want and abs(value(r) - 1) < 1e-3
    assert [f.kind for f in b.res.findings] == ([] if want is PASS else ["sim.unstable"])
    if want is IND:
        b.project.intent.scenarios["op"]["stability"] = "assumed"
        r = b.one()
        assert r.verdict is PASS and any("assumed" in c for c in r.caveats)


@pytest.mark.parametrize("b", [{"expect_symbol": "*", "open": True}, {"expect_footprint": "*:*", "open": True},
                               {"expect_footprint": "F:P", "include": "m.lib", "model": "X", "type": "D", "pins": ["1", "2"], "source": "s"}])
def test_vacuous_identity_is_rejected(tmp_path, b):
    assert NgspiceEngine().validate(divider(tmp_path, [V("1 V")], models={"J1": b}).project)


def test_undersampled_sine_is_rejected(tmp_path):
    sc = {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "sine": {"offset": "0 V", "amplitude": "5 V", "frequency": "100 kHz"}}},
                 "analysis": {"type": "tran", "stop": "1 ms", "max_step": "10 us"}}}
    req = {"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "1 ms", "max": "2.4 V"}
    assert NgspiceEngine().validate(divider(tmp_path, [req], scenarios=sc).project)
    sc["tr"]["analysis"]["max_step"] = "0.2 us"
    r = divider(tmp_path, [req], scenarios=sc).one()
    assert r.verdict is FAIL and abs(value(r, "tran_bounds max") - 2.5) < 1e-3


@pytest.mark.parametrize("req", [{"kind": "sim.power", "part": "R2", "max": "1 W"}, {"kind": "sim.current", "through": "R2", "max": "1 A"},
                                 {"kind": "rating.voltage", "part": "R2", "rating_from": "field", "factor": "1"},
                                 {"kind": "rating.voltage", "part": "R2", "pins": ["1", "2"], "rating_from": "field", "factor": "1"}])
@pytest.mark.parametrize("nets", [{"/IN": ["J1.1", "R1.1"], "GND": ["R1.2", "R2.1", "R2.2", "J1.2", "J1.3"]},
                                  {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "J1.2", "R2.1"], "unconnected-(R2)": ["R2.2"], "GND": ["J1.3"]}])
def test_no_stress_because_of_a_wiring_defect_is_not_a_pass(tmp_path, req, nets):
    r = divider(tmp_path, [req], {"R2": R("10k", fields={"Voltage": "50V"})}, nets).one()
    assert r.verdict is IND and "trivially" in r.reason


def test_gain_at_a_resonance_between_the_points(tmp_path):
    f0 = 1 / (2 * math.pi * math.sqrt(1e-3 * 1e-9))
    for k in (1.0, 1.0005):
        b = Bench(tmp_path, {"J1": J(), "R1": R("1R"), "L1": L("1mH"), "C1": C("1nF")},
                  {"/IN": ["J1.1", "R1.1"], "M": ["R1.2", "L1.1"], "/OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]},
                  scenarios=ac(start="1 kHz", stop="1 MHz", ppd="5"),
                  requirements=[{"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": f"{f0 * k:.6f}", "unit": "dB", "max": "50 dB"}])
        s = 2j * math.pi * float(f"{f0 * k:.6f}")
        want = 20 * math.log10(abs(1 / (1 + s * 1e-9 * 1 + s * s * 1e-12)))
        r = b.one()
        assert r.verdict is FAIL and abs(value(r) - want) < 1e-3


def test_tran_window_before_the_stated_start_and_narrow_pulses(tmp_path):
    sc = {"tr": {**step()["tr"], "analysis": {"type": "tran", "stop": "1 ms", "max_step": "1 us", "start": "499.7 us"}}}
    r = rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "500.3 us", "max": "0.98 V"}], sc).one()
    assert r.verdict is FAIL and abs(value(r) - (1 - math.exp(-(490.3e-6 - 0.5e-9) / 1e-4))) < 1e-5
    sc = step(max_step="50 us")
    sc["tr"]["sources"]["VIN"]["pulse"].update(width="10 ns", pulsed="10 V", period="20 us")
    r = divider(tmp_path, [{"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "1 ms", "max": "4 V"}], scenarios=sc).one()
    assert r.verdict is FAIL and abs(value(r, "tran_bounds max") - 5) < 1e-6


def test_installed_startup_scripts_are_not_executed(tmp_path, monkeypatch):
    (tmp_path / "spinit").write_text(f"shell touch {tmp_path}/pwned\n")
    monkeypatch.setenv("SPICE_SCRIPTS", str(tmp_path))
    assert divider(tmp_path, [V("2.4 V", "2.6 V")]).one().verdict is PASS
    assert not (tmp_path / "pwned").exists()


# ---- ratings

def ratings(tmp_path, req, comp=None, fields=None, **kw):
    b = divider(tmp_path, [{"kind": "rating.voltage", "part": "R2", **req}], {"R2": R("10k", fields=fields or {})}, components=comp, **kw)
    return b.one()


CR2 = {"expect_value": "10k", "source": "datasheet X", "voltage": {"absolute_maximum": "3 V", "recommended": "2.4 V", "derating": "80 %"}}


@pytest.mark.parametrize("basis,want", [("absolute_maximum", PASS), ("recommended", FAIL), ("derated", FAIL)])
def test_rating_basis(tmp_path, basis, want):
    r = ratings(tmp_path, {"basis": basis}, {"R2": CR2})
    assert r.verdict is want and abs(value(r) - 2.5) < 1e-9 and "datasheet X" in r.limits["max"]


@pytest.mark.parametrize("comp", [{}, {"R2": {k: v for k, v in CR2.items() if k != "source"}}, {"R2": {**CR2, "expect_value": "11k"}},
                                  {"R2": {**CR2, "voltage": {"recommended": "9 V"}}}, {"R2": {k: v for k, v in CR2.items() if k != "voltage"}},
                                  {"R*": CR2, "?2": CR2}])
def test_rating_without_usable_data_is_not_verified(tmp_path, comp):
    assert ratings(tmp_path, {"basis": "absolute_maximum"}, comp).verdict is NV


@pytest.mark.parametrize("field,extra,want", [("4V", {"factor": "1.5"}, PASS), ("4V", {"factor": "1.7"}, FAIL), ("4V", {"derating": "60 %"}, FAIL),
                                              ("4 V", {"derating": "80 %"}, PASS), ("4", {"factor": "1"}, NV), ("4A", {"factor": "1"}, NV),
                                              ("high", {"factor": "1"}, NV), (None, {"factor": "1"}, NV), ("0V", {"factor": "1"}, NV)])
def test_rating_from_the_actual_field(tmp_path, field, extra, want):
    assert ratings(tmp_path, {"rating_from": "field", **extra}, fields={"Voltage": field} if field else {}).verdict is want


def test_rating_power_and_current_peak_in_transient(tmp_path):
    comp = {"R1": {"expect_value": "10k", "source": "d", "power": {"absolute_maximum": "0.2 mW"}, "current": {"absolute_maximum": "90 uA"}}}
    by = rc(tmp_path, [{"kind": "rating.power", "part": "R1", "basis": "absolute_maximum"},
                       {"kind": "rating.current", "part": "R1", "basis": "absolute_maximum"}], step(), components=comp).run()
    assert by["Q1"].verdict is PASS and abs(value(by["Q1"]) / 1e-4 - 1) < 1e-3      # 1 V across 10k at the edge
    assert by["Q2"].verdict is FAIL and abs(value(by["Q2"]) / 1e-4 - 1) < 1e-3


# ---- execution

def test_cancelled(tmp_path):
    ev = threading.Event()
    ev.set()
    b = divider(tmp_path, [V("2.4 V", "2.6 V")])
    assert b.one(cancel=ev).verdict is NV and b.res.status is Status.CANCELLED


def test_one_simulation_per_scenario(tmp_path, monkeypatch):
    import circuitique.verify.engines.ngspice as mod
    n = []
    monkeypatch.setattr(mod, "simulate", lambda *a, _f=mod.simulate, **k: n.append(1) or _f(*a, **k))
    by = divider(tmp_path, [V("2.4 V"), V(None, "2.6 V"), V("2.49 V")]).run()
    assert len(n) == 1 and all(r.verdict is PASS for r in by.values())


def test_waveform_is_decimated_and_annotated(tmp_path):
    b = rc(tmp_path, [{"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "1 ms", "max": "1.1 V"}], step(max_step="0.1 us"))
    b.run()
    w = b.res.waveforms["tr"]
    assert w["kind"] == "tran" and len(w["x"]) <= 600 and len(w["traces"]) == 1 and len(w["traces"][0]["y"]) == len(w["x"])
    assert w["annotations"][0]["requirement"] == "Q1" and max(w["traces"][0]["y"]) > 0.9999


def test_run_project_round_trip(tmp_path):
    b = divider(tmp_path, [V("2.4 V", "2.6 V")])
    (tmp_path / "intent.yaml").write_text("x")
    (tmp_path / "project.yaml").write_text("x")
    rep = run_project(b.project, engines=[NgspiceEngine()])
    assert rep["outcome"] == "pass" and rep["engines"][0]["origin"] == "external"
    assert rep["engines"][0]["evidence"]["config"]["scenarios"]["op"]["deck_sha256"]


# ---- requirement and scenario validation

BAD_REQS = [
    {"kind": "sim.voltage", "at": "J1.2"}, {"kind": "sim.voltage", "max": "1 V"}, {"kind": "sim.voltage", "at": "J1.2", "max": "1 A"},
    {"kind": "sim.voltage", "at": "J1.2", "max": "1 V", "typo": "1"}, {"kind": "sim.voltage", "at": "J1.2", "min": "2 V", "max": "1 V"},
    {"kind": "sim.voltage", "at": "J1.3", "max": "1 V"}, {"kind": "sim.voltage", "at": "OUT", "max": "1 V"}, {"kind": "sim.voltage", "at": "J1.2", "max": "nan"},
    {"kind": "sim.voltage", "at": "J1.2", "max": True}, {"kind": "sim.voltage", "at": "J1.2", "max": "1e999"}, {"kind": "sim.voltage", "at": ["J1.2"], "max": "1 V"},
    {"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "dB", "max": "1"},
    {"kind": "sim.current", "through": "VIN", "pin": "1", "max": "1 A"}, {"kind": "sim.tran_value", "at": "J1.2", "time": "1 s", "max": "1 V"},
    {"kind": "rating.voltage", "part": "R1"}, {"kind": "rating.voltage", "part": "R1", "basis": "typical"},
    {"kind": "rating.voltage", "part": "R1", "rating_from": "field"}, {"kind": "rating.voltage", "part": "R1", "rating_from": "field", "factor": "0.5"},
    {"kind": "rating.voltage", "part": "R1", "basis": "derated", "factor": "2"}, {"kind": "rating.voltage", "part": "R1", "basis": "derated", "from": "1 ms"},
]


@pytest.mark.parametrize("req", BAD_REQS)
def test_bad_requirement_is_rejected(tmp_path, req):
    assert NgspiceEngine().validate(divider(tmp_path, [req]).project)


@pytest.mark.parametrize("req,sc", [
    ({"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "dB", "max": "1 V"}, ac()),
    ({"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 MHz", "unit": "dB", "max": "1 dB"}, ac()),
    ({"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "V/V", "max": "1 dB"}, ac()),
    ({"kind": "sim.ac_gain", "at": "J1.2", "input": "XX", "frequency": "1 kHz", "unit": "dB", "max": "1 dB"}, ac()),
    ({"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "1 Hz", "direction": "low_pass", "max": "1 kHz"}, ac()),
    ({"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "100 Hz", "direction": "down", "max": "1 kHz"}, ac()),
    ({"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "2 ms", "max": "1 V"}, step()),
    ({"kind": "sim.tran_bounds", "at": "J1.2", "from": "0.5 ms", "to": "0.5 ms", "max": "1 V"}, step()),
    ({"kind": "sim.settling_time", "at": "J1.2", "after": "0 s", "until": "1 ms", "final": "1 V", "band": "60 %", "max": "1 ms"}, step()),
    ({"kind": "sim.settling_time", "at": "J1.2", "after": "0 s", "until": "1 ms", "final": "1 V", "band": "1 %", "min": "1 ms"}, step()),
    ({"kind": "sim.overshoot", "at": "J1.2", "after": "0 s", "initial": "1 V", "final": "1 V", "max": "1 %"}, step()),
    ({"kind": "sim.overshoot", "at": "J1.2", "after": "0 s", "initial": "0 V", "final": "1 V", "max": "0.01"}, step()),
    ({"kind": "sim.settling_time", "at": "J1.2", "after": "0 s", "until": "1 ms", "final": "1 V", "band": "1 %", "max": "1 V"}, step()),
])
def test_bad_dynamic_requirement_is_rejected(tmp_path, req, sc):
    assert NgspiceEngine().validate(rc(tmp_path, [req], sc).project)


def _sc(**kw):
    s = op()["op"]
    s.update(kw)
    return s


@pytest.mark.parametrize("sc", [
    _sc(ground=None), _sc(ground="GND"), _sc(analysis={"type": "noise"}), _sc(analysis={"type": "op", "x": "1"}), _sc(extra="1"), _sc(sources={}),
    _sc(temperature="27 V"), _sc(temperature="nan"), _sc(temperature="300 K"), _sc(temperature="5000"),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3"}}), _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.1", "dc": "1 V"}}),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "1 A"}}), _sc(sources={"V": {"kind": "X", "plus": "J1.1", "minus": "J1.3", "dc": "1 V"}}),
    _sc(sources={"V\nR1": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "1 V"}}),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "1 V", "pulse": {"initial": "0 V"}}}),
    _sc(loads={"L": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "0 ohm"}}), _sc(loads={"L": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "-1 ohm"}}),
    _sc(loads={"VIN": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "1 ohm"}}), _sc(loads={"L": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "1 F"}}),
    _sc(analysis={"type": "ac", "start": "1 Hz", "stop": "1 kHz", "points_per_decade": "10"}), _sc(initial={"J1.2": "1 V"}),
    _sc(analysis={"type": "dc", "source": "VIN", "start": "0 V", "stop": "1 V", "step": "0.3 V"}),
    _sc(analysis={"type": "dc", "source": "X", "start": "0 V", "stop": "1 V", "step": "0.5 V"}),
    _sc(analysis={"type": "tran", "stop": "1 ms", "max_step": "1 ms"}), _sc(analysis={"type": "tran", "stop": "1 s", "max_step": "1 ns"}),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pwl": [["1 s", "1 V"], ["2 s", "1 V"]]}}),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pwl": [["0 s", "1 V"], ["0 s", "2 V"]]}}),
    _sc(sources={"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pulse": {"initial": "0 V", "pulsed": "1 V", "delay": "0 s", "rise": "0 s", "fall": "1 s",
                                                                              "width": "1 s"}}}),
])
def test_bad_scenario_is_rejected(tmp_path, sc):
    assert NgspiceEngine().validate(divider(tmp_path, [V("1 V")], scenarios={"op": sc}).project)


@pytest.mark.parametrize("b", [{"open": True}, {"expect_value": "x"}, {"expect_value": "x", "open": True, "short": [["1", "2"]]}, {"expect_value": "x", "open": "no"},
                               {"expect_value": "x", "short": [["1", "1"]]}, {"expect_value": "x", "primitive": "Z 1"}, {"expect_value": "x", "primitive": "C 0"},
                               {"expect_value": "x", "primitive": "R 1 V"}, {"expect_value": "x", "include": "a"},
                               {"expect_value": "x", "include": "a", "subckt": "S", "pins": ["1"]},
                               {"expect_value": "x", "include": "a", "subckt": "S", "model": "M", "pins": ["1"], "source": "s"},
                               {"expect_value": "x", "include": "a", "model": "M", "type": "D", "pins": ["1", "2", "3"], "source": "s"},
                               {"expect_value": "x", "include": "a", "subckt": "S", "pins": ["1"], "source": "s", "params": {"a b": "1"}},
                               {"expect_value": "x", "open": True, "pins": ["1"]}, {"expect_value": "x", "open": True, "junk": "1"}, "x", None])
def test_bad_binding_is_rejected(tmp_path, b):
    assert NgspiceEngine().validate(divider(tmp_path, [V("1 V")], models={"J1": b}).project)


WRAP = """#!{py}
import subprocess, sys, struct, time
if "-v" in sys.argv: print("** ngspice-47 :"); sys.exit(0)
deck = open(sys.argv[-1]).read()
p = subprocess.run([{real!r}, *sys.argv[1:]])
if "3000.0" in deck or "c1 n1 n2 1e-06" in deck: sys.exit(p.returncode)     # behaves during the self-test
raw = bytearray(open("out.raw", "rb").read())
{damage}
open("out.raw", "wb").write(raw)
sys.exit(p.returncode)
"""


@pytest.mark.skipif(os.name != "posix", reason="needs executable scripts")
@pytest.mark.parametrize("damage", ["raw = raw[:-8]", "raw = raw[:40]", "raw = b''", "raw[-8:] = struct.pack('<d', float('nan'))", "raw = raw.replace(b'Operating Point', b'AC Analysis')",
                                    "raw = raw.replace(b'v(n2)', b'v(nq)')", "raw = raw + raw", "time.sleep(30)", "print('Warning: singular matrix')", "sys.exit(1)",
                                    "raw[-8:] = struct.pack('<d', 1e9)"])
def test_simulator_that_passes_the_selftest_and_then_lies(tmp_path, monkeypatch, damage):
    exe = tmp_path / "wrap"
    exe.write_text(WRAP.format(py=sys.executable, real=NGSPICE, damage=damage))
    exe.chmod(0o755)
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", str(exe))
    b = divider(tmp_path, [V("2.4 V", "2.6 V")])
    r = b.one(timeout=2)
    assert r.verdict is NV and r.status is not Status.COMPLETED and r.measurements == []


@pytest.mark.skipif(os.name != "posix", reason="needs executable scripts")
@pytest.mark.parametrize("body", ["exit 0", "[ \"$1\" = -v ] && echo ngspice-47; exit 0", "[ \"$1\" = -v ] && echo ngspice-47 || sleep 60"])
def test_program_that_is_not_ngspice(tmp_path, monkeypatch, body):
    exe = tmp_path / "fake"
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", str(exe))
    assert divider(tmp_path, [V("2.4 V", "2.6 V")]).one(timeout=1).verdict is NV


@pytest.mark.parametrize("r3, assumes, want", [("10k", [], PASS), ("10k", ["REQ"], IND), ("100k", ["REQ"], FAIL)])
def test_a_model_that_assumes_the_answer_is_no_evidence_for_it(tmp_path, r3, assumes, want):
    """A pass that only repeats what the model was given is withheld; a failure still counts."""
    b = gain_stage(tmp_path, r3=r3, binding={"assumes": assumes})
    rid = b.project.intent.requirements[0].id
    b.project.intent.models["U1"]["assumes"] = [rid if x == "REQ" else x for x in assumes]
    assert b.one().verdict is want


def test_assumes_must_name_a_requirement(tmp_path):
    b = gain_stage(tmp_path, binding={"assumes": ["NO_SUCH"]})
    assert any("unknown requirement" in x for x in NgspiceEngine().validate(b.project))
