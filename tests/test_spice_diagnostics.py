"""Diagnosis of nodes without a DC path, of nodes held only through junctions, and the identity of open bindings.

Every expected value is worked out here (closed form or bisection), never taken from the simulator. The diagnoses explain;
the verdicts are the ones the engine gave before they existed."""
import json
import math

import pytest
import yaml

from circuitique.verify.engines.ngspice import NgspiceEngine
from circuitique.verify.model import Finding, Validity, Verdict, plain
from circuitique.verify.project import ProjectError
from circuitique.verify.spice.bindings import parse_binding
from circuitique.verify.spice.deck import build_deck, held_weakly
from test_spice_support import Bench, C, J, R, needs_ngspice, op, value

PASS, FAIL, NV, IND = Verdict.PASS, Verdict.FAIL, Verdict.NOT_VERIFIED, Verdict.INDETERMINATE
VT = 1.380649e-23 * 300.15 / 1.602176634e-19        # thermal voltage at the default 27 degC
LIB = """.model DLO D(is=1e-14 n=1)
.model DHI D(is=1e-12 n=1)
.subckt AMP2 inp out ref
e1 out ref inp ref 2
.ends
.subckt BEADC a b
c1 a b 1n
.ends
"""
OPEN_J1 = {"J1": {"expect_value": "Conn", "open": True}}
MID = {"kind": "sim.voltage", "at": "R2.1", "min": "2.4 V", "max": "2.6 V"}


def D(v):
    return ("Device", "D", v)


def diode(v):          # Device:D: pin 1 is the cathode, pin 2 the anode; a D model's ports are anode, cathode
    return {"expect_value": v, "include": "m.lib", "model": v, "type": "D", "pins": ["2", "1"], "source": "test"}


AMP2 = {"expect_value": "AMP2", "include": "m.lib", "subckt": "AMP2", "pins": ["1", "2", "3"], "source": "test", "fidelity": "ideal gain of 2",
        "roles": {"1": "input", "2": "output", "3": "passive"}}


def audio(tmp_path, models=None, scenarios=None, extra_parts=None, extra_nets=None):
    """A 10k/10k divider (MID = 2.5 V from 5 V) feeding a headphone jack through C1 and a test point through C2."""
    parts = {"J1": J(), "R1": R("10k"), "R2": R("10k"), "C1": C("1uF"), "C2": C("100nF"), "J2": ("Connector_Audio", "AudioJack3", "AudioJack3"),
             "TP1": ("Connector", "TestPoint", "TP"), **(extra_parts or {})}
    nets = {"IN": ["J1.1", "R1.1"], "MID": ["R1.2", "R2.1", "C1.1", "C2.1"], "EAR": ["C1.2", "J2.3"], "TPN": ["C2.2", "TP1.1"],
            "GND": ["R2.2", "J1.3", "J2.1"], **(extra_nets or {})}
    models = models if models is not None else {**OPEN_J1, "J2": {"expect_symbol": "Connector_Audio:AudioJack3", "open": True},
                                                "TP1": {"expect_symbol": "Connector:TestPoint", "open": True}}
    return Bench(tmp_path, parts, nets, models=models, scenarios=scenarios or op("5 V"), requirements=[MID], files={"m.lib": LIB})


def placeholders(template: str) -> list:
    """Every leaf value of a template that is not a pin anchor or a load kind."""
    out = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k not in ("a", "kind"):
                    walk(v)
        else:
            out.append(x)
    walk(yaml.safe_load(template))
    return out


# ---- nodes without a DC path: scenario, model and design

