"""The supported-model and supported-scenario contract of a simulated verdict (spice/contract.py), case by case.

Each case below was a pass on the code before the contract (source tree 3a3bd8703e) and is not one now, with the ordinary circuit beside it that
must stay decided. Expected values are worked out by hand: a follower repeats its input, 1/(2 pi R C) for a cutoff, V^2/R for a
power, 1/(2 pi f R C) for an integrator's gain."""
import math

import pytest

from circuitique.verify.model import Capability, EngineResult, RequirementResult, Status, Validity, Verdict
from circuitique.verify.spice.deck import Deck, Element
from circuitique.verify.spice.rawfile import Plot
from circuitique.verify.spice.scenario import Analysis, Scenario
from test_spice_support import Bench, C, J, R, divider, needs_ngspice, op, value

PASS, FAIL, IND, NV = Verdict.PASS, Verdict.FAIL, Verdict.INDETERMINATE, Verdict.NOT_VERIFIED
# an amplifier without limits (its output may go anywhere) and one whose model holds its + input at its V- through 100 kohm
MODELS = """.subckt IDEAL inp inn vp vn out
rid inp inn 1e12
rq vp vn 50k
e1 x vn inp inn 1e5
ro x out 100
.ends
.subckt HELD inp inn vp vn out
rid inp inn 1e12
rcm inp vn 100k
rq vp vn 50k
e1 x vn inp inn 1e5
ro x out 100
.ends
.subckt NOVP inp inn out vn
rid inp inn 1e9
e1 x vn inp inn 1e5
r1 x out 1
.ends
"""
TYPES = {"1": ("~", "output"), "2": ("V-", "power_in"), "3": ("+", "input"), "4": ("-", "input"), "5": ("V+", "power_in")}
ROLES = {"3": "input", "4": "input", "5": "supply", "2": "ground", "1": "output"}
RANGE = {"voltage": [{"between": ["5", "2"], "min": "1.8 V", "max": "6 V"}]}
CONN = {"expect_value": "Conn", "open": True}


def amp(sub="IDEAL", **kw):
    return {"expect_value": "OPA", "include": "m.lib", "subckt": sub, "pins": ["3", "4", "5", "2", "1"], "source": "test", "valid_range": RANGE, **kw}


def typed(b, ref="U1", pins=TYPES):
    """KiCad's pin types and names on the nodes of a part, as a symbol with typed pins gives them."""
    f = b.path / "x.net"
    t = f.read_text()
    for p, (n, kind) in pins.items():
        t = t.replace(f'(node (ref "{ref}") (pin "{p}"))', f'(node (ref "{ref}") (pin "{p}") (pinfunction "{n}_{p}") (pintype "{kind}"))')
    f.write_text(t)
    return b


