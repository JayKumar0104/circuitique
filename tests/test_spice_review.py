"""Passes that were not earned, found by independent review. Every expectation is a closed form or a stability criterion worked out here."""
import cmath
import math
import random

import pytest

from circuitique.verify.model import Requirement, Status, Validity, Verdict
from circuitique.verify.spice import crosscheck
from circuitique.verify.spice.bindings import parse_binding
from circuitique.verify.spice.deck import build_deck, netlist_flags, stated_value
from circuitique.verify.spice.measure import judge, measure
from circuitique.verify.spice.models import ModelError, read_model
from circuitique.verify.spice.simulate import simulate
from circuitique.verify.engines.ngspice import NgspiceEngine
from test_spice_support import DIV_NETS, NGSPICE, Bench, C, J, L, R, ac, divider, needs_ngspice, op, rc, step, value

PASS, FAIL, NV, IND = Verdict.PASS, Verdict.FAIL, Verdict.NOT_VERIFIED, Verdict.INDETERMINATE
JB = {"expect_value": "Conn", "open": True}
# single pole amplifier on a 0 / 5 V supply: GBW = 1e-3 / (2 pi 159.15 pF) = 1 MHz, 100 ohm output resistance
OPA = """.subckt OPA p m vp vn out
rid p m 1e12
ricm p vn 1e12
rq vp vn 50k
g1 vn x p m 1e-3
rx x vn 1e8
cx x vn {cx}
eh hi vn vp vn 1
dh x hi dc
dl vn x dc
eo o vn value={{min(max(v(x,vn),0.025),v(vp,vn)-0.025)}}
ro o out 100
.model dc D(is=1e-14 n=0.1)
.ends
"""


# what the data sheets say about the pins, stated in the bindings: the symbols here have no pin types
OPA_ROLES = {"3": "input", "4": "input", "5": "supply", "2": "ground", "1": "output"}
TWO_ENDS = {"1": "passive", "2": "passive"}


def amp(tmp_path, inp, inn, reqs, sc, parts=None, nets=None, gbw=1e6):
    """Non-inverting amplifier, gain 2 (R2 = R3 = 10k); swapped inputs make the same equation an unstable equilibrium."""
    models = {"J*": JB, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "OPA", "pins": ["3", "4", "5", "2", "1"], "source": "t", "roles": OPA_ROLES,
                               "valid_range": {"voltage": [{"between": ["5", "2"], "min": "1.8 V", "max": "6 V"}]}}}
    nets = nets or {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "C1.2", "R3.2"], "IN": ["J1.2", "R1.1"], "A": ["R1.2", "U1." + inp, "C1.1"],
                    "FB": ["U1." + inn, "R2.1", "R3.1"], "OUT": ["U1.1", "R2.2", "J2.1"]}
    parts = parts or {"R1": R("10k"), "R2": R("10k"), "R3": R("10k"), "C1": C("10nF")}
    return Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("X", "Y", "Z"), **parts}, nets, models=models, scenarios={"s": sc}, requirements=reqs,
                 files={"m.lib": OPA.format(cx=repr(1e-3 / (2 * math.pi * gbw)))})


def supplied(analysis, **sig):
    return {"ground": "J1.3", "sources": {"V": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                          "S": {"kind": "V", "plus": "J1.2", "minus": "J1.3", **sig}}, "analysis": analysis}


# ---- 4: the state a result rests on must be one the circuit stays in

@needs_ngspice
@pytest.mark.parametrize("pins,want", [(("3", "4"), PASS), (("4", "3"), IND)])
@pytest.mark.parametrize("sig,analysis,req", [
    ({"dc": "1 V"}, {"type": "tran", "stop": "1 s", "max_step": "1 ms"}, {"kind": "sim.tran_bounds", "from": "0 s", "to": "1 s", "min": "1.95 V", "max": "2.05 V"}),
    ({"pulse": {"initial": "0.5 V", "pulsed": "1 V", "delay": "1 ms", "rise": "5 ms", "fall": "1 ms", "width": "10 s"}},
     {"type": "tran", "stop": "1 s", "max_step": "1 ms"}, {"kind": "sim.tran_value", "time": "0.9 s", "min": "1.95 V", "max": "2.05 V"}),
    ({"pulse": {"initial": "0.5 V", "pulsed": "1 V", "delay": "1 ms", "rise": "5 ms", "fall": "1 ms", "width": "10 s"}},
     {"type": "tran", "stop": "1 s", "max_step": "1 ms"}, {"kind": "sim.settling_time", "after": "1 ms", "until": "1 s", "final": "2 V", "band": "2 %", "max": "0.5 s"}),
    ({"dc": "1 V"}, {"type": "dc", "source": "S", "start": "1 V", "stop": "1.2 V", "step": "0.01 V"},
     {"kind": "sim.dc_sweep_bounds", "from": "1 V", "to": "1.2 V", "min": "1.95 V", "max": "2.45 V"}),
    ({"dc": "1 V", "ac": "1 V"}, {"type": "ac", "start": "1 Hz", "stop": "100 kHz"},
     {"kind": "sim.ac_gain", "input": "S", "frequency": "10 Hz", "unit": "V/V", "min": "1.9", "max": "2.1"})])
def test_an_unstable_equilibrium_is_not_a_result(tmp_path, pins, want, sig, analysis, req):
    r = amp(tmp_path, *pins, [{"at": "J2.1", **req}], supplied(analysis, **sig)).one()
    assert r.verdict is want and ("stable" in r.reason) == (want is IND), r.reason


def largest_root(c2, c1, c0):
    """Largest real part of the roots of s^3 + c2 s^2 + c1 s + c0 (Durand-Kerner)."""
    z = [abs(c0) ** (1 / 3) * cmath.exp(1j * (0.4 + 2.1 * i)) for i in range(3)]
    for _ in range(500):
        for i in range(3):
            f = ((z[i] + c2) * z[i] + c1) * z[i] + c0
            for j in range(3):
                f /= z[i] - z[j] if j != i else 1
            z[i] -= f
    return max(x.real for x in z)