@needs_ngspice
def test_open_jack_and_test_point_are_a_scenario_matter(tmp_path):
    b = audio(tmp_path)
    r = b.one()
    assert r.verdict is IND and r.validity is Validity.NONE and r.measurements == []          # as before: not simulated
    assert "no DC path" in r.reason and "J2.3" in r.reason and "TP1.1" in r.reason and "state a load" in r.reason.lower()
    [f] = b.res.findings
    assert f.kind == "sim.floating" and f.items == ["op", "EAR", "TPN"]                       # the key of the finding is unchanged
    groups = f.detail["diagnosis"]
    assert groups == r.evaluation["diagnosis"]
    assert [(g["class"], g["nets"]) for g in groups] == [("scenario", ["EAR"]), ("scenario", ["TPN"])]
    assert [(p["pin"], p["kind"]) for p in groups[0]["pins"]] == [("C1.2", "capacitor"), ("J2.3", "Connector_Audio:AudioJack3, connector")]
    assert [p["pin"] for p in groups[1]["pins"]] == ["C2.2", "TP1.1"]
    assert all(p["why"] for g in groups for p in g["pins"]) and "J2.3" in groups[0]["missing"]
    for g, pin in zip(groups, ("J2.3", "TP1.1")):
        t = yaml.safe_load(g["template"])
        [(name, load)] = t["loads"].items()
        assert load["a"] == pin and load["kind"] == "R"
        assert all(str(v).startswith("<ENGINEER:") for v in placeholders(g["template"]))       # b and value are the engineer's
        assert not any(v in g["template"] for v in ("10k", "1uF", "100nF", "AudioJack3"))      # nothing of the design's values
    ev = r.evaluation
    assert ev["scenario"]["state"] == "not_established" and ev["model"]["state"] == "not_assessed"
    assert [m["fact"] for m in ev["scenario"]["missing"]] == [g["summary"] for g in groups]
    assert all("<ENGINEER:" in m["how"] for m in ev["scenario"]["missing"])


@needs_ngspice
def test_the_stated_loads_give_the_divider_its_operating_point(tmp_path):
    # the remedy filled in by the engineer: what is attached at the jack and the test point in this scenario
    loads = {"J2_3": {"kind": "R", "a": "J2.3", "b": "J2.1", "value": "32 ohm"}, "TP1_1": {"kind": "R", "a": "TP1.1", "b": "J1.3", "value": "10 Mohm"}}
    b = audio(tmp_path, scenarios=op("5 V", loads=loads))
    r = b.one()
    assert r.verdict is PASS and abs(value(r) - 5 * 10 / (10 + 10)) < 1e-9 and b.res.findings == []      # C1 and C2 pass no DC
    assert "diagnosis" not in r.evaluation


@needs_ngspice
def test_a_resistor_bound_open_is_a_model_matter(tmp_path):
    models = {**OPEN_J1, "R3": {"expect_value": "10k", "open": True}}
    parts, nets = {"R3": R("10k")}, {"EAR": ["C1.2", "R3.1"], "GND": ["R2.2", "J1.3", "R3.2"]}
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "C1": C("1uF"), **parts},
              {"IN": ["J1.1", "R1.1"], "MID": ["R1.2", "R2.1", "C1.1"], **nets}, models=models, scenarios=op("5 V"), requirements=[MID])
    r = b.one()
    assert r.verdict is IND and "no DC path" in r.reason
    [g] = r.evaluation["diagnosis"]
    assert g["class"] == "model" and g["nets"] == ["EAR"] and [p["pin"] for p in g["pins"]] == ["C1.2", "R3.1"]
    assert "although such a part conducts at DC" in g["pins"][1]["why"]
    assert "remove the open binding of R3" in g["remedy"] and g["template"] == ""
    assert r.evaluation["model"]["state"] == "not_established" and r.evaluation["model"]["missing"][0]["fact"] == g["summary"]
    # without the open binding the stock resistor is simulated: EAR is held at 0 V, MID is the divider's 2.5 V
    b.project.intent.models = dict(OPEN_J1)
    r = b.one()
    assert r.verdict is PASS and abs(value(r) - 2.5) < 1e-9


@needs_ngspice
def test_a_model_without_the_dc_path_of_a_two_terminal_part_is_a_model_matter(tmp_path):
    bead = {"expect_value": "BLM18", "include": "m.lib", "subckt": "BEADC", "pins": ["1", "2"], "source": "test", "fidelity": "capacitance only"}
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "FB1": ("Device", "FerriteBead", "BLM18"), "C3": C("100nF")},
              {"IN": ["J1.1", "R1.1"], "MID": ["R1.2", "R2.1", "FB1.1"], "OUT2": ["FB1.2", "C3.1"], "GND": ["R2.2", "C3.2", "J1.3"]},
              models={**OPEN_J1, "FB1": bead}, scenarios=op("5 V"), requirements=[MID], files={"m.lib": LIB})
    r = b.one()
    assert r.verdict is IND
    [g] = r.evaluation["diagnosis"]
    assert g["class"] == "model" and g["nets"] == ["OUT2"]
    fb = next(p for p in g["pins"] if p["pin"] == "FB1.2")
    assert fb["kind"] == "model BEADC" and fb["role"] == "passive" and "no DC path from this pin" in fb["why"]
    assert "pin 2" in g["template"] and all(str(v).startswith("<ENGINEER:") for v in placeholders(g["template"]))