def supplied(*, an=None, vin="1 V", **src):
    return {"s": {"ground": "J1.3", "sources": {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                                 "VS": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": vin, **src}},
                  "analysis": an or {"type": "op"}}}


AC = {"type": "ac", "start": "10 Hz", "stop": "100 kHz", "points_per_decade": "20"}
GAIN0 = {"kind": "sim.ac_gain", "at": "J1.4", "input": "VS", "frequency": "1 kHz", "unit": "dB", "min": "-1 dB", "max": "1 dB"}


# ---- 1: a stimulus whose edge ends with the window

def rc(tmp_path, src, reqs, stop="10 ms", step="10 us"):
    sc = {"s": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", **src}}, "analysis": {"type": "tran", "stop": stop, "max_step": step}}}
    return Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": C("1uF")}, {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]},
                 scenarios=sc, requirements=reqs)


STEP = {"initial": "0 V", "pulsed": "5 V", "rise": "1 us", "fall": "1 us", "width": "1 s"}
BOUNDS = {"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "10 ms", "max": "1 V"}


@needs_ngspice
@pytest.mark.parametrize("src", [{"pulse": {**STEP, "delay": "9.999 ms"}}, {"pwl": [["0 s", "0 V"], ["9.999 ms", "0 V"], ["10 ms", "5 V"]]}], ids=["pulse", "pwl"])
def test_an_edge_at_the_end_of_the_window_is_not_observed(tmp_path, src):
    # RC = 1 ms; the input reaches 5 V at 10 ms, so OUT has risen by 5 * (1 - exp(-1 us / 1 ms)) = 5 mV at most: no response was observed
    r = rc(tmp_path, src, [BOUNDS]).one()
    assert r.verdict is IND and "last tenth" in r.reason and value(r, "tran_bounds max") < 0.01, r.reason
    assert r.evaluation["scenario"]["state"] == "not_established" and r.evaluation["limits"]["state"] == "within"


@needs_ngspice
@pytest.mark.parametrize("src,req,want", [
    ({"pulse": {**STEP, "delay": "5 ms"}}, {**BOUNDS, "max": "5.1 V"}, PASS),                 # 5 (1 - exp(-5)) = 4.966 V at 10 ms
    ({"pulse": {**STEP, "delay": "5 ms"}}, {**BOUNDS, "max": "4 V"}, FAIL),                   # and that is above 4 V
    ({"pulse": {**STEP, "delay": "5 ms"}}, {**BOUNDS, "to": "4 ms", "max": "0.1 V"}, PASS),   # before the step: the state it leaves
    ({"pulse": {**STEP, "delay": "0 s", "rise": "10 ms"}}, {**BOUNDS, "max": "5 V"}, PASS),   # a ramp over the whole window
    ({"pulse": {**STEP, "delay": "9.999 ms"}}, {**BOUNDS, "min": "1 V", "max": None}, FAIL),  # what the window shows is still a violation
])
def test_a_window_that_shows_the_response(tmp_path, src, req, want):
    r = rc(tmp_path, src, [{k: v for k, v in req.items() if v is not None}]).one()
    assert r.verdict is want, r.reason


# ---- 2: an input whose voltage only the model's own input network sets

def follower(tmp_path, sub, extra_parts=None, extra_nets=None, src=None, reqs=(GAIN0,)):
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R9.2"], "IN": ["J1.2", "C9.1"], "P": ["C9.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4", "R9.1"]}
    for k, v in (extra_nets or {}).items():
        nets[k] = nets.get(k, []) + v
    b = Bench(tmp_path, {"J1": J(), "U1": ("Amp", "OPA", "OPA"), "C9": C("1uF"), "R9": R("10k"), **(extra_parts or {})}, nets,
              models={"J1": CONN, "U1": amp(sub)}, scenarios=supplied(an=AC, vin="0 V", ac="1 V", **(src or {})), files={"m.lib": MODELS}, requirements=list(reqs))
    return typed(b)


@needs_ngspice
def test_an_input_held_only_by_the_models_own_network(tmp_path):
    # AC coupled, no bias resistor: the generic model's 100 kohm to V- is all that sets the + input, which a real part does not have
    r = follower(tmp_path, "HELD").one()
    assert r.verdict is IND and "only the model's own input network holds it" in r.reason and 'roles: {"3": biased_input}' in r.reason
    assert abs(value(r)) < 0.01 and r.evaluation["model"]["state"] == "not_established"      # 1e5 / (1 + 1e5): 0 dB, kept as simulation output


@needs_ngspice
def test_an_input_biased_by_the_design_stays_decided(tmp_path):
    # 100 kohm from the + input to ground: the design biases it, so the follower's 0 dB is a result
    r = follower(tmp_path, "HELD", {"R8": R("100k")}, {"P": ["R8.1"], "GND": ["R8.2"]}).one()
    assert r.verdict is PASS and abs(value(r) - 20 * math.log10(1e5 / (1 + 1e5))) < 0.01, r.reason


# ---- 3: pins whose role nothing establishes

def bare_follower(tmp_path, model, nets, pins, **binding):
    b = Bench(tmp_path, {"J1": J(), "U1": ("My", "S_amp", "amp")}, nets, models={"J1": CONN, "U1": {"expect_value": "amp", "include": "m.lib", "subckt": model,
                                                                                                     "pins": pins, "source": "test", **binding}},
              scenarios=supplied(), files={"m.lib": MODELS}, requirements=[{"kind": "sim.voltage", "at": "J1.4", "min": "0.99 V", "max": "1.01 V"}])
    return b


V_OPEN = {"GND": ["J1.3", "U1.4"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.2", "J1.4"], "VP": ["J1.1"], "unconnected-(U1-Pad8)": ["U1.8"]}


@needs_ngspice
def test_untyped_pins_need_their_roles_stated(tmp_path):
    # a follower whose model has no V+ port and whose V+ pin (8) is open: on a symbol without pin types nothing told that pin 8 is a supply
    (tmp_path / "a").mkdir()
    r = bare_follower(tmp_path / "a", "NOVP", V_OPEN, ["3", "2", "1", "4"]).one()
    assert r.verdict is IND and "the role of pin 1, 2, 3, 4, 8 is not known" in r.reason and abs(value(r) - 1) < 0.01, r.reason
    # stated, the open supply pin is found
    (tmp_path / "b").mkdir()
    r = bare_follower(tmp_path / "b", "NOVP", V_OPEN, ["3", "2", "1", "4"], roles={"3": "input", "2": "input", "1": "output", "4": "ground", "8": "supply"}).one()
    assert r.verdict is IND and "U1.8 is a supply pin that is not connected" in r.reason, r.reason


@needs_ngspice
def test_a_bare_symbol_with_its_roles_stated_is_decided(tmp_path):
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4"]}
    r = bare_follower(tmp_path, "IDEAL", nets, ["3", "4", "5", "2", "1"], roles=ROLES, valid_range=RANGE).one()
    assert r.verdict is PASS and abs(value(r) - 1e5 / (1 + 1e5)) < 1e-6, r.reason


@needs_ngspice
def test_a_symbol_without_a_positive_supply_pin_cannot_show_that_the_part_is_supplied(tmp_path):
    # pins +, -, out and V- only: the model works without power, and a supply range needs two supply pins, so nothing passes
    nets = {"GND": ["J1.3", "U1.4", "R1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.2", "J1.4", "R1.1"], "VP": ["J1.1"]}
    b = Bench(tmp_path, {"J1": J(), "U1": ("Amp", "AMPU", "AMPU"), "R1": R("10k")}, nets, models={"J1": CONN, "U1": {"expect_value": "AMPU", "include": "m.lib",
              "subckt": "NOVP", "pins": ["3", "2", "1", "4"], "source": "test"}}, scenarios=supplied(), files={"m.lib": MODELS},
              requirements=[{"kind": "sim.voltage", "at": "J1.4", "min": "0.99 V", "max": "1.01 V"}])
    r = typed(b, pins={"3": ("+", "input"), "2": ("-", "input"), "1": ("~", "output"), "4": ("V-", "power_in")}).one()
    assert r.verdict is IND and "supply range is not stated for pin 4" in r.reason and abs(value(r) - 1) < 0.01, r.reason


def test_a_role_that_contradicts_the_symbol_unbinds(tmp_path):
    from circuitique.verify.spice.deck import build_deck
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4"]}
    b = typed(Bench(tmp_path, {"J1": J(), "U1": ("Amp", "OPA", "OPA")}, nets, models={"J1": CONN, "U1": amp(roles={"5": "passive"})}, scenarios=supplied(),
                    files={"m.lib": MODELS}, requirements=[{"kind": "sim.voltage", "at": "J1.4", "max": "5 V"}]))
    d = build_deck(b.design, b.project, "s")
    assert d.unbound and "says pin 5 is passive, but its symbol says power_in" in d.unbound[0][1]


# ---- 4: an integrator resting where its ideal model's zero offset puts it

def integrator(tmp_path, feedback=None):
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "U1.3", "R9.2"], "IN": ["J1.2", "R1.1"], "FB": ["R1.2", "C1.1", "U1.4"],
            "OUT": ["C1.2", "U1.1", "J1.4", "R9.1"]}
    parts = {"J1": J(), "U1": ("Amp", "OPA", "OPA"), "R1": R("10k"), "C1": C("15.9nF"), "R9": R("10k")}
    if feedback:
        parts["R2"] = R(feedback)
        nets["FB"].append("R2.1")
        nets["OUT"].append("R2.2")
    b = Bench(tmp_path, parts, nets, models={"J1": CONN, "U1": amp()}, scenarios=supplied(an=AC, vin="0 V", ac="1 V"), files={"m.lib": MODELS},
              requirements=[GAIN0])
    return typed(b)


@needs_ngspice
def test_an_ideal_integrator_at_exactly_zero_is_no_result(tmp_path):
    # no DC feedback, both inputs at 0 V: the output rests at 0 V only because the model has no offset; 1/(2 pi 1 kHz 10k 15.9n) = 1.0009
    r = integrator(tmp_path).one()
    assert r.verdict is IND and "no DC feedback" in r.reason and "zero offset" in r.reason, r.reason
    assert abs(value(r) - 20 * math.log10(1 / (2 * math.pi * 1e3 * 1e4 * 15.9e-9))) < 0.01      # the number is kept


@needs_ngspice
def test_an_integrator_with_dc_feedback_is_decided(tmp_path):
    # 1 Mohm across the capacitor: |Zf / R1| = 1 / (10k * |1/1M + j w C|) at 1 kHz
    r = integrator(tmp_path, "1M").one()
    w = 2 * math.pi * 1e3
    assert r.verdict is PASS and abs(value(r) - 20 * math.log10(1 / (1e4 * abs(complex(1e-6, w * 15.9e-9))))) < 0.01, r.reason


# ---- 5: stated tolerances of the parts (benchmark D05, D06)

def lowpass(tmp_path, r="10k", rtol="1%", ctol="10%", **kw):
    fields_r = {"Tolerance": rtol} if rtol else {}
    fields_c = {"Tolerance": ctol} if ctol else {}
    sc = {"s": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0 V", "ac": "1 V"}},
                "analysis": {"type": "ac", "start": "1 Hz", "stop": "100 kHz", "points_per_decade": "50"}}}
    req = {"kind": "sim.ac_cutoff", "at": "J1.2", "reference_frequency": "10 Hz", "direction": "low_pass", "min": "1400 Hz", "max": "1800 Hz"}
    return Bench(tmp_path, {"J1": J(), "R1": R(r, fields=fields_r), "C1": C("10nF", fields=fields_c)},
                 {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "C1.1", "J1.2"], "GND": ["C1.2", "J1.3"]}, scenarios=sc, requirements=[req], **kw)