@needs_ngspice
@pytest.mark.parametrize("gbw,cl,cin", [(1e6, 1e-9, 1e-13), (1e6, 1e-7, 1e-10), (1e8, 1e-10, 5e-12), (1e9, 2e-11, 2e-13), (1e10, 1e-11, 5e-14)])
def test_oscillating_follower(tmp_path, gbw, cl, cin):
    # follower: integrator 2 pi GBW, output pole 100 ohm with CL, feedback pole 10 kohm with Cin
    p1, p2 = 1 / (100 * cl), 1 / (1e4 * cin)
    stable = largest_root(p1 + p2, p1 * p2, 2 * math.pi * gbw * p1 * p2) < 0
    nets = {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "C2.2", "C3.2"], "IN": ["J1.2", "R1.1"], "A": ["R1.2", "U1.3"], "FB": ["U1.4", "R2.1", "C2.1"],
            "OUT": ["U1.1", "R2.2", "C3.1", "J2.1"]}
    parts = {"R1": R("10k"), "R2": R("10k"), "C2": C(f"{cin * 1e12:g}p"), "C3": C(f"{cl * 1e12:g}p")}
    r = amp(tmp_path, "3", "4", [{"kind": "sim.voltage", "at": "J2.1", "min": "0.95 V", "max": "1.05 V"}], supplied({"type": "op"}, dc="1 V"), parts, nets, gbw).one()
    assert r.verdict is (PASS if stable else IND) and stable == (gbw == 1e6 and cl == 1e-9)


@needs_ngspice
@pytest.mark.parametrize("l,c,gm", [(1e-6, 100e-12, 0.9e-3), (1e-6, 100e-12, 1.1e-3), (1e-8, 1e-12, 1.1e-3), (1e-8, 1e-12, 3e-3), (1e-7, 1e-11, 1.1e-3), (1e-7, 1e-11, 0.9e-3), (1e-6, 100e-12, 1.005e-3),
                                    (1e-6, 100e-12, 0.995e-3), (1e-8, 1e-12, 0.99e-3), (1e-4, 1e-8, 0.98e-3), (1e-3, 1e-6, 1.02e-3)])
def test_lc_tank_with_negative_resistance(tmp_path, l, c, gm):
    # parallel L, C, 1 kohm and -1/gm: grows exactly if gm > 1 mS, whatever the frequency (16 MHz to 1.6 GHz here)
    b = Bench(tmp_path, {"J1": J(), "L1": L(f"{l * 1e9:.0f}n"), "C1": C(f"{c * 1e12:.0f}p"), "R1": R("1k"), "R2": R("1k"), "U1": ("X", "Y", "Z")},
              {"IN": ["J1.1", "R2.1"], "T": ["L1.1", "C1.1", "R1.1", "U1.1", "J1.2"], "M": ["R2.2", "L1.2", "C1.2", "R1.2", "U1.2"], "GND": ["J1.3"]},
              models={"J1": JB, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "NEG", "pins": ["1", "2"], "source": "t", "roles": TWO_ENDS}},
              scenarios=op("1 V", loads={"RL": {"kind": "R", "a": "R2.2", "b": "J1.3", "value": "1 kohm"}}),
              requirements=[{"kind": "sim.voltage", "at": "net:M", "min": "0.49 V", "max": "0.51 V"}],
              files={"m.lib": f".subckt NEG a b\ng1 a b b a {gm!r}\nr1 a b 1e9\n.ends\n"})
    assert b.one().verdict is (PASS if gm < 1e-3 else IND)


@needs_ngspice
@pytest.mark.parametrize("pwl,want", [([["0 s", "0 V"], ["1 s", "0.2 V"]], PASS), ([["0 s", "0 V"], ["1 s", "1 V"]], IND),
                                      ([["0 s", "0 V"], ["4 s", "0 V"], ["5 s", "1 V"], ["6 s", "1 V"], ["7 s", "0 V"]], IND)])
def test_stability_is_checked_along_the_transient(tmp_path, pwl, want):
    # 1 kohm to 0.5 V, and a conductance of -3 mS * control to the same 0.5 V: 0.5 V solves the circuit always, and repels it once the
    # control exceeds 1/3. The numerical solution sits on it exactly. In the third case it repels only between 4.3 s and 6.7 s.
    sc = {"ground": "J1.3", "sources": {"B": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0.5 V"}, "S": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "pwl": pwl}},
          "analysis": {"type": "tran", "stop": "20 s", "max_step": "20 ms"}}
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": C("10nF"), "U1": ("X", "Y", "Z")},
              {"IN": ["J1.1", "R1.1"], "A": ["R1.2", "C1.1", "U1.1"], "CTL": ["J1.2", "U1.3"], "GND": ["J1.3", "C1.2", "U1.2"]},
              models={"J1": JB, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "N", "pins": ["1", "2", "3"], "source": "t", "roles": {**TWO_ENDS, "3": "input"}}}, scenarios={"s": sc},
              files={"m.lib": ".subckt N a b c\nb1 a b i=-3e-3*(v(a,b)-0.5)*v(c,b)\nr1 a b 1e12\nr2 c b 1e9\n.ends\n"},
              requirements=[{"kind": "sim.tran_value", "at": "net:A", "time": "15 s", "min": "0.45 V", "max": "0.55 V"}])
    r = b.one()
    assert r.verdict is want and ("is not stable" in r.reason) == (want is IND), r.reason


@needs_ngspice
def test_a_correct_buffer_at_a_high_impedance_is_stable(tmp_path):
    nets = {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "C1.2"], "IN": ["J1.2", "R1.1"], "A": ["R1.2", "U1.3", "C1.1"], "OUT": ["U1.1", "U1.4", "J2.1"]}
    r = amp(tmp_path, "3", "4", [{"kind": "sim.voltage", "at": "J2.1", "min": "1.9 V", "max": "2.1 V"}], supplied({"type": "op"}, dc="2 V"), {"R1": R("1G"), "C1": C("0.5p")}, nets).one()
    assert r.verdict is PASS


# ---- 5: the reference of a cutoff is a pass band

def cutoff(ref, **kw):
    return {"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": ref, "direction": "low_pass", **kw}


@needs_ngspice
def test_cutoff_needs_a_level_and_a_flat_reference(tmp_path):
    # 10k / 10n behind a 10 Mohm : 1 kohm divider: -80 dB, cutoff of 1 kohm with 10 nF at 15.9 kHz
    b = Bench(tmp_path, {"J1": J(), "R1": R("10M"), "R2": R("1k"), "C1": C("10nF")}, {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "C1.1", "J1.2"], "GND": ["R2.2", "C1.2", "J1.3"]},
              scenarios=ac(), requirements=[cutoff("10 Hz", min="15 kHz", max="17 kHz"), cutoff("10 Hz", min="15 kHz", max="17 kHz", min_reference="-90 dB"),
                                            cutoff("10 Hz", min="1 Hz", max="17 kHz", min_reference="-70 dB")])
    by = b.run()
    assert [by[f"Q{i}"].verdict for i in (1, 2, 3)] == [IND, PASS, IND] and "-80.0 dB" in by["Q1"].reason
    assert abs(value(by["Q2"]) * 2 * math.pi * 1e-8 / (1 / 1e3 + 1 / 1e7) - 1) < 1e-3