@needs_ngspice
def test_an_input_on_a_coupling_capacitor_only_is_a_design_matter(tmp_path):
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "C4": C("1uF"), "U1": ("Amp", "AMP2", "AMP2"), "R5": R("10k")},
              {"IN": ["J1.1", "R1.1"], "MID": ["R1.2", "R2.1", "C4.1"], "IN2": ["C4.2", "U1.1"], "OUT": ["U1.2", "R5.1", "J1.2"],
               "GND": ["R2.2", "R5.2", "U1.3", "J1.3"]},
              models={**OPEN_J1, "U1": AMP2}, scenarios=op("5 V"), requirements=[MID], files={"m.lib": LIB})
    r = b.one()
    assert r.verdict is IND
    [g] = r.evaluation["diagnosis"]
    assert g["class"] == "design" and g["nets"] == ["IN2"] and g["template"] == ""
    u1 = next(p for p in g["pins"] if p["pin"] == "U1.1")
    assert u1["role"] == "input" and u1["kind"] == "model AMP2"
    assert g["summary"].startswith("the netlist has no resistor, inductor or source path from IN2 to ground")
    assert "leakage and bias currents" in g["summary"]


@needs_ngspice
@pytest.mark.parametrize("fixture", ["scenario", "model", "design"])
def test_no_diagnosis_says_that_a_net_floats(tmp_path, fixture):
    if fixture == "scenario":
        b = audio(tmp_path)
    elif fixture == "model":          # a 1M bleed resistor on the test point, bound open
        models = {**OPEN_J1, "J2": {"expect_symbol": "Connector_Audio:AudioJack3", "open": True},
                  "TP1": {"expect_symbol": "Connector:TestPoint", "open": True}, "R9": {"expect_value": "1M", "open": True}}
        b = audio(tmp_path, models=models, extra_parts={"R9": R("1M")},
                  extra_nets={"TPN": ["C2.2", "TP1.1", "R9.1"], "GND": ["R2.2", "J1.3", "J2.1", "R9.2"]})
    else:                             # the test point moved to ground: nothing but C2 is left on TPN
        b = audio(tmp_path, extra_nets={"TPN": ["C2.2"], "GND": ["R2.2", "J1.3", "J2.1", "TP1.1"]})
    r = b.one()
    text = json.dumps([r.reason, plain(r.evaluation), [(f.message, f.detail) for f in b.res.findings]])
    assert r.verdict is IND and "floats" not in text.lower() and "floating" not in text.lower() and "physically" not in text.lower()
    assert fixture in {g["class"] for g in r.evaluation["diagnosis"]}


@needs_ngspice
def test_pins_inside_a_group_and_a_current_load(tmp_path):
    sc = op("5 V", loads={"IL": {"kind": "I", "a": "J2.3", "b": "J1.3", "value": "1 mA"}})
    b = audio(tmp_path, scenarios=sc, extra_parts={"R4": R("1k"), "C6": C("1nF")},
              extra_nets={"EAR": ["C1.2", "R4.1"], "EAR2": ["R4.2", "C6.1", "J2.3"], "GND": ["R2.2", "J1.3", "J2.1", "C6.2"]})
    r = b.one()
    g = r.evaluation["diagnosis"][0]
    assert g["class"] == "scenario" and g["nets"] == ["EAR", "EAR2"]
    why = {p["pin"]: p["why"] for p in g["pins"]}
    assert why["R4.1"].startswith("it leads only to EAR2") and why["R4.2"].startswith("it leads only to EAR,")
    assert g["other"] == [{"element": "load IL", "kind": "current source of the scenario", "why": "a current source sets a current, not a voltage"}]