def cutoff(r, c):
    return 1 / (2 * math.pi * r * c)


@needs_ngspice
def test_a_pass_at_the_nominal_values_only_is_no_pass(tmp_path):
    # R1 10.7k: 1487.4 Hz nominal, inside 1400 to 1800 Hz; at R1 +1 %, C1 +10 %: 1338.8 Hz, outside
    r = lowpass(tmp_path, "10.7k").one()
    assert r.verdict is FAIL and "tolerance corner C1 +10 %, R1 +1 %" in r.reason, r.reason
    corner = value(r, "ac_cutoff min at the tolerance corner")
    assert abs(corner - cutoff(10.7e3 * 1.01, 10e-9 * 1.1)) < 2 and abs(value(r, "ac_cutoff") - cutoff(10.7e3, 10e-9)) < 1


@needs_ngspice
def test_a_pass_that_holds_at_the_corners_stays_one(tmp_path):
    # R1 10k: 1432.4 Hz to 1786.2 Hz at the corners, inside the limits
    r = lowpass(tmp_path).one()
    assert r.verdict is PASS and "also at both ends of the stated tolerances" in r.reason and "at the tolerance corners" in r.reason, r.reason
    assert abs(value(r, "ac_cutoff min at the tolerance corner") - cutoff(1.01e4, 1.1e-8)) < 2
    assert abs(value(r, "ac_cutoff max at the tolerance corner") - cutoff(0.99e4, 0.9e-8)) < 2
    assert r.evaluation["scenario"]["state"] == "established" and "corners" in r.evaluation


@needs_ngspice
def test_without_a_stated_tolerance_the_netlists_values_are_all_there_is(tmp_path):
    r = lowpass(tmp_path, "10.7k", rtol=None, ctol=None).one()
    assert r.verdict is PASS and abs(value(r) - cutoff(10.7e3, 10e-9)) < 1, r.reason


@needs_ngspice
def test_a_tolerance_that_cannot_be_read_withholds_the_pass(tmp_path):
    r = lowpass(tmp_path, ctol="+80/-20").one()
    assert r.verdict is IND and "C1" in r.reason and "cannot be used" in r.reason, r.reason


@needs_ngspice
def test_a_rating_at_the_tolerance_corner(tmp_path):
    # 5 V across 1 kohm 1 %: 25 mW nominal, 25 / 0.99 = 25.25 mW at the corner; the limit 25.1 mW lies between them
    comp = {"R1": {"expect_value": "1k", "source": "ds", "power": {"absolute_maximum": "25.1 mW"}}}
    sc = {"s": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}}
    for tol, want in (("1%", FAIL), ("0.1%", PASS)):
        (tmp_path / tol).mkdir()
        b = Bench(tmp_path / tol, {"J1": J(), "R1": R("1k", fields={"Tolerance": tol})}, {"IN": ["J1.1", "R1.1"], "GND": ["J1.3", "R1.2"]}, scenarios=sc,
                  requirements=[{"kind": "rating.power", "part": "R1", "basis": "absolute_maximum"}], components=comp)
        r = b.one()
        assert r.verdict is want, r.reason
        assert abs(value(r, "power max at the tolerance corner") - 25 / (1000 * (1 - float(tol[:-1]) / 100))) < 1e-6


# ---- 6: a simulated pass is about the netlist, the board is the same circuit only if its copper implements it (benchmark D32, D33)

class FakeEngine:
    def __init__(self, name, kinds, results, findings=()):
        from circuitique.verify.engines.base import Engine

        class _E(Engine):
            pass
        self.e = _E()
        self.e.name, self.e.kinds, self.e.origin = name, tuple(kinds), "external"
        self.e.probe = lambda project=None: Capability(name, True, "1", None, "external", tuple(kinds), "")
        self.e.run = lambda ctx, reqs: EngineResult(name, Status.COMPLETED, "", "1", results=list(results), findings=list(findings), inputs=["netlist"])


def board_project(tmp_path):
    from circuitique.verify.project import load_project
    for name, text in (("x.net", "(export (version \"E\") (components) (nets))"), ("x.kicad_pcb", "(kicad_pcb)")):
        (tmp_path / name).write_text(text)
    (tmp_path / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: V, kind: sim.voltage}\n  - {id: CON, kind: drc.connected}\n")
    (tmp_path / "project.yaml").write_text("circuitique_project: 1\nname: b\nintent: intent.yaml\nartifacts: {netlist: x.net, board: x.kicad_pcb}\n")
    return load_project(str(tmp_path / "project.yaml"))