@needs_ngspice
def test_cutoff_from_the_slope(tmp_path):
    # corner at 1592 Hz; at 10 kHz the response falls by 6 dB per octave and is not a reference
    by = rc(tmp_path, [cutoff("10 kHz", min="1 Hz"), cutoff("10 kHz", min="50 kHz"), cutoff("10 Hz", min="1.5 kHz")], ac()).run()
    assert [by[f"Q{i}"].verdict for i in (1, 2, 3)] == [IND, FAIL, PASS]      # 14 kHz computed, the true corner is lower still


# ---- 6: magnitude of a current

@needs_ngspice
def test_current_without_a_pin_is_a_magnitude(tmp_path):
    # 5 V against 12 V over 10 ohm: 700 mA flow INTO the 5 V source
    sc = op(sources={"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}, "VX": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "12 V"}})
    q = lambda **kw: {"kind": "sim.current", **kw}
    by = Bench(tmp_path, {"J1": J(), "R1": R("10")}, {"IN": ["J1.1", "R1.1"], "X": ["R1.2", "J1.2"], "GND": ["J1.3"]}, scenarios=sc,
               requirements=[q(through="VIN", max="10 mA"), q(through="R1", max="10 mA"), q(through="VIN", sign="signed", max="10 mA"), q(through="R1", pin="1", max="10 mA"),
                             q(through="R1", pin="2", max="10 mA"), q(through="VIN", min="0.6 A", max="0.8 A")]).run()
    assert [by[f"Q{i}"].verdict for i in range(1, 7)] == [FAIL, FAIL, PASS, PASS, FAIL, PASS]
    assert abs(value(by["Q1"]) - 0.7) < 1e-9 and abs(value(by["Q3"]) + 0.7) < 1e-9


@pytest.mark.parametrize("kw", [{"max": "-1 mA"}, {"min": "0 A"}, {"min": "-1 A"}, {"sign": "negative", "max": "1 A"}, {"pin": "1", "sign": "magnitude", "max": "1 A"}])
def test_meaningless_magnitude_limits_are_rejected(tmp_path, kw):
    assert NgspiceEngine().validate(divider(tmp_path, [{"kind": "sim.current", "through": "R1", **kw}]).project)


def test_blank_limits_are_rejected(tmp_path):
    assert NgspiceEngine().validate(divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": None, "max": "5.1 V"}]).project)


# ---- 8: only KiCad's own mark removes a part

LOADED = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2", "R3.1"], "GND": ["R2.2", "J1.3", "R3.2"]}


@needs_ngspice
@pytest.mark.parametrize("fields,dnp,want", [
    ({}, True, PASS), ({}, False, FAIL), ({"DNP": ""}, False, FAIL), ({"DNP": ""}, True, PASS), ({"DNP": "N"}, False, FAIL), ({"DNP": "1"}, False, NV), ({"DNP": "1"}, True, PASS), ({"dnp": ""}, False, FAIL),
    ({"DNP": "?"}, False, NV), ({"Mount": "SMD"}, False, FAIL), ({"Mount": "SMD"}, True, PASS), ({"Mount": "DNP"}, False, NV), ({"Mount": "no"}, False, NV), ({"Mount": "NF"}, False, NV), ({"FIT": "5"}, False, FAIL),
    ({"Populate": "?"}, False, NV), ({"Placed": "left of U1"}, False, FAIL), ({"Mounted": ""}, True, PASS),
    ({"Populate": "no"}, False, NV), ({"Populate": "no"}, True, PASS), ({"Do Not Populate": "x"}, False, NV), ({"Fitted": "yes"}, True, NV), ({"DNF": "perhaps"}, True, NV)])
def test_population(tmp_path, fields, dnp, want):
    # 10k / 10k, and 1k across the lower one if it is fitted: 2.5 V, or 5 * (10/11) / (10 + 10/11) = 0.417 V
    r = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "2.4 V", "max": "2.6 V"}], {"R3": R("1k", dnp=dnp, fields=fields)}, LOADED).one()
    assert r.verdict is want and (want is not NV or (r.validity is Validity.UNBOUND and "R3" in r.reason))
    if want is FAIL:
        assert abs(value(r) - 5 * (10 / 11) / (10 + 10 / 11)) < 1e-9