@needs_ngspice
def test_a_ground_anchor_on_a_net_nothing_simulated_uses(tmp_path):
    sc = {"op": {"ground": "J1.2", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}}, "analysis": {"type": "op"}}}
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "TP1": ("Connector", "TestPoint", "TP")},
              {"IN": ["J1.1", "R1.1"], "OUT": ["R1.2", "R2.1"], "GND": ["R2.2", "J1.3"], "SPARE": ["J1.2", "TP1.1"]},
              models={**OPEN_J1, "TP1": {"expect_symbol": "Connector:TestPoint", "open": True}}, scenarios=sc,
              requirements=[{"kind": "sim.voltage", "at": "R2.1", "ref": "J1.3", "min": "2.4 V", "max": "2.6 V"}])
    r = b.one()
    assert r.verdict is IND and r.reason.startswith("not simulated: nothing in the simulated circuit is connected to the ground net")
    [g] = r.evaluation["diagnosis"]
    assert g["class"] == "scenario" and g["nets"] == ["SPARE"] and [p["pin"] for p in g["pins"]] == ["J1.2", "TP1.1"]
    assert list(yaml.safe_load(g["template"])) == ["ground"] and placeholders(g["template"])[0].startswith("<ENGINEER:")
    assert b.res.findings[0].items == ["op", "J1.2"]


# ---- nodes held only through junctions

def junction_level(is_up, is_down, gmin, v=5.0, pull=(0.0, math.inf)):
    """Node between a diode to the supply (anode at the node) and a diode from ground (cathode at the node), both blocking: the level at
    which their currents, each with ngspice's gmin across the junction, cancel. ``pull``: (volts, ohms) of a further path to a fixed
    level. Bisection on a function that falls with the level."""
    def net(x):          # current into the node: through the lower diode and the pull, minus through the upper one
        down = is_down * math.expm1(-x / VT) - gmin * x + (pull[0] - x) / pull[1]
        up = is_up * math.expm1((x - v) / VT) + gmin * (x - v)
        return down - up
    lo, hi = 0.0, v
    for _ in range(200):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if net(m) > 0 else (lo, m)
    return lo


def clamp(tmp_path, reqs, amplifier=False):
    """IN held only by two blocking diodes of different leakage (DLO to the 5 V supply, DHI from ground), optionally followed by an
    amplifier model that takes no input current (OUT = 2 V(IN))."""
    parts = {"J1": J(), "D1": D("DLO"), "D2": D("DHI")}
    nets = {"VCC": ["J1.1", "D1.1"], "IN": ["D1.2", "D2.1"], "GND": ["J1.3", "D2.2"]}
    models = {**OPEN_J1, "D1": diode("DLO"), "D2": diode("DHI")}
    if amplifier:
        parts.update({"U1": ("Amp", "AMP2", "AMP2"), "R1": R("10k")})
        nets.update({"IN": ["D1.2", "D2.1", "U1.1"], "OUT": ["U1.2", "R1.1", "J1.2"], "GND": ["J1.3", "D2.2", "U1.3", "R1.2"]})
        models["U1"] = AMP2
    return Bench(tmp_path, parts, nets, models=models, scenarios=op("5 V"), requirements=reqs, files={"m.lib": LIB})


@needs_ngspice
def test_a_node_held_by_blocking_junctions_explains_the_uncertainty(tmp_path):
    # the finer run has gmin 1e-15, the other ngspice's default 1e-12: IN sits where the leakage of D2 meets that of D1 plus gmin
    fine, coarse = junction_level(1e-14, 1e-12, 1e-15), junction_level(1e-14, 1e-12, 1e-12)
    assert abs(fine - VT * -math.log(1 - (1e-14 + 5e-15) / 1e-12)) < 2e-6 and abs(coarse - (1e-14 + 5e-12 - 1e-12) / 2e-12) < 1e-3
    b = clamp(tmp_path, [{"kind": "sim.voltage", "at": "D2.1", "min": "1 V"}])
    r = b.one()
    assert r.verdict is IND and "too close to decide (numerical uncertainty" in r.reason          # the verdict of the judge, as before
    assert abs(value(r) / fine - 1) < 0.02
    [g] = r.evaluation["diagnosis"]
    assert g["kind"] == "held_by_junctions" and g["class"] == "design" and g["nets"] == ["IN"]
    assert g["held_by"] == [{"pin": "D1.2", "kind": "diode", "via": "junction"}, {"pin": "D2.1", "kind": "diode", "via": "junction"}]
    [run] = g["runs"]
    assert run["net"] == "IN" and run["fine"] == value(r) and abs(run["coarse"] / coarse - 1) < 0.01
    assert "IN is held only through D1.2, D2.1 (junctions)" in r.reason and "gmin" in r.reason and "float" not in r.reason