@pytest.mark.parametrize("con,want", [(FAIL, IND), (PASS, PASS)])
def test_a_simulated_pass_is_not_claimed_for_a_board_whose_copper_differs(tmp_path, con, want):
    from circuitique.verify.runner import run_project
    sim = FakeEngine("ngspice", ["sim.voltage"], [RequirementResult("V", PASS, "2.5 V", "ngspice", Validity.VALID, Status.COMPLETED)])
    drc = FakeEngine("kicad", ["drc.connected"], [RequirementResult("CON", con, "Missing connection between items (Track [/OUT])", "kicad", Validity.VALID, Status.COMPLETED)])
    rep = run_project(board_project(tmp_path), engines=[sim.e, drc.e])
    v = next(r for r in rep["requirements"] if r["id"] == "V")
    assert v["verdict"] == want.value, v["reason"]
    if want is IND:
        assert "copper does not implement the simulated netlist" in v["reason"] and v["evaluation"]["model"]["state"] == "not_established"


def test_a_short_found_by_drc_withdraws_a_simulated_pass(tmp_path):
    from circuitique.verify.model import Finding
    from circuitique.verify.runner import run_project
    sim = FakeEngine("ngspice", ["sim.voltage"], [RequirementResult("V", PASS, "2.5 V", "ngspice", Validity.VALID, Status.COMPLETED)])
    drc = FakeEngine("kicad", ["drc.connected"], [RequirementResult("CON", PASS, "no findings", "kicad", Validity.VALID, Status.COMPLETED)],
                     [Finding("kicad", "drc.shorting_items", "Items shorting two nets (nets /SENSOR and GND)", ["x"])])
    v = next(r for r in run_project(board_project(tmp_path), engines=[sim.e, drc.e])["requirements"] if r["id"] == "V")
    assert v["verdict"] == "indeterminate" and "shorting two nets" in v["reason"]


def test_nothing_shown_about_the_board_leaves_the_run_incomplete(tmp_path):
    from circuitique.verify.runner import run_project
    sim = FakeEngine("ngspice", ["sim.voltage"], [RequirementResult("V", PASS, "2.5 V", "ngspice", Validity.VALID, Status.COMPLETED)])
    drc = FakeEngine("kicad", ["drc.connected"], [RequirementResult("CON", PASS, "no findings", "kicad", Validity.VALID, Status.COMPLETED)])
    rep = run_project(board_project(tmp_path), engines=[sim.e, drc.e])
    assert rep["outcome"] == "incomplete" and any("board's copper implements the simulated netlist" in w for w in rep["lineage_warnings"])


# ---- 7: the stability check judges the circuit, not what the solver leaves (Linux CI)

def plot_of(n, span, a, b):
    t = [span * i / (n - 1) for i in range(n)]
    return Plot("Transient Analysis", False, t, {"v(n1)": [a(x) for x in t], "v(kn1)": [b(x) for x in t]})


def deck(resonant=True):
    sc = Scenario("s", "J1.1", 27.0, [], [], Analysis("op"))
    d = Deck(sc, labels={"n1": "N"})
    d.elements = [Element("r1", "R", ["n1", "0"], "r1 n1 0 1k", "R1", 1e3)] + ([Element("l1", "L", ["n1", "0"], "l1 n1 0 1m", "L1", 1e-3)] if resonant else [])
    return d


def test_numerical_ringing_at_rest_is_not_called_unstable():
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-8
    # the copies agree until the kick (at span / 50); afterwards a 5 nV alternation that grows by 1.33 over the last half, with
    # about 3 points to a period: the trapezoidal rule's own pattern, far below anything the kick moved
    kick = lambda x: 1.2e-7 * math.exp(-x / 1e-9) if x > span / 50 else 0.0      # noqa: E731
    noise = lambda x: (5e-9 * (1 + 0.33 * max(0.0, (x - span / 2) / (span / 2)))) * math.sin(2 * math.pi * x / (3 * span / 4000)) if x > span / 50 else 0.0  # noqa: E731
    p = plot_of(4001, span, lambda x: 12.0, lambda x: 12.0 + kick(x) + noise(x))
    state, why = _leaves(deck(), p, span, True)
    assert state != "left", why


def test_a_small_settling_of_the_start_is_no_departure():
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-8
    # both copies move 3 mV from where the solver started them, within a nanosecond, and stay: a start that settles, not a state that is left
    a = lambda x: 1.356 + 3e-3 * (1 - math.exp(-x / 1e-10))      # noqa: E731
    state, why = _leaves(deck(False), plot_of(1001, span, a, a), span, True)
    assert state == "", why


def test_a_state_that_is_left_is_still_found():
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-6
    # an unstable equilibrium: noise grows by e^(t / 50 ns) until the rail
    a = lambda x: 2.5 + min(2.4, 1e-12 * math.exp(x / 5e-8))      # noqa: E731
    state, why = _leaves(deck(False), plot_of(1001, span, a, a), span, True)
    assert state == "left" and "leaves" in why


def test_a_resolved_ringing_that_grows_is_still_found():
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-6
    # 25 periods over the span, 40 points each, growing by e^(t / 1 us): a mode of the circuit, not of the step
    ring = lambda x: 1e-5 * math.exp(x / 1e-6) * math.sin(2 * math.pi * 25 * x / span) if x > span / 50 else 0.0      # noqa: E731
    state, why = _leaves(deck(), plot_of(1001, span, lambda x: 1.0, lambda x: 1.0 + ring(x)), span, True)
    assert state in ("left", "rings", "grows"), (state, why)      # 'rings' asks a longer span to confirm it


# ---- 8: what the result says about itself

@needs_ngspice
def test_the_five_layers_are_in_every_report(tmp_path):
    from circuitique.verify.cli import report_text
    from circuitique.verify.html_report import requirements
    b = lowpass(tmp_path, "10.7k", rtol=None, ctol=None)
    b.project.intent.requirements.append(type(b.project.intent.requirements[0])("W", "sim.ac_cutoff", "", "", "s", {**b.project.intent.requirements[0].params, "min": "1500 Hz"}))
    b.run()
    for rid, want in (("Q1", "pass"), ("W", "fail")):
        ev = b.by[rid].evaluation
        assert [ev[k]["state"] for k in ("execution", "measurement", "model", "scenario")] == ["established", "measured", "established", "established"]
        assert ev["limits"]["state"] == {"pass": "within", "fail": "violated"}[want]
    rep = {"version": "x", "project": {"name": "p"}, "engines": [], "findings": [], "lineage_warnings": [], "missing_artifacts": [], "outcome": "fail",
           "counts": {v.value: 0 for v in Verdict},
           "requirements": [{"id": rid, "kind": "sim.ac_cutoff", "text": "", "verdict": r.verdict.value, "reason": r.reason, "measurements": [m.__dict__ for m in r.measurements],
                             "limits": r.limits, "caveats": [], "evaluation": r.evaluation, "status": "completed", "validity": "valid", "engine": "ngspice", "params": {}}
                            for rid, r in b.by.items()]}
    assert "basis: execution established; measurement measured; model applicability established" in report_text(rep)
    rep["requirements"][0]["verdict"] = "indeterminate"
    assert "simulation output, not a verified result" in report_text(rep) and "Simulation output, not a verified result" in requirements(rep)