def test_kicad_writes_the_mark_without_a_value(tmp_path):
    b = Bench(tmp_path, {"R1": R("1k"), "R2": R("1k")}, {"A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]})
    t = (tmp_path / "x.net").read_text()
    for prop, want in (('(property (name "dnp"))', {"R1"}), ('(property (name "dnp") (value ""))', set()), ('(property (name "DNP"))', set())):      # an empty field states nothing
        (tmp_path / "x.net").write_text(t.replace('(part "R"))', '(part "R")) ' + prop, 1))
        got, notes = netlist_flags(b.project)
        assert got == want and not got.unclear and any("is empty on R1" in n for n in notes) == (not want)


# ---- 15, 16: what the error estimate covers

@needs_ngspice
@pytest.mark.parametrize("r", ["10M", "100M", "1G", "10G"])
def test_gmin_is_part_of_the_uncertainty(tmp_path, r):
    # two equal resistors, and a reverse biased diode with a saturation current of 1 fA on their middle: 5 V - 1 fA * R / 2
    b = Bench(tmp_path, {"J1": J(), "R1": R(r), "R2": R(r), "D1": ("Device", "D", "X1")},
              {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "D1.1", "J1.2"], "GND": ["R2.2", "D1.2", "J1.3"]}, scenarios=op("10 V"),
              models={"J1": JB, "D1": {"expect_value": "X1", "include": "m.lib", "model": "DZ", "type": "D", "pins": ["2", "1"], "source": "t"}},
              files={"m.lib": ".model DZ D(is=1e-15 n=1)\n"}, requirements=[{"kind": "sim.voltage", "at": "J1.2", "min": "1 V", "max": "9 V"}])
    x = b.one()
    want = 5 - 1e-15 * float(r[:-1]) * {"M": 1e6, "G": 1e9}[r[-1]] / 2
    assert x.verdict is PASS and abs(value(x) - want) <= value(x, "numerical uncertainty")


def step_error(tmp_path, kind, r, c, l, amp_, after, stop, max_step):
    """(true error, reported uncertainty) of the step response at ``after`` behind a 1 ns edge, against the closed form."""
    rise, delay = 1e-9, 1e-6
    parts = {"J1": J(), "R1": R(repr(r)), "C1": C(f"{c * 1e12:.9f}p")}
    nets = {"IN": ["J1.1", "R1.1"], "OUT": ["R1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]}
    if l:
        parts["L1"], nets["IN2"], nets["OUT"] = L(f"{l * 1e9:.9f}n"), ["R1.2", "L1.1"], ["L1.2", "C1.1", "J1.2"]
    sc = {"ground": "J1.3", "sources": {"S": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pulse": {"initial": "0", "pulsed": repr(amp_), "delay": repr(delay), "rise": repr(rise),
                                                                                                     "fall": repr(rise), "width": "1000"}}},
          "analysis": {"type": "tran", "stop": repr(stop), "max_step": repr(max_step)}}
    b = Bench(tmp_path, parts, nets, scenarios={"s": sc}, requirements=[{"kind": "sim.tran_value", "at": "J1.2", "time": repr(delay + rise / 2 + after), "min": "0", "max": "1"}])
    d = build_deck(b.design, b.project, "s")
    s = simulate(d, NGSPICE, workdir=str(tmp_path))
    assert s.status is Status.COMPLETED, s.message
    q = b.project.intent.requirements[0]
    fine = measure(q, s)
    unc = judge(fine, measure(q, s, s.coarse), 0.0, None)[3]
    if not l:
        exact = amp_ * (1 - math.exp(-after / (r * c)))
    else:
        a, w0 = r / (2 * l), 1 / math.sqrt(l * c)
        s1, s2 = -a + cmath.sqrt(a * a - w0 * w0), -a - cmath.sqrt(a * a - w0 * w0)
        exact = amp_ * (1 + (s2 * cmath.exp(s1 * after) - s1 * cmath.exp(s2 * after)) / (s1 - s2)).real
    return abs(fine.low - exact), unc


@needs_ngspice
@pytest.mark.parametrize("kind", ["rc", "charge", "rlc"])
def test_the_estimate_covers_the_error_of_closed_forms(tmp_path, kind):
    rng = random.Random(f"estimate {kind}")
    for i in range(12):
        (tmp_path / str(i)).mkdir()
        l = None
        if kind == "rc":
            tau, c = 10 ** rng.uniform(-6, -2), 10 ** rng.uniform(-11, -5)
            r = min(max(tau / c, 1e-2), 1e9)
        elif kind == "charge":          # charges of the order of 1e-14 C and below
            r, c = 10 ** rng.uniform(6, 8), 10 ** rng.uniform(-13.3, -12.3)
        else:
            w, c, q_ = 2 * math.pi * 10 ** rng.uniform(3, 6), 10 ** rng.uniform(-11, -6), 10 ** rng.uniform(-0.4, 1.4)
            l = 1 / (w * w * c)
            r = math.sqrt(l / c) / q_
        tau = r * c if not l else 1 / w
        after = tau * 10 ** rng.uniform(-0.5, 0.9)
        stop = 1e-6 + after * rng.uniform(1.5, 20)
        v = 10 ** rng.uniform(-2, 1) if kind != "charge" else 10 ** rng.uniform(-2.3, -1.3)
        err, unc = step_error(tmp_path / str(i), kind, r, c, l, v, after, stop, stop / 10 ** rng.uniform(1.31, 3.2))
        assert err <= unc, (r, c, l, v, after, stop)


# ---- 17: what a binding may claim

@needs_ngspice
@pytest.mark.parametrize("value_,binding", [
    ("1k", {"expect_symbol": "Device:R", "primitive": "R 10k"}), ("1k", {"expect_footprint": "F:P", "primitive": "R 10k"}), ("10k", {"expect_value": "10k", "primitive": "R 1k"}),
    ("10k 1%", {"expect_value": "10k 1%", "primitive": "R 1k"}), ("10k", {"expect_value": "10k", "primitive": "C 10k"}), ("10k", {"expect_symbol": "Device:R", "open": True}),
    ("10k", {"expect_symbol": "Device:R", "short": [["1", "2"]]}), ("100n", {"expect_value": "100n", "primitive": "R 1k"})])
def test_a_binding_that_replaces_the_actual_value_is_refused(tmp_path, value_, binding):
    r = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "-10 V", "max": "10 V"}], {"R2": R(value_)}, models={"J1": JB, "R2": binding}).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND and "R2" in r.reason


@needs_ngspice
@pytest.mark.parametrize("value_,binding,v", [("10k 1%", {"expect_value": "10k 1%", "primitive": "R 10k"}, 2.5), ("R47", {"expect_value": "R47", "primitive": "R 0.47"}, 5 * 0.47 / 10000.47),
                                              ("PTC", {"expect_value": "PTC", "primitive": "R 10k"}, 2.5), ("10k", {"expect_value": "10k", "open": True}, 5.0)])
def test_a_binding_that_agrees_with_the_value_is_used(tmp_path, value_, binding, v):
    r = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "-10 V", "max": "10 V"}], {"R2": R(value_)}, models={"J1": JB, "R2": binding}).one()
    assert r.verdict is PASS and abs(value(r) - v) < 1e-6


@pytest.mark.parametrize("kind,text,want", [("R", "10k 1%", 1e4), ("R", "4k7/0.1W", 4700.0), ("R", "R47", 0.47), ("C", "100n/50V", 1e-7), ("C", "10nF, X7R", 1e-8), ("R", "NTC", None),
                                            ("C", "100f", None), ("C", "", None), ("R", "600R@100MHz", None)])
def test_stated_value(kind, text, want):
    got = stated_value(kind, text)
    assert got is want if want is None else math.isclose(got, want)


@needs_ngspice
@pytest.mark.parametrize("text", ["100f", "100 f", "1f"])
def test_a_lower_case_unit_is_not_simulated(tmp_path, text):
    r = rc(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "0 V", "max": "6 V"}], op(), c=text).one()
    assert r.verdict is NV and "femto" in r.reason


SPICE = ".title KiCad schematic\nJ1 __J1\nR1 /IN /OUT 10k\nR2 /OUT GND {}\n.end\n"


def x1(tmp_path, r2, text, models=None, excluded=None, scenarios=None, dnp=False):
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R(r2, dnp=dnp)}, DIV_NETS, models=models, scenarios=op() if scenarios is None else scenarios)
    decks = [build_deck(b.design, b.project, n) for n in b.project.intent.scenarios]
    return crosscheck.compare_decks(b.design, b.project, text, decks, excluded or {})


@pytest.mark.parametrize("r2,card,models", [
    ("10k", "10k", None), ("10k0", "10k0", None), ("1F", "x", None), ("10k 1%", "10k 1%", {"R2": {"expect_value": "10k 1%", "primitive": "R 10k"}}),
    ("R47", "R47", {"R2": {"expect_value": "R47", "primitive": "R 0.47"}}), ("0R", "0", None)])