@needs_ngspice
def test_a_bias_further_down_the_chain_gets_the_explanation_too(tmp_path):
    fine, coarse = junction_level(1e-14, 1e-12, 1e-15), junction_level(1e-14, 1e-12, 1e-12)
    b = clamp(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "1.6 V"}], amplifier=True)
    r = b.one()
    assert r.verdict is IND and abs(value(r) / (2 * fine) - 1) < 0.02         # OUT = 2 V(IN); the amplifier takes no input current
    [g] = r.evaluation["diagnosis"]
    assert g["nets"] == ["IN"] and [h["pin"] for h in g["held_by"]] == ["D1.2", "D2.1"] and abs(g["runs"][0]["coarse"] / coarse - 1) < 0.01
    assert "minimum 1.6 V: too close to decide (numerical uncertainty" in r.reason and ". IN is held only through D1.2, D2.1" in r.reason


@needs_ngspice
def test_a_fault_cell_left_undecided_by_a_weakly_held_node_is_explained(tmp_path):
    # the bias resistor RB1 (100k from a 1 V divider, 40k/10k from 5 V) holds IN; the fault opens it, which the statistics engine models as
    # 1e9 and then 1e12 ohm. Through 1e12 ohm plus 108k to 1 V, IN is set by the leakage of D1, D2 and by gmin, which the runs set apart
    from test_stats_support import analysis, bench, one, stat_req
    parts = {"J1": J(), "R1": R("40k"), "R2": R("10k"), "RB1": R("100k"), "D1": D("DLO"), "D2": D("DHI"), "U1": ("Amp", "AMP2", "AMP2"), "R3": R("10k")}
    nets = {"VCC": ["J1.1", "R1.1", "D1.1"], "REF": ["R1.2", "R2.1", "RB1.1"], "IN": ["RB1.2", "D1.2", "D2.1", "U1.1"], "OUT": ["U1.2", "R3.1", "J1.2"],
            "GND": ["J1.3", "R2.2", "D2.2", "U1.3", "R3.2"]}
    b = bench(tmp_path, [{"id": "B1", "kind": "sim.voltage", "at": "J1.2", "min": "1.9 V", "max": "2.1 V"}],
              [stat_req("fault.response", "F", of=["B1"], faults=["RB1_open"], expect="detected")], faults={"RB1_open": {"open": "RB1.2"}},
              parts=parts, nets=nets, models={**OPEN_J1, "D1": diode("DLO"), "D2": diode("DHI"), "U1": AMP2}, files={"m.lib": LIB}, scenarios=op("5 V"))
    pull = (5 * 10 / 50, 1e12 + 100e3 + 40e3 * 10e3 / 50e3)
    fine, coarse = junction_level(1e-14, 1e-12, 1e-15, pull=pull), junction_level(1e-14, 1e-12, 1e-12, pull=pull)
    assert abs(coarse - (1e-14 + 5e-12) / 3e-12) < 1e-3                 # 1.67 V: (1 - V) 1e-12 + Is1 + 5 gmin = Is2 + 2 gmin V
    r = one(b)
    cell = analysis(r)["matrix"]["RB1_open"]["B1"]
    assert r.verdict is IND and cell["class"] == "indeterminate" and "too close to decide (numerical uncertainty" in cell["why"]
    assert "IN is held only through D1.2, D2.1 (junctions) and fault RB1_open (resistances of 100 Mohm or more)" in cell["why"]
    [g] = cell["diagnosis"]
    assert {"element": "fault RB1_open", "kind": "resistance of 1e+12 ohm", "via": "a resistance of 100 Mohm or more"} in g["held_by"]
    [run] = g["runs"]
    assert run["net"] == "IN" and abs(run["fine"] / fine - 1) < 0.02 and abs(run["coarse"] / coarse - 1) < 0.01
    assert r.evaluation["diagnosis"] == cell["diagnosis"] and cell["why"] in r.reason