# ---- 9: the independent review of the contract, finding by finding (each fails on source tree 640d73053e), with the ordinary case beside it

def ordinary(tmp_path, *case):
    import test_spice_ordinary as ORD
    return ORD.build(tmp_path, *case).run()


NIC = "J1 GND VCC IN OUT VEE; U1 opa P N VCC VEE OUT; R1 10k OUT N; R2 10k N GND; R3 1k OUT P; L1 10mH P GND; C1 10n P GND; R4 {} P GND; R5 1M IN GND"


@needs_ngspice
@pytest.mark.parametrize("loss,want", [("1.005k", IND), ("995", PASS)])
def test_a_negative_resistance_oscillator_is_not_stable(tmp_path, loss, want):
    # F1. The converter (gain 2, 1k to its + input) puts -1 kohm across the tank: beside 1.005k the net conductance is
    # 1/1005 - 1/1000 = -4.98 uS and the mode at 1 / (2 pi sqrt(10 mH 10 nF)) = 15.9 kHz grows; beside 995 ohm it is +5.03 uS and dies
    # away. The growth shows on a short span; longer spans take steps too long to resolve 63 us, and must not clear it.
    by = ordinary(tmp_path, NIC.format(loss), "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0", "op", "v OUT -0.1 0.1")
    assert by["P0"].verdict is want, by["P0"].reason
    if want is IND:
        assert "not stable" in by["P0"].reason and by["F0"].verdict is IND


def bandpass(tmp_path, **limits):
    sc = {"s": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "0 V", "ac": "1 V"}},
                "analysis": {"type": "ac", "start": "100 Hz", "stop": "100 kHz", "points_per_decade": "100"}}}
    req = {"kind": "sim.ac_gain", "at": "R1.1", "ref": "R1.2", "input": "VIN", "frequency": "5032.92 Hz", "unit": "dB", **limits}
    return Bench(tmp_path, {"J1": J(), "R1": R("100"), "L1": ("Device", "L", "10mH", {}), "C1": C("100nF", fields={"Tolerance": "10%"})},
                 {"/IN": ["J1.1", "R1.1"], "M": ["R1.2", "L1.1"], "N": ["L1.2", "C1.1"], "GND": ["C1.2", "J1.3"]}, scenarios=sc, requirements=[req])


def across_r(c_factor):
    w = 2 * math.pi * 5032.92
    x = w * 10e-3 - 1 / (w * 100e-9 * c_factor)
    return 20 * math.log10(100 / math.hypot(100, x))


@needs_ngspice
def test_a_value_that_is_not_monotonic_in_a_tolerance_is_judged_at_both_ends(tmp_path):
    # F2. Across R1 of a series 100 ohm, 10 mH, 100 nF circuit at its resonance: both ends of C1's 10 % lower the gain, -0.344 dB at
    # +10 % and -0.506 dB at -10 %, so the minimum -0.45 dB fails at C1 -10 %
    (tmp_path / "a").mkdir()
    r = bandpass(tmp_path / "a", min="-0.45 dB").one()
    assert r.verdict is FAIL and "C1 -10 %" in r.reason, r.reason
    assert abs(value(r, "ac_gain min at the tolerance corner") - across_r(0.9)) < 2e-3 and abs(across_r(1.1) + 0.344) < 1e-3
    # the maximum lies inside the range, where no corner is simulated, so an upper limit alone is not passed
    (tmp_path / "b").mkdir()
    r = bandpass(tmp_path / "b", max="0.1 dB").one()
    assert r.verdict is IND and "monotonically" in r.reason and abs(value(r)) < 1e-3, r.reason


@needs_ngspice
def test_a_response_that_only_rises_has_no_overshoot_at_any_corner(tmp_path):
    # F3. R1 = R2 = 10k (1 %) and 100 nF: a first-order step, no excursion beyond the value it settles at for any values. At R1 -1 %,
    # R2 +1 % it settles at 10.1 / 20 = 0.505 V, 1 % of the step above the stated 0.5 V: a gain error, not overshoot
    sc = {"tr": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "pulse": {"initial": "0 V", "pulsed": "1 V", "delay": "100 us",
                 "rise": "1 us", "fall": "1 us", "width": "10 s"}}}, "analysis": {"type": "tran", "stop": "10 ms", "max_step": "5 us"}}}
    r = Bench(tmp_path, {"J1": J(), "R1": R("10k", fields={"Tolerance": "1%"}), "R2": R("10k", fields={"Tolerance": "1%"}), "C1": C("100nF")},
              {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "C1.1", "J1.2"], "GND": ["R2.2", "C1.2", "J1.3"]}, scenarios=sc,
              requirements=[{"kind": "sim.overshoot", "at": "J1.2", "after": "50 us", "initial": "0 V", "final": "0.5 V", "max": "0.4 %"}]).one()
    assert r.verdict is PASS and abs(value(r)) < 1e-3, r.reason


def tolerant_divider(tmp_path, *reqs):
    parts = {"J1": J(), "R1": R("10k", fields={"Tolerance": "5%"}), "R2": R("10k", fields={"Tolerance": "5%"})}
    nets = {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}
    sc = {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}}
    return Bench(tmp_path, parts, nets, scenarios=sc, requirements=list(reqs))


N1 = {"kind": "sim.voltage", "at": "J1.2", "min": "2.38 V", "max": "2.62 V"}


@needs_ngspice
def test_a_requirement_can_be_about_the_netlists_values(tmp_path):
    # F4. 10k/10k at 5 %: 2.5 V at the netlist's values, 5 x 9.5 / (10.5 + 9.5) = 2.375 V at R1 +5 %, R2 -5 %, below 2.38 V
    by = tolerant_divider(tmp_path, {**N1, "tolerances": "nominal"}, N1).run()
    assert by["Q1"].verdict is PASS and "tolerances: nominal" in by["Q1"].evaluation["scenario"]["detail"], by["Q1"].reason
    assert by["Q2"].verdict is FAIL and abs(value(by["Q2"], "voltage min at the tolerance corner") - 5 * 9.5 / 20) < 1e-5, by["Q2"].reason


