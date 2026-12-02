"""The supported-model and supported-scenario contract of a simulated verdict (spice/contract.py), case by case.

Each case below was a pass on the code before the contract (b2efcc0) and is not one now, with the ordinary circuit beside it that
must stay decided. Expected values are worked out by hand: a follower repeats its input, 1/(2 pi R C) for a cutoff, V^2/R for a
power, 1/(2 pi f R C) for an integrator's gain."""
import math

import pytest

from circuitique.verify.model import Capability, EngineResult, RequirementResult, Status, Validity, Verdict
from circuitique.verify.spice.deck import Deck, Element
from circuitique.verify.spice.rawfile import Plot
from circuitique.verify.spice.scenario import Analysis, Scenario
from test_spice_support import Bench, C, J, R, needs_ngspice, value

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
    assert r.verdict is PASS and "also at the tolerance corners" in r.reason, r.reason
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