@needs_ngspice
def test_tolerance_corners_left_undecided_are_explained(tmp_path):
    from test_stats_support import bench, one, stat_req
    reqs = [{"id": "B1", "kind": "sim.voltage", "at": "J1.2", "min": "1.6 V"}]
    b = clamp(tmp_path, [], amplifier=True)
    b = bench(tmp_path, reqs, [stat_req("stat.corners", "C", of="B1")], parts=b.parts, nets=b.nets, models=b.project.intent.models, files={"m.lib": LIB},
              scenarios=op("5 V"))
    r = one(b)
    assert r.verdict is IND and "IN is held only through D1.2, D2.1 (junctions)" in r.reason
    assert r.evaluation["diagnosis"][0]["nets"] == ["IN"]


@needs_ngspice
def test_in_a_sweep_the_runs_are_compared_at_its_first_point(tmp_path):
    fine, coarse = junction_level(1e-14, 1e-12, 1e-15, v=4.0), junction_level(1e-14, 1e-12, 1e-12, v=4.0)
    assert abs(coarse - (1e-14 + 4e-12 - 1e-12) / 2e-12) < 1e-3          # 1.505 V where the supply is 4 V
    b = clamp(tmp_path, [{"kind": "sim.dc_sweep_bounds", "at": "D2.1", "from": "4 V", "to": "6 V", "min": "1 V"}])
    b.project.intent.scenarios["op"]["analysis"] = {"type": "dc", "source": "VIN", "start": "4 V", "stop": "6 V", "step": "0.5 V"}
    r = b.one()
    assert r.verdict is IND
    [run] = r.evaluation["diagnosis"][0]["runs"]
    assert run["at"] == "at VIN = 4 V" and abs(run["fine"] / fine - 1) < 0.02 and abs(run["coarse"] / coarse - 1) < 0.01


@needs_ngspice
def test_a_junction_node_carrying_forward_current_gets_no_diagnosis(tmp_path):
    # VCC - R1 (10k) - A - D1 - B - D2 - GND: B is reached only through junctions, but the runs agree, so nothing is attached
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "D1": D("DLO"), "D2": D("DLO")},
              {"VCC": ["J1.1", "R1.1"], "A": ["R1.2", "D1.2"], "B": ["D1.1", "D2.2", "J1.2"], "GND": ["J1.3", "D2.1"]},
              models={**OPEN_J1, "D1": diode("DLO"), "D2": diode("DLO")}, files={"m.lib": LIB}, scenarios=op("5 V"),
              requirements=[{"kind": "sim.voltage", "at": "J1.2", "min": "0.5 V", "max": "0.7 V"}])
    lo, hi = 0.0, 2.5               # equal diodes carry equal currents, so A is at 2 V(B): (5 - 2 vb) / 10k = Is (exp(vb / VT) - 1)
    for _ in range(200):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if (5 - 2 * m) / 1e4 > 1e-14 * math.expm1(m / VT) else (lo, m)
    deck = build_deck(b.design, b.project, "op")
    assert [g["nets"] for g in held_weakly(deck)] == [["B"]]           # topologically it is held only through junctions ...
    r = b.one()
    assert r.verdict is PASS and abs(value(r) - lo) < 1e-5
    assert "diagnosis" not in r.evaluation and "held only" not in r.reason      # ... but nothing makes its level uncertain


@needs_ngspice
def test_held_weakly_ignores_what_a_model_holds_firmly(tmp_path):
    # the amplifier's output is held by the model itself (a controlled source): OUT is no weak node, IN is
    b = clamp(tmp_path, [], amplifier=True)
    deck = build_deck(b.design, b.project, "op")
    assert [g["nets"] for g in held_weakly(deck)] == [["IN"]]


# ---- what is written to a report

def test_a_finding_without_detail_is_written_as_before():
    assert list(plain(Finding("e", "k", "m", ["a"], "warning"))) == ["engine", "kind", "message", "items", "severity"]
    f = Finding("e", "k", "m", ["a"], detail={"diagnosis": [{"class": "design"}]})
    assert list(plain(f)) == ["engine", "kind", "message", "items", "severity", "detail"] and f.key == ("e", "k", ("a",))