@needs_ngspice
def test_a_requirement_a_stat_requirement_is_of_is_about_the_netlists_values(tmp_path):
    # F4. Its tolerances are what the stat requirement judges; corners of its own would overrule the rate the project states
    from circuitique.verify.engines.base import Context
    from circuitique.verify.engines.ngspice import NgspiceEngine
    from circuitique.verify.model import Requirement
    b = tolerant_divider(tmp_path, N1)
    b.project.intent.requirements.append(Requirement("RATE", "stat.corners", "", "", None, {"of": "Q1"}))
    (tmp_path / "work").mkdir()
    res = NgspiceEngine().run(Context(b.project, design=b.design, workdir=str(tmp_path / "work"), timeout=30), b.project.intent.requirements[:1])
    r = res.results[0]
    assert r.verdict is PASS and "judged by RATE" in r.evaluation["scenario"]["detail"], r.reason


DUAL = MODELS + ".subckt DUAL outa ina_n ina_p vn inb_p inb_n outb vp\nxa ina_p ina_n vp vn outa IDEAL\nxb inb_p inb_n vp vn outb IDEAL\n.ends\n"
DUAL_TYPES = {"1": ("OUTA", "output"), "2": ("-A", "input"), "3": ("+A", "input"), "4": ("V-", "power_in"), "5": ("+B", "input"), "6": ("-B", "input"),
              "7": ("OUTB", "output"), "8": ("V+", "power_in")}


@needs_ngspice
def test_one_amplifier_of_a_dual_package_without_feedback_is_found(tmp_path):
    # F5. Section A follows 1 V (fed back), section B integrates 0 V (no DC feedback): its output rests at 0 V only because the model
    # has no offset; with 1 mV at an input the ideal section B would be at 1e5 x 1 mV = 100 V, far beyond its 5 V supply
    nets = {"VP": ["J1.1", "U1.8"], "GND": ["J1.3", "U1.4", "U1.5", "J2.3"], "IN": ["J1.2", "R1.1"], "N": ["R1.2", "C1.1", "U1.6"], "OUTB": ["C1.2", "U1.7"],
            "X": ["J2.1", "U1.3"], "OUTA": ["U1.1", "U1.2"]}
    sc = {"s": {"ground": "J1.3", "sources": {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                               "VIN": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "0 V"},
                                               "VX": {"kind": "V", "plus": "J2.1", "minus": "J1.3", "dc": "1 V"}}, "analysis": {"type": "op"}}}
    u = {"expect_value": "DUAL", "include": "m.lib", "subckt": "DUAL", "pins": [str(i) for i in range(1, 9)], "source": "test",
         "valid_range": {"voltage": [{"between": ["8", "4"], "min": "1.8 V", "max": "6 V"}]}}
    b = Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("Amp", "DUAL", "DUAL"), "R1": R("10k"), "C1": C("100nF")}, nets,
              models={"J*": CONN, "U1": u}, scenarios=sc, files={"m.lib": DUAL},
              requirements=[{"kind": "sim.voltage", "at": "U1.7", "min": "-10 mV", "max": "10 mV"}, {"kind": "sim.voltage", "at": "U1.1", "min": "0.99 V", "max": "1.01 V"}])
    by = typed(b, pins=DUAL_TYPES).run()
    assert by["Q1"].verdict is IND and "no DC feedback" in by["Q1"].reason and "zero offset" in by["Q1"].reason, by["Q1"].reason
    assert by["Q2"].verdict is PASS and abs(value(by["Q2"]) - 1) < 1e-3, by["Q2"].reason


@needs_ngspice
def test_an_amplifier_without_feedback_that_drives_the_other_of_its_package_is_found(tmp_path):
    # Section A integrates 0 V (no DC feedback) and drives section B, a follower: A's output reaches an input of the package, but
    # not one of its own. Both outputs rest at 0 V only because the model has no offset; with 1 mV at an input of A, A would be at
    # 1e5 x 1 mV = 100 V, and B with it, far beyond the 5 V supply
    nets = {"VP": ["J1.1", "U1.8"], "GND": ["J1.3", "U1.4", "U1.3"], "IN": ["J1.2", "R1.1"], "N": ["R1.2", "C1.1", "U1.2"], "A": ["C1.2", "U1.1", "U1.5"],
            "OUTB": ["U1.7", "U1.6", "J2.1"]}
    sc = {"s": {"ground": "J1.3", "sources": {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                               "VIN": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "0 V"}}, "analysis": {"type": "op"}}}
    u = {"expect_value": "DUAL", "include": "m.lib", "subckt": "DUAL", "pins": [str(i) for i in range(1, 9)], "source": "test",
         "valid_range": {"voltage": [{"between": ["8", "4"], "min": "1.8 V", "max": "6 V"}]}}
    b = Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("Amp", "DUAL", "DUAL"), "R1": R("10k"), "C1": C("100nF")}, nets,
              models={"J*": CONN, "U1": u}, scenarios=sc, files={"m.lib": DUAL}, requirements=[{"kind": "sim.voltage", "at": "J2.1", "min": "-10 mV", "max": "10 mV"}])
    r = typed(b, pins=DUAL_TYPES).one()
    assert r.verdict is IND and "U1 has no DC feedback" in r.reason and "zero offset" in r.reason, r.reason
    assert abs(value(r)) < 1e-6, r.reason


RR = """.subckt RR inp inn vp vn out
rin inp inn 10meg
rcp inp vn 1g
rcn inn vn 1g
rq vp vn 50k
g1 vn n1 inp inn 1m
r1 n1 vn 100meg
c1 n1 vn 159.155p
eh nh vn vp vn 1
dh n1 nh dlim
dl vn n1 dlim
eo n2 vn value={min(max(v(n1,vn),0.02),v(vp,vn)-0.02)}
ro n2 out 50
.model dlim D(is=1e-14 n=0.1)
.ends
"""