def test_x1_reads_kicads_spellings(tmp_path, r2, card, models):
    n, diff, _, left = x1(tmp_path, r2, SPICE.format(card), {"J1": JB, **(models or {})})
    assert (n, diff, left) == (2, [], []) if r2 != "1F" else left


def test_x1_compares_what_is_simulated(tmp_path):
    assert x1(tmp_path, "10k", SPICE.format("10k"), {"J1": JB, "R2": {"expect_value": "10k", "open": True}})[1]      # left open in the deck
    assert x1(tmp_path, "10k", SPICE.format("10k"), {"J1": JB, "R2": {"expect_value": "10k", "short": [["1", "2"]]}})[1]
    n, diff, _, left = x1(tmp_path, "10k", SPICE.format("10k"), {"J1": JB, "R2": {"expect_symbol": "Device:R", "primitive": "R 1k"}})
    assert not diff and left and n == 1                                                                               # unbound: not simulated
    sc = {**op(), "b": op()["op"]}
    assert x1(tmp_path, "10k", SPICE.format("10k"), scenarios=sc)[:2] == (2, [])


def test_x1_lists_parts_that_kicad_leaves_out(tmp_path):
    cut = SPICE.format("10k").replace("R2 /OUT GND 10k\n", "")
    assert x1(tmp_path, "10k", cut)[1]
    n, diff, remarks, left = x1(tmp_path, "10k", cut, excluded={"R2": "excluded from simulation"})
    assert (n, diff) == (1, []) and "R2" in left[0] and any("R2" in x for x in remarks)
    n, diff, remarks, left = x1(tmp_path, "10k", SPICE.format("10k"), dnp=True)
    assert (n, diff, left) == (1, [], []) and any("R2 (do not populate)" in x for x in remarks)


def test_excluded_parts_of_a_schematic(tmp_path):
    f = tmp_path / "x.kicad_sch"
    sym = '(symbol (lib_id "Device:R") (exclude_from_sim {}) (on_board {}) (dnp {}) (property "Reference" "{}" (at 0 0 0)))'
    f.write_text("(kicad_sch " + sym.format("yes", "yes", "no", "R1") + sym.format("no", "yes", "yes", "R2") + sym.format("no", "no", "no", "R3") + sym.format("no", "yes", "no", "R4") + ")")
    assert crosscheck.excluded_parts([str(f)]) == {"R1": "excluded from simulation", "R2": "do not populate", "R3": "not on the board"}


def test_assumes_is_validated(tmp_path):
    b = divider(tmp_path, [{"id": "Q1", "kind": "sim.voltage", "at": "J1.2", "max": "3 V"}], models={"J1": {**JB, "assumes": ["Q9"]}})
    assert NgspiceEngine().validate(b.project)
    with pytest.raises(Exception):
        parse_binding("J1", {**JB, "assumes": "Q1"})


# ---- 18: ratings and overshoot

def cap(tmp_path, ends, lp="C_Polarized", **kw):
    return Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": ("Device", lp, "22uF", {"fields": {"Voltage": "16V"}})},
                 {"IN": ["J1.1", "R1.1"], "A": ["R1.2", f"C1.{ends[0]}", "J1.2"], "GND": ["J1.3", f"C1.{ends[1]}"]}, scenarios=kw.pop("sc", op("12 V")),
                 requirements=[{"kind": "rating.voltage", "part": "C1", "rating_from": "field", "derating": "80 %", **kw}])


@needs_ngspice
@pytest.mark.parametrize("pins,lp,kw,want", [
    ("12", "C_Polarized", {}, PASS), ("21", "C_Polarized", {}, FAIL), ("21", "C_Polarized_Small_US", {}, FAIL), ("21", "C", {}, PASS), ("21", "C", {"reverse_max": "1 V"}, FAIL),
    ("21", "C_Polarized", {"reverse_max": "13 V"}, PASS), ("21", "C_Polarized", {"pins": ["2", "1"]}, FAIL), ("12", "C_Polarized", {"pins": ["2", "1"]}, PASS),
    ("21", "C_Polarized", {"sc": op("0.4 V")}, PASS), ("21", "C_Polarized", {"sc": op("0.5 V")}, IND), ("21", "C_Polarized", {"sc": op("0.6 V")}, FAIL)])
def test_reverse_voltage_of_a_polarised_capacitor(tmp_path, pins, lp, kw, want):
    r = cap(tmp_path, pins, lp, **kw).one()
    assert r.verdict is want, r.reason