@needs_ngspice
def test_a_result_without_diagnosis_has_no_trace_of_it(tmp_path):
    b = audio(tmp_path, scenarios=op("5 V", loads={"J2_3": {"kind": "R", "a": "J2.3", "b": "J2.1", "value": "32 ohm"},
                                                     "TP1_1": {"kind": "R", "a": "TP1.1", "b": "J1.3", "value": "10 Mohm"}}))
    r = b.one()
    assert "diagnosis" not in json.dumps(plain(r)) and "detail" not in json.dumps([plain(f) for f in b.res.findings])


# ---- open bindings named by their symbol

def tp(tmp_path, value_, binding):
    """The divider with a test point from a project library on its output."""
    return Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "TP9": ("board_lib", "TP_PAD", value_)},
                 {"IN": ["J1.1", "R1.1"], "OUT": ["R1.2", "R2.1", "J1.2", "TP9.1"], "GND": ["R2.2", "J1.3"]},
                 models={**OPEN_J1, "TP9": binding}, scenarios=op("5 V"), requirements=[MID])


@needs_ngspice
def test_an_open_binding_by_symbol_alone_where_the_value_is_the_symbol_name(tmp_path):
    r = tp(tmp_path, "TP_PAD", {"expect_symbol": "board_lib:TP_PAD", "open": True}).one()
    assert r.verdict is PASS and abs(value(r) - 2.5) < 1e-9


@needs_ngspice
@pytest.mark.parametrize("value_,binding,named", [
    ("TP_EAR", {"expect_symbol": "board_lib:TP_PAD", "open": True}, "symbol"),          # a value of its own may say what the part is
    ("TP_PAD", {"expect_footprint": "F:P", "open": True}, "footprint"),                  # the symbol's name says nothing about a footprint
])
def test_an_open_binding_by_symbol_alone_is_refused_otherwise(tmp_path, value_, binding, named):
    r = tp(tmp_path, value_, binding).one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND
    assert f"names the part by its {named} only" in r.reason and "add expect_value" in r.reason and "expect_field" in r.reason


@needs_ngspice
def test_only_an_open_binding_may_rest_on_the_symbol_name(tmp_path):
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "W1": ("board_lib", "LINK", "LINK")},
              {"IN": ["J1.1", "R1.1"], "OUT": ["R1.2", "R2.1", "J1.2", "W1.1"], "GND": ["R2.2", "J1.3", "W1.2"]},
              models={**OPEN_J1, "W1": {"expect_symbol": "board_lib:LINK", "short": [["1", "2"]]}}, scenarios=op("5 V"), requirements=[MID])
    r = b.one()
    assert r.verdict is NV and "names the part by its symbol only" in r.reason and "add expect_value" in r.reason


@needs_ngspice
def test_a_resistor_bound_open_by_symbol_alone_is_still_refused(tmp_path):
    b = audio(tmp_path, models={**OPEN_J1, "R2": {"expect_symbol": "Device:R", "open": True}})
    r = b.one()
    assert r.verdict is NV and r.validity is Validity.UNBOUND and "R2" in r.reason and "add expect_value" in r.reason


@needs_ngspice
def test_an_identity_mismatch_names_the_key(tmp_path):
    r = audio(tmp_path, models={**OPEN_J1, "J2": {"expect_symbol": "Connector_Generic:*", "open": True},
                                "TP1": {"expect_symbol": "Connector:TestPoint", "open": True}}).one()
    assert r.verdict is NV and "expect_symbol 'Connector_Generic:*' does not match its symbol 'Connector_Audio:AudioJack3'" in r.reason


@pytest.mark.parametrize("raw,key", [({"open": True}, "add expect_value"), ({"expect_symbol": "*", "open": True}, "write the symbol"),
                                     ({"expect_symbol": "Device:R", "include": "m.lib", "model": "X", "type": "D", "pins": ["1", "2"], "source": "s"},
                                      "add expect_value")])
def test_identity_errors_name_the_key_to_add(raw, key):
    with pytest.raises(ProjectError) as e:
        parse_binding("U1", raw)
    assert key in str(e.value)