@needs_ngspice
def test_a_comparator_decides_where_its_inputs_are_apart(tmp_path):
    # F6. A rail-to-rail amplifier without feedback compares its input with the 2.5 V of a divider. At the operating point both are
    # 2.5 V, a balance only the model's zero offset gives; at 1.5 ms the input is 3.0 V, 0.5 V apart, and the output is high whatever
    # offset the part has: 5 V less the model's 20 mV, into 100k through its 50 ohm, 4.98 x 100k / 100.05k = 4.9775 V
    nets = {"VP": ["J1.1", "U1.5", "R3.1"], "GND": ["J1.3", "U1.2", "R4.2", "R5.2"], "IN": ["J1.2", "U1.3"], "REF": ["R3.2", "R4.1", "U1.4"], "OUT": ["U1.1", "R5.1"]}
    sc = {"s": {"ground": "J1.3", "sources": {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                               "VS": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "pulse": {"initial": "2.5 V", "pulsed": "3 V", "delay": "0.5 ms",
                                                      "rise": "1 us", "fall": "1 us", "width": "1 s"}}}, "analysis": {"type": "tran", "stop": "2 ms", "max_step": "2 us"}}}
    b = Bench(tmp_path, {"J1": J(), "U1": ("Amp", "OPA", "OPA"), "R3": R("10k"), "R4": R("10k"), "R5": R("100k")}, nets, models={"J1": CONN, "U1": amp("RR")},
              scenarios=sc, files={"m.lib": MODELS + RR}, requirements=[{"kind": "sim.tran_value", "at": "U1.1", "time": "1.5 ms", "min": "4.5 V"}])
    r = typed(b).one()
    assert r.verdict is PASS and abs(value(r) - 4.98 * 100e3 / 100.05e3) < 1e-3, r.reason


@needs_ngspice
def test_an_integrator_at_exactly_zero_between_its_rails_is_no_result(tmp_path):
    # An integrator at exactly 0 V with an amplifier that stops 20 mV from its rails (RR, above), into 10k through its 50 ohm: the
    # model rests at its low rail, 0.02 x 10k / 10.05k = 19.9 mV; 1 mV of offset sends it to the high one, 4.98 x 10k / 10.05k =
    # 4.955 V, and a few microvolts put it anywhere between. 1 V to 4 V lies between: no result, though both runs fail it. 5 V at
    # most and 10 mV at most don't depend on the offset: every output it can rest at is under 5 V and over 10 mV.
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "U1.3", "R9.2"], "IN": ["J1.2", "R1.1"], "FB": ["R1.2", "C1.1", "U1.4"],
            "OUT": ["C1.2", "U1.1", "J1.4", "R9.1"]}
    at = {"kind": "sim.voltage", "at": "J1.4"}
    b = Bench(tmp_path, {"J1": J(), "U1": ("Amp", "OPA", "OPA"), "R1": R("10k"), "C1": C("100nF"), "R9": R("10k")}, nets,
              models={"J1": CONN, "U1": amp("RR")}, scenarios=supplied(vin="0 V"), files={"m.lib": MODELS + RR},
              requirements=[{**at, "min": "1 V", "max": "4 V"}, {**at, "max": "5 V"}, {**at, "max": "10 mV"}])
    by = typed(b).run()
    low = 0.02 * 10e3 / 10.05e3
    assert by["Q1"].verdict is IND and "zero offset" in by["Q1"].reason and "smaller offset may meet them" in by["Q1"].reason, by["Q1"].reason
    assert abs(value(by["Q1"]) - low) < 1e-4 and f"{4.98 * 10e3 / 10.05e3:.4g}" in by["Q1"].reason, by["Q1"].reason
    assert by["Q2"].verdict is PASS and by["Q3"].verdict is FAIL, (by["Q2"].reason, by["Q3"].reason)


@needs_ngspice
def test_an_integrator_started_from_a_stated_state_is_decided(tmp_path):
    # F6. The scenario states the start (0 V); from 1 ms the input is -0.1 V: 0.1 V / (10k x 100 nF) = 0.1 V/ms, so 0.5 V at 6 ms. An
    # offset of 1 mV would add 1 mV x 6 ms / 1 ms = 6 mV, inside the 20 mV the limits leave
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "U1.3", "R9.2"], "IN": ["J1.2", "R1.1"], "FB": ["R1.2", "C1.1", "U1.4"], "OUT": ["C1.2", "U1.1", "J2.1", "R9.1"]}
    sc = {"s": {"ground": "J1.3", "sources": {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                               "VS": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "pulse": {"initial": "0 V", "pulsed": "-0.1 V", "delay": "1 ms",
                                                      "rise": "1 us", "fall": "1 us", "width": "1 s"}}},
                "initial": {"J2.1": "0 V"}, "analysis": {"type": "tran", "stop": "7 ms", "max_step": "10 us"}}}
    b = Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("Amp", "OPA", "OPA"), "R1": R("10k"), "C1": C("100nF"), "R9": R("100k")}, nets,
              models={"J*": CONN, "U1": amp()}, scenarios=sc, files={"m.lib": MODELS},
              requirements=[{"kind": "sim.tran_value", "at": "J2.1", "time": "6 ms", "min": "0.48 V", "max": "0.52 V"}])
    r = typed(b).one()
    assert r.verdict is PASS and abs(value(r) - 0.5) < 2e-3, r.reason


@needs_ngspice
def test_parts_that_cannot_move_the_value_do_not_count_against_the_corner_check(tmp_path):
    # F7. The divider's two resistors and 21 pairs of 100k from the held input to ground, all 1 %: only R1 and R2 move the output,
    # 2.5 V at the netlist's values and 5 x 9.9 / 20 = 2.475 V, 5 x 10.1 / 20 = 2.525 V at the corners
    parts, nets = {"J1": J(), "R1": R("10k"), "R2": R("10k")}, {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "J1.2"], "GND": ["R2.2", "J1.3"]}
    for i in range(3, 45, 2):
        parts[f"R{i}"], parts[f"R{i + 1}"] = R("100k"), R("100k")
        nets["/IN"].append(f"R{i}.1")
        nets["GND"].append(f"R{i + 1}.2")
        nets[f"/M{i}"] = [f"R{i}.2", f"R{i + 1}.1"]
    sc = {"op": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}}
    b = Bench(tmp_path, parts, nets, scenarios=sc, requirements=[{"kind": "sim.voltage", "at": "J1.2", "min": "2.45 V", "max": "2.55 V"}])
    b.project.intent.tolerances = {"R*": {"dist": "uniform", "tolerance": "1 %", "source": "1 % resistors"}}
    r = b.one()
    assert r.verdict is PASS, r.reason
    assert abs(value(r, "voltage min at the tolerance corner") - 2.475) < 1e-5 and abs(value(r, "voltage max at the tolerance corner") - 2.525) < 1e-5