@needs_ngspice
@pytest.mark.parametrize("start", ["0 s", "40 ms"])
def test_a_rating_covers_the_start_of_the_transient(tmp_path, start):
    # 10 ohm, 10 mH, 100 nF: damping 500 /s, 31.6 krad/s; the first peak is 10 V * (1 + exp(-pi * 0.0158)) = 19.5 V
    sc = {"tr": {**step(pulsed="10 V", rise="1 us")["tr"], "analysis": {"type": "tran", "stop": "50 ms", "max_step": "5 us", "start": start}}}
    r = Bench(tmp_path, {"J1": J(), "R1": R("10"), "L1": L("10mH"), "C1": C("100nF", fields={"Voltage": "16V"})},
              {"IN": ["J1.1", "R1.1"], "X": ["R1.2", "L1.1"], "OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["J1.3", "C1.2"]}, scenarios=sc,
              requirements=[{"kind": "rating.voltage", "part": "C1", "rating_from": "field", "derating": "80 %"}]).one()
    z = 10 / 2 * math.sqrt(100e-9 / 10e-3)
    assert r.verdict is FAIL and abs(value(r) - 10 * (1 + math.exp(-math.pi * z / math.sqrt(1 - z * z)))) < 0.01


@needs_ngspice
def test_overshoot_of_a_signal_that_ends_elsewhere(tmp_path):
    # 300 ohm source, 2.7 kohm load: the end value is 4.5 V and the true overshoot of it 15.9 %, of the stated 5 V only 4.3 %
    parts = {"J1": J(), "R1": R("300"), "L1": L("10mH"), "C1": C("100nF"), "R2": R("2.7k")}
    nets = {"IN": ["J1.1", "R1.1"], "X": ["R1.2", "L1.1"], "OUT": ["L1.2", "C1.1", "R2.1", "J1.2"], "GND": ["J1.3", "C1.2", "R2.2"]}
    q = {"kind": "sim.overshoot", "at": "J1.2", "after": "10 us", "initial": "0 V", "max": "5 %"}
    by = Bench(tmp_path, parts, nets, scenarios=step(stop="2 ms", pulsed="5 V"), requirements=[{**q, "final": "5 V"}, {**q, "final": "4.5 V"}, {**q, "final": "4.55 V"}]).run()
    k, b = 1 + 300 / 2700, 10e-3 / 2700 + 300 * 100e-9
    z = b / (2 * math.sqrt(10e-3 * 100e-9 * k))
    want = 100 * math.exp(-math.pi * z / math.sqrt(1 - z * z))
    assert by["Q1"].verdict is IND and by["Q2"].verdict is FAIL and abs(value(by["Q2"]) - want) < 0.02
    assert by["Q3"].verdict is FAIL and abs(value(by["Q3"]) - want) < 0.02      # of the actual step, not of the stated one


# ---- 19: what the scenario itself sets

@needs_ngspice
def test_a_probe_the_scenario_sets_by_itself(tmp_path):
    V = {"kind": "sim.voltage", "min": "-100 V", "max": "100 V"}
    b = divider(tmp_path, [{**V, "at": "J1.1"}, {**V, "at": "R1.1", "min": "4.9 V", "max": "5.1 V"}, {**V, "at": "J1.2"}])
    by = b.run()
    assert [by[f"Q{i}"].verdict for i in (1, 2, 3)] == [IND, IND, PASS] and by["Q1"].validity is Validity.NONE and "scenario itself" in by["Q1"].reason


@needs_ngspice
def test_a_net_that_only_carries_a_load_and_a_capacitor(tmp_path):
    # the resistor's far end is on a net of its own, so the output is 0 V whatever the design should do
    nets = {"/IN": ["J1.1", "R1.1"], "N": ["R1.2"], "/OUT": ["C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]}
    load = {"RL": {"kind": "R", "a": "J1.2", "b": "J1.3", "value": "1 Mohm"}}
    parts = {"J1": J(), "R1": R("1k"), "C1": C("1uF", fields={"Voltage": "16V"})}
    reqs = [{"kind": "sim.voltage", "at": "J1.2", "max": "5.1 V"}, {"kind": "sim.voltage", "at": "J1.2", "min": "1 V"},
            {"kind": "rating.voltage", "part": "C1", "rating_from": "field", "factor": "1"}, {"kind": "sim.power", "part": "R1", "max": "1 mW"}, {"kind": "sim.current", "through": "R1", "max": "1 mA"}]
    by = Bench(tmp_path, parts, nets, scenarios=op(loads=load), requirements=reqs).run()
    assert [by[f"Q{i}"].verdict for i in range(1, 6)] == [IND, FAIL, IND, IND, IND]


# ---- what nothing was evaluated for

@needs_ngspice
def test_validity_is_none_where_nothing_was_evaluated(tmp_path):
    nets = {"GND": ["J1.1", "R1.1", "R2.2", "J1.3"], "/OUT": ["R1.2", "R2.1", "J1.2"]}
    V = {"kind": "sim.voltage"}
    by = divider(tmp_path, [{**V, "at": "J1.2", "max": "3 V"}, {**V, "at": "J1.1", "max": "3 V"}, {**V, "at": "J1.1", "min": "3 V"}], nets=nets).run()
    assert [(by[f"Q{i}"].verdict, by[f"Q{i}"].validity) for i in (1, 2, 3)] == [(IND, Validity.NONE), (IND, Validity.NONE), (FAIL, Validity.VALID)]


# ---- 25: braces

@pytest.mark.parametrize("line", ["R1 a b {1k}{2k}", "R1 a b '1k''2k'", "E1 a b value={v(a,b)}{2}", "R1 a b 1k tc1={0}{1}", "L1 a b {1u}2", ".param q={1}{2}\nR1 a b {q}"])
def test_two_groups_are_not_one_value(line):
    with pytest.raises(ModelError):
        read_model(f".subckt A a b\n{line}\nR9 a b 1k\n.ends\n".encode())


def test_a_node_must_not_name_the_inside_of_a_nested_instance():
    inner = ".subckt I a b\nr1 a n 500\nr2 n b 500\n.ends\n"
    read_model((inner + ".subckt A a b\nx2 a b I\nr9 y.n b 1k\nr8 y.n a 1k\n.ends\n").encode())
    with pytest.raises(ModelError):
        read_model((inner + ".subckt A a b\nx2 a b I\nr9 x2.n b 1\n.ends\n").encode())


# ---- transient details

@needs_ngspice
@pytest.mark.parametrize("dc,want", [("10 V", NV), ("0 V", PASS)])
def test_a_dc_value_beside_a_shape_is_not_the_start_of_the_transient(tmp_path, dc, want):
    # ngspice would start from the 10 V operating point: the capacitor would hold 10 V at time 0. The pulse says 0 V, so the scenario contradicts itself.
    sc = step(stop="1 ms", delay="0.9 ms")
    sc["tr"]["sources"]["VIN"]["dc"] = dc
    r = rc(tmp_path, [{"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "0.5 ms", "min": "-0.001 V", "max": "0.001 V"}], sc).one()
    assert r.verdict is want and ("contradicts its pulse" in r.reason) == (want is NV)


def test_source_shapes_are_evaluated_as_stated():
    from circuitique.verify.spice.scenario import Source
    p = Source("S", "I", "a", "b", shape=("pulse", (0.0, 2.0, 1.0, 1.0, 2.0, 3.0, 10.0)))
    assert [p.at(t) for t in (0, 1, 1.5, 2, 4.9, 5, 6, 7, 8, 11.5)] == pytest.approx([0, 0, 1, 2, 2, 2, 1, 0, 0, 1])
    s = Source("S", "I", "a", "b", shape=("sine", (1.0, 2.0, 0.25, 1.0)))
    assert [s.at(t) for t in (0, 1, 2, 4)] == pytest.approx([1, 1, 3, -1])
    w = Source("S", "I", "a", "b", shape=("pwl", ((0.0, 1.0), (2.0, 3.0))))
    assert [w.at(t) for t in (0, 1, 2, 9)] == [1, 2, 3, 3]


def test_requirement_kinds_know_their_new_parameters(tmp_path):
    bad = [{"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "10 Hz", "direction": "low_pass", "max": "1 kHz", "min_reference": x} for x in ("-60 V", "-300 dB", "low")]
    for r in bad:
        assert NgspiceEngine().validate(rc(tmp_path, [r], ac()).project)
    assert NgspiceEngine().validate(divider(tmp_path, [{"kind": "rating.voltage", "part": "R1", "rating_from": "field", "factor": "1", "reverse_max": "-1 V"}]).project)
    assert Requirement("X", "sim.deck_matches_kicad")


# ---- found by a held-out round of attacks

@needs_ngspice
def test_settling_to_a_plateau_that_is_not_where_the_circuit_rests(tmp_path):
    # 20k / 1000 uF / 100k across the output: 20/21 V at first, 120/121 V after hours
    parts = {"J1": J(), "R1": R("1k"), "C1": C("10nF"), "R2": R("100k"), "C2": C("1000uF"), "R3": R("20k")}
    nets = {"IN": ["J1.1", "R1.1"], "OUT": ["R1.2", "C1.1", "J1.2", "R3.1"], "B": ["R3.2", "C2.1", "R2.1"], "GND": ["J1.3", "C1.2", "C2.2", "R2.2"]}
    q = {"kind": "sim.settling_time", "at": "J1.2", "after": "10 us", "until": "1 ms", "final": "end", "band": "1 %", "max": "100 us"}
    r = Bench(tmp_path, parts, nets, scenarios=step(), requirements=[q]).one()
    assert r.verdict is IND and "come to rest" in r.reason


@needs_ngspice
@pytest.mark.parametrize("q", [{"kind": "sim.overshoot", "initial": "0 V", "final": "1 V", "max": "5 %"}, {"kind": "sim.settling_time", "final": "1 V", "band": "5 %", "max": "20 us"}])
def test_a_window_that_ends_at_the_first_crossing(tmp_path, q):
    # zeta = 0.1, w0 = 1e5 /s: the signal crosses its final value for the first time at (pi - acos(zeta)) / wd and then overshoots by 73 %
    end = 10e-6 + (math.pi - math.acos(0.1)) / (1e5 * math.sqrt(0.99))
    r = Bench(tmp_path, {"J1": J(), "R1": R("20"), "L1": L("1mH"), "C1": C("100nF")}, {"IN": ["J1.1", "R1.1"], "X": ["R1.2", "L1.1"], "OUT": ["L1.2", "C1.1", "J1.2"], "GND": ["J1.3", "C1.2"]},
              scenarios=step(max_step="0.2 us"), requirements=[{"at": "J1.2", "after": "10 us", "until": repr(end), **q}]).one()
    assert r.verdict is IND and "last tenth" in r.reason


@needs_ngspice
@pytest.mark.parametrize("sc", [op(loads={"L": {"kind": "I", "a": "J1.2", "b": "J1.3", "value": "-0.25 mA"}}),
                                {"tr": {**step()["tr"], "initial": {"J1.2": "2.5 V"}}}])
def test_a_value_made_by_a_load_or_an_initial_condition(tmp_path, sc):
    nets = {"/IN": ["J1.1", "R1.1"], "N": ["R1.2"], "/OUT": ["R2.1", "C1.1", "J1.2"], "GND": ["R2.2", "C1.2", "J1.3"]}
    q = {"kind": "sim.voltage"} if "op" in sc else {"kind": "sim.tran_value", "time": "1 us"}
    r = divider(tmp_path, [{**q, "at": "J1.2", "min": "2.4 V", "max": "2.6 V"}], {"C1": C("1uF")}, nets, sc).one()
    assert r.verdict is IND and "no source reaches" in r.reason


@needs_ngspice
def test_a_current_the_scenario_states(tmp_path):
    sc = {"op": {"ground": "J1.3", "sources": {"I1": {"kind": "I", "plus": "J1.1", "minus": "J1.3", "dc": "1 mA"}}, "analysis": {"type": "op"}}}
    r = Bench(tmp_path, {"J1": J(), "R1": R("10k")}, {"IN": ["J1.1", "R1.1"], "GND": ["J1.3", "R1.2"]}, scenarios=sc,
              requirements=[{"kind": "sim.current", "through": "R1", "min": "0.9 mA", "max": "1.1 mA"}]).one()
    assert r.verdict is IND and "states" in r.reason


@needs_ngspice
@pytest.mark.parametrize("kw,want", [({}, IND), ({"reverse_max": "0.5 V"}, FAIL), ({"reverse_max": "20 V"}, PASS)])
def test_a_reversed_capacitor_of_unknown_polarity(tmp_path, kw, want):
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": ("My", "CAP_TANT", "22uF", {"fields": {"Voltage": "16V"}})}, {"IN": ["J1.1", "R1.1"], "A": ["R1.2", "C1.2"], "GND": ["J1.3", "C1.1"]},
              models={"J1": JB, "C1": {"expect_value": "22uF", "primitive": "C 22uF"}}, scenarios=op(),
              requirements=[{"kind": "rating.voltage", "part": "C1", "rating_from": "field", "derating": "80 %", **kw}])
    assert b.one().verdict is want


@needs_ngspice
def test_slow_latch(tmp_path):
    # 1 mF, +1 mS and -1.05 mS: grows with 0.05 / s, over minutes
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": C("1000uF"), "U1": ("X", "Y", "Z")}, {"IN": ["J1.1", "R1.1"], "A": ["R1.2", "C1.1", "U1.1", "J1.2"], "GND": ["J1.3", "C1.2", "U1.2"]},
              models={"J1": JB, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "N", "pins": ["1", "2"], "source": "t", "roles": TWO_ENDS}}, scenarios=op("0.01 V"),
              files={"m.lib": ".subckt N a b\ng1 a b b a 1.05e-3\nr1 a b 1e9\n.ends\n"}, requirements=[{"kind": "sim.voltage", "at": "J1.2", "min": "-1 V", "max": "1 V"}])
    assert b.one().verdict is IND


@needs_ngspice
def test_a_field_whose_value_says_not_fitted(tmp_path):
    r = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "2.4 V", "max": "2.6 V"}], {"R2": R("10k", fields={"Assembly": "DNP"})}).one()
    assert r.verdict is NV and "Assembly" in r.reason


def test_an_expect_field_that_identifies_nothing(tmp_path):
    assert NgspiceEngine().validate(divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "max": "3 V"}], models={"J1": JB, "R2": {"expect_field": {"Tolerance": "1%"}, "primitive": "R 10k"}}).project)


# ---- the cost of the stability check must not change its answer

def follower_deck(tmp_path, cin="0.1p", overrides=None):
    # GBW 1 MHz, 100 ohm with 1 nF, 10 kohm with Cin: stable for 0.1 pF (largest_root), not for 100 pF with 100 nF (test_oscillating_follower)
    nets = {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "C2.2", "C3.2"], "IN": ["J1.2", "R1.1"], "A": ["R1.2", "U1.3"], "FB": ["U1.4", "R2.1", "C2.1"],
            "OUT": ["U1.1", "R2.2", "C3.1", "J2.1"]}
    b = amp(tmp_path, "3", "4", [{"kind": "sim.voltage", "at": "J2.1", "min": "0.95 V", "max": "1.05 V"}], supplied({"type": "op"}, dc="1 V"),
            {"R1": R("10k"), "R2": R("10k"), "C2": C(cin), "C3": C("1n")}, nets)
    return build_deck(b.design, b.project, "s", overrides)


@needs_ngspice
def test_spans_run_together_equal_spans_run_alone(tmp_path):
    from circuitique.verify.spice.simulate import Sim, run_batch, run_text
    d = follower_deck(tmp_path)
    jobs = [(0, None), (4, {"n1": 3.0}), (9, None)]
    got = run_batch(d.kick_batch(jobs, {}, None), 3, NGSPICE, str(tmp_path), 30, None, Sim(d, Status.COMPLETED))
    for (k, g), plot in zip(jobs, got):
        alone = run_text(d.kick_text(*d.kick_grid()[k], {}, None, g), "tran", NGSPICE, str(tmp_path), 30)[0]
        assert plot.scale == alone.scale and plot.data == alone.data