@needs_ngspice
def test_a_two_pin_model_needs_no_roles(tmp_path):
    # F8. R2 is simulated by a two-port model (10k inside): what it does depends on its two nets only. 5 V x 10k / 20k = 2.5 V
    b = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "2.45 V", "max": "2.55 V"}, {"kind": "sim.voltage", "at": "J1.2", "min": "2.51 V", "max": "2.6 V"}],
                models={"J1": CONN, "R2": {"expect_value": "10k", "include": "m.lib", "subckt": "NTC", "pins": ["1", "2"], "source": "test"}},
                files={"m.lib": ".subckt NTC a b\nr1 a b 10k\n.ends\n"})
    by = b.run()
    assert by["Q1"].verdict is PASS and by["Q2"].verdict is FAIL and abs(value(by["Q1"]) - 2.5) < 1e-5, by["Q1"].reason


@needs_ngspice
def test_a_part_whose_roles_nothing_tells_gets_a_concrete_suggestion(tmp_path):
    # F8. A three-pin shunt reference on a symbol with passive pins K, A and REF: no sound default, so its roles are asked for; the
    # suggestion comes from the names (REF is an input), not '...'
    lib = ".subckt SHUNT k a ref\nr1 k a 10k\nrr ref a 1meg\n.ends\n"
    nets = {"/IN": ["J1.1", "R1.1"], "/K": ["R1.2", "U1.1", "U1.3", "J1.2"], "GND": ["U1.2", "J1.3"]}
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "U1": ("Ref", "SHUNT", "TL431")}, nets, models={"J1": CONN, "U1": {"expect_value": "TL431", "include": "m.lib",
              "subckt": "SHUNT", "pins": ["1", "2", "3"], "source": "test"}}, scenarios=op(), files={"m.lib": lib},
              requirements=[{"kind": "sim.voltage", "at": "J1.2", "min": "0 V", "max": "5 V"}])
    typed(b, pins={"1": ("K", "passive"), "2": ("A", "passive"), "3": ("REF", "passive")})
    r = b.one()
    assert r.verdict is IND and "..." not in r.reason and '"3": input' in r.reason, r.reason


@needs_ngspice
def test_a_pin_the_model_uses_cannot_be_said_to_be_unconnected(tmp_path):
    # the model's vn port carries rq and the output reference: a binding that calls that pin 'nc' would hide a missing supply
    b = Bench(tmp_path, {"J1": J(), "U1": ("Amp", "OPA", "OPA")}, {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4"]},
              models={"J1": CONN, "U1": amp(roles={**ROLES, "2": "nc"})}, scenarios=supplied(), files={"m.lib": MODELS},
              requirements=[{"kind": "sim.voltage", "at": "U1.1", "min": "0.99 V", "max": "1.01 V"}])
    r = b.one()
    assert r.verdict is NV and "not connected (nc)" in r.reason, r.reason


def test_a_start_that_both_copies_share_is_no_departure():
    # Linux CI (degen): both copies move 30 mV from where the solver started them, the same way and still accelerating at the end of
    # the span, while the kick's own effect dies away: what the solver started them at, not an equilibrium that is left
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-8
    drift = lambda x: 0.03 * (x / span) ** 3      # noqa: E731
    kick = lambda x: 1e-4 * math.exp(-(x - span / 50) / 1e-9) if x > span / 50 else 0.0      # noqa: E731
    state, why = _leaves(deck(False), plot_of(1001, span, lambda x: 1.356 + drift(x), lambda x: 1.356 + drift(x) + kick(x)), span, True)
    assert state == "", why


def test_a_state_both_copies_leave_with_the_kicked_one_first_is_left():
    # the same 5 mV drift, but the kicked copy departs from the other far sooner: the equilibrium is left
    from circuitique.verify.spice.simulate import _leaves
    span = 2e-6
    a = lambda x: 1.356 + 5e-3 * (x / span) ** 3      # noqa: E731
    b = lambda x: a(x) + (min(1.0, 1e-4 * math.exp((x - span / 50) / 1e-7)) if x > span / 50 else 0.0)      # noqa: E731
    state, why = _leaves(deck(False), plot_of(1001, span, a, b), span, True)
    assert state == "left" and "leaves" in why, why


@pytest.mark.parametrize("con,state", [(FAIL, "differs"), (PASS, "not_established")])
def test_every_simulated_result_says_what_is_known_about_the_board(tmp_path, con, state):
    # F9. A failed board check withdraws the pass; where nothing shows the copper either way, the result stands as one about the netlist
    # and says so, and the run is incomplete
    from circuitique.verify.runner import run_project
    from circuitique.verify.spice import contract
    ev = contract.evaluation(executed="x", measured="2.5 V", gaps=[], compared=PASS)
    sim = FakeEngine("ngspice", ["sim.voltage"], [RequirementResult("V", PASS, "2.5 V", "ngspice", Validity.VALID, Status.COMPLETED, evaluation=ev)])
    drc = FakeEngine("kicad", ["drc.connected"], [RequirementResult("CON", con, "x", "kicad", Validity.VALID, Status.COMPLETED)])
    rep = run_project(board_project(tmp_path), engines=[sim.e, drc.e])
    v = next(r for r in rep["requirements"] if r["id"] == "V")
    assert v["evaluation"]["board"]["state"] == state and rep["outcome"] == ("fail" if con is FAIL else "incomplete"), v


def test_the_reports_numbers_say_whose_they_are_and_whether_they_are_verified(tmp_path):
    # F10
    from circuitique.verify.model import Measurement
    from circuitique.verify.runner import run_project
    sim = FakeEngine("ngspice", ["sim.voltage"], [RequirementResult("V", IND, "x", "ngspice", Validity.VALID, Status.COMPLETED, [Measurement("voltage", 2.5, "V")])])
    sim_res = sim.e.run(None, [])
    sim.e.run = lambda ctx, reqs: EngineResult("ngspice", Status.COMPLETED, "", "1", results=sim_res.results, measurements=[m for r in sim_res.results for m in r.measurements],
                                               inputs=["netlist"])
    rep = run_project(board_project(tmp_path), engines=[sim.e])
    assert rep["measurements"] and rep["measurements"][0]["requirement"] == "V" and rep["measurements"][0]["verified"] is False


@needs_ngspice
def test_a_stat_result_carries_the_layers_too(tmp_path):
    # F10. stat.corners of a 1 % divider: 2.475 V to 2.525 V, inside 2.45 V to 2.55 V
    from test_stats_support import V, bench, run, stat_req
    by = run(bench(tmp_path, [V("2.45 V", "2.55 V")], [stat_req("stat.corners", of="V1")]))
    ev = by["S"].evaluation
    assert by["S"].verdict is PASS and [ev[k]["state"] for k in ("execution", "measurement", "model", "scenario", "limits")] == \
        ["established", "measured", "established", "established", "within"], ev