@needs_ngspice
@pytest.mark.parametrize("c2,c3", [(100e-12, 100e-9), (130e-12, 80e-9)])
def test_a_sample_that_oscillates_is_still_found(tmp_path, c2, c3):
    p1, p2 = 1 / (100 * c3), 1 / (1e4 * c2)
    assert largest_root(p1 + p2, p1 * p2, 2 * math.pi * 1e6 * p1 * p2) > 0
    nominal = simulate(follower_deck(tmp_path), NGSPICE, workdir=str(tmp_path))            # what it remembers must not be used for a value this far away
    d = follower_deck(tmp_path, overrides={"C2": c2, "C3": c3})
    assert not nominal.unstable and d.light and d.far and simulate(d, NGSPICE, workdir=str(tmp_path)).unstable


@needs_ngspice
def test_a_sample_near_the_nominal_is_checked_on_the_spans_that_told_something(tmp_path, monkeypatch):
    from circuitique.verify.spice import simulate as mod
    n = []
    real = mod.run_batch
    monkeypatch.setattr(mod, "run_batch", lambda text, count, *a: n.append(count) or real(text, count, *a))
    monkeypatch.setattr(mod, "_TOLD", {})
    sample = follower_deck(tmp_path, overrides={"R2": 10.1e3})
    assert not simulate(sample, NGSPICE, workdir=str(tmp_path)).unstable and len(sample.kick_choice()) * 2 == len(sample.kick_grid())
    alone, n[:] = sum(n), []
    assert not simulate(follower_deck(tmp_path), NGSPICE, workdir=str(tmp_path)).unstable      # the design as it is: every span
    assert sum(n) >= len(sample.kick_grid())
    full, n[:] = sum(n), []
    assert not simulate(sample, NGSPICE, workdir=str(tmp_path)).unstable and sum(n) < full and len(n) == 1 and alone < full


@needs_ngspice
def test_samples_agree_with_the_closed_form(tmp_path):
    for c3, scale in ((1e-9, 1.25), (1e-9, 0.75)):
        d = follower_deck(tmp_path, cin="1p", overrides={"C3": c3 * scale})
        p1, p2 = 1 / (100 * c3 * scale), 1 / (1e4 * 1e-12)
        s = simulate(d, NGSPICE, workdir=str(tmp_path))
        assert bool(s.unstable) == (largest_root(p1 + p2, p1 * p2, 2 * math.pi * 1e6 * p1 * p2) > 0)


@needs_ngspice
def test_a_state_that_is_still_moving_can_be_restarted(tmp_path):
    # 10 ms RC in front of the amplifier: at 5 ms the state is not an operating point, so the check continues from it
    nets = {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "C1.2", "R3.2"], "IN": ["J1.2", "R1.1"], "A": ["R1.2", "U1.3", "C1.1"], "FB": ["U1.4", "R2.1", "R3.1"], "OUT": ["U1.1", "R2.2", "J2.1"]}
    sc = supplied({"type": "tran", "stop": "5 ms", "max_step": "10 us"}, pulse={"initial": "0.5 V", "pulsed": "1 V", "delay": "1 us", "rise": "1 us", "fall": "1 us", "width": "1 s"})
    r = amp(tmp_path, "3", "4", [{"kind": "sim.tran_value", "at": "J2.1", "time": "5 ms", "min": "1 V", "max": "2 V"}], sc, {"R1": R("10k"), "R2": R("10k"), "R3": R("10k"), "C1": C("1uF")}, nets).one()
    assert r.verdict is PASS and abs(value(r) - 2 * (1 - 0.5 * math.exp(-(5e-3 - 1.5e-6) / 1e-2))) < 1e-3


def test_a_truncated_kicad_export_is_not_a_difference():
    """Half an export is a broken tool, not a fault of the design."""
    from circuitique.model import LoadError
    from circuitique.verify.spice.crosscheck import read_cards
    whole = ".title x\nR1 /A /B 10k\n.end\n"
    assert read_cards(whole)[0] == {"R1": ("/A", "/B", "10k")}
    for cut in range(len(whole) - 2):
        with pytest.raises(LoadError, match="cut off"):
            read_cards(whole[:cut])


# ---- a supply pin that nobody connected: the model's internals still give it a voltage, and the model may go on working

@needs_ngspice
@pytest.mark.parametrize("lifted", [False, True])
def test_open_supply_pin_is_no_evidence(tmp_path, lifted):
    ranges = {"voltage": [{"between": ["5", "2"], "min": "1.8 V", "max": "6 V"}]}
    nets = {"VCC": ["J1.1", "U1.5"], "GND": ["J1.3", "C1.2", "R3.2"] + ([] if lifted else ["U1.2"]), "IN": ["J1.2", "R1.1"],
            "A": ["R1.2", "U1.3", "C1.1"], "FB": ["U1.4", "R2.1", "R3.1"], "OUT": ["U1.1", "R2.2", "J2.1"]}
    if lifted:
        nets["unconnected-(U1-V--Pad2)"] = ["U1.2"]
    bench = Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("X", "Y", "Z"), "R1": R("10k"), "R2": R("10k"), "R3": R("10k"), "C1": C("10nF")}, nets,
                  models={"J*": JB, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "OPA", "pins": ["3", "4", "5", "2", "1"], "source": "t",
                                           "valid_range": ranges, "roles": OPA_ROLES}},
                  scenarios={"s": {**supplied({"type": "op"}, dc="1 V"), "stability": "assumed"}},
                  requirements=[{"kind": "sim.voltage", "at": "U1.1", "min": "0 V", "max": "5 V"}], files={"m.lib": OPA.format(cx="159.15p")})
    r = bench.one()
    assert r.verdict is (IND if lifted else PASS), r.reason      # the limits hold at any voltage the model computes
    assert ("not connected" in r.reason) is lifted
