"""Found by the acceptance review: passes without evidence, and the ordinary circuits beside them that must stay decided.

Expected values are worked out by hand: an ideal follower repeats its input, a divider halves, 1 - exp(-t/RC), and what is zero
by the kind of analysis (the current of a capacitor and the voltage of an inductor at an operating point)."""
import os
import stat

import pytest

from circuitique.verify.model import Verdict
from circuitique.verify.spice.models import read_model
from test_spice_support import Bench, C, J, L, R, divider, needs_ngspice, op, rc, step, value

PASS, FAIL, IND, NV = Verdict.PASS, Verdict.FAIL, Verdict.INDETERMINATE, Verdict.NOT_VERIFIED
AMP = """.subckt AMP inp inn vp vn out
rid inp inn 1e12
ricm inp vn 1e12
rq vp vn 50k
g1 vn p inp inn 1e-3
rp p vn 1e8
cp p vn 159.15p
eo o vn value={min(max(v(p,vn),0.025),v(vp,vn)-0.025)}
ro o out 100
.ends
.subckt TIMER vcc gg cv out
r1 vcc cv 5k
r2 cv gg 10k
e1 x gg cv gg 1
r3 x out 100
.ends
.subckt PUMP vcc gg cp cm out
rp vcc cp 1k
rm cm gg 1k
e1 x gg vcc gg 2
r3 x out 100
.ends
.subckt OPENC inp vcc gg out
rin inp gg 1e6
rq vcc gg 50k
s1 out gg inp gg SWM
.model SWM SW(vt=0.5 vh=0.05 ron=1 roff=1e9)
.ends
.subckt IDEAL inp inn vp vn out
rid inp inn 1e12
rq vp vn 50k
e1 x vn inp inn 1e5
ro x out 100
.ends
.model DLED D(is=1e-18 n=1.9 rs=2)
.model DS D(is=1e-6 n=1.05 rs=.05)
"""
PINS = {"1": ("", "output"), "2": ("V-", "power_in"), "3": ("+", "input"), "4": ("-", "input"), "5": ("V+", "power_in")}
RANGE = {"voltage": [{"between": ["5", "2"], "min": "1.8 V", "max": "6 V"}]}


def U(v="OPA"):
    return ("Amp", v, v, {})


def amp(rng=True, sub="AMP", **kw):
    return {"expect_value": "OPA", "include": "m.lib", "subckt": sub, "pins": ["3", "4", "5", "2", "1"], "source": "test", **({"valid_range": RANGE} if rng else {}), **kw}


def part(v, sub, pins, rng=None):
    return {"expect_value": v, "include": "m.lib", "subckt": sub, "pins": pins, "source": "test", **({"valid_range": {"voltage": rng}} if rng else {})}


SUPPLY = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4", "R1.1"]}


def bench(path, nets, parts=None, *, models=None, types=None, an=None, src=None, reqs=None, sources=None, loads=None, rng=True, sub="AMP"):
    """Pins of U1 (and of every part named in ``types``) carry KiCad's types and names."""
    sc = {"s": {"ground": "J1.3", "sources": sources or {"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"},
                                                         "VS": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "1 V", **(src or {})}},
                "analysis": an or {"type": "op"}, **({"loads": loads} if loads else {})}}
    b = Bench(path, {"J1": J(), "U1": U(), "R1": R("10k"), **(parts or {})}, nets, scenarios=sc, files={"m.lib": AMP},
              models={"J1": {"expect_value": "Conn", "open": True}, "U1": amp(rng, sub), **(models or {})},
              requirements=reqs or [{"kind": "sim.voltage", "at": "J1.4", "min": "0.99 V", "max": "1.01 V"}])
    f = b.path / "x.net"
    t = f.read_text()
    for ref, pins in {"U1": PINS, **(types or {})}.items():
        for p, (n, kind) in pins.items():
            t = t.replace(f'(node (ref "{ref}") (pin "{p}"))', f'(node (ref "{ref}") (pin "{p}") (pinfunction "{n}_{p}") (pintype "{kind}"))')
    # the symbol of every amplifier, as KiCad lists it: a pin that is on no net is known from here only
    lp = "".join(f'(pin (num "{p}") (name "{n}") (type "{k}"))' for p, (n, k) in {**PINS, **(types or {}).get("U1", {})}.items())
    f.write_text(t.replace("(libraries", f'(libparts (libpart (lib "Amp") (part "OPA") (pins {lp}))) (libraries', 1))
    return b


def without(*pins, **nets):
    """The follower's nets without some pins, and with other nets."""
    out = {k: [p for p in v if p not in pins] for k, v in SUPPLY.items()}
    for k, v in nets.items():
        out[k] = out.get(k, []) + v
    return out


# ---- 1: pins that nothing feeds

LED = {"D2": ("Device", "LED", "LED", {}), "R5": R("1k")}
LEDM = {"D2": {"expect_value": "LED", "include": "m.lib", "model": "DLED", "type": "D", "pins": ["2", "1"], "source": "test"}}
OPEN_NEG = [
    ("absent", without("U1.2"), {}, {}),
    ("alone", without("U1.2", RET=["U1.2"]), {}, {}),
    ("capacitor", without("U1.2", RET=["U1.2", "C9.1"], GND=["C9.2"]), {"C9": C("100nF")}, {}),
    ("unfitted", without("U1.2", RET=["U1.2", "R9.1"], GND=["R9.2"]), {"R9": R("1k", dnp=True)}, {}),
    ("connector", without("U1.2", RET=["U1.2", "J1.5"]), {}, {}),
    ("second_ic", without("U1.2", RET=["U1.2", "U2.2"], VP=["U2.5"], IN=["U2.3"], O2=["U2.1", "U2.4"]), {"U2": U()}, {"U2": amp()}),
    ("own_output", without("U1.2", RET=["U1.2", "R9.1"], OUT=["R9.2"]), {"R9": R("1M")}, {}),      # ground is reached through the part's own output only
    ("led_cathode", without("U1.2", RET=["U1.2", "D2.1"], VP=["R5.1"], A=["R5.2", "D2.2"]), LED, LEDM),
]


@needs_ngspice
@pytest.mark.parametrize("rng", [True, False])
@pytest.mark.parametrize("nets,parts,models", [x[1:] for x in OPEN_NEG], ids=[x[0] for x in OPEN_NEG])
def test_open_return_pin(tmp_path, nets, parts, models, rng):
    # the circuit has no return path at all, so no output voltage is evidence; also not that of the rails (VP is 5 V by the source)
    models = {k: {**v, **({} if rng or k != "U2" else {"valid_range": None})} for k, v in models.items()}
    r = bench(tmp_path, nets, parts, models={k: {a: x for a, x in v.items() if x is not None} for k, v in models.items()}, types={"U2": PINS}, rng=rng,
              reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "5.1 V"}]).one()
    assert r.verdict is IND, r.reason


@needs_ngspice
def test_open_return_pin_is_named(tmp_path):
    b = bench(tmp_path, OPEN_NEG[-1][1], LED, models=LEDM, rng=False, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "5.1 V"}])
    assert "U1.2 is connected to nothing that gives it a voltage (net RET)" in b.one().reason
    assert [f.kind for f in b.res.findings] == ["sim.unfed_pin", "sim.no_supply_range"]


@needs_ngspice
def test_open_return_pin_known_by_its_name_or_range_only(tmp_path):
    """Without pin types: the model's range, or the pin's name in the symbol, says that it is a return pin."""
    nets = without("U1.2", RET=["U1.2", "D2.1"], VP=["R5.1"], A=["R5.2", "D2.2"])
    weak = {p: ("", "passive") for p in PINS}
    named = {**weak, "2": ("V-", "passive")}
    for i, (pins, rng) in enumerate([(weak, True), (named, False)]):
        (tmp_path / str(i)).mkdir()
        b = bench(tmp_path / str(i), nets, LED, models=LEDM, types={"U1": pins}, rng=rng)
        assert any("U1.2 is connected to nothing" in w for w in deck_of(b).unfed)


def deck_of(b, name="s"):
    from circuitique.verify.spice.deck import build_deck
    return build_deck(b.design, b.project, name)


@needs_ngspice
@pytest.mark.parametrize("nets,parts", [
    (without("U1.5", "J1.1", VP=["J1.1", "R9.1"], PP=["U1.5", "C9.1"], GND=["C9.2", "R9.2"]), {"C9": C("100nF"), "R9": R("1k")}),
    (without("U1.5"), {}),
], ids=["capacitor", "absent"])
def test_open_supply_pin(tmp_path, nets, parts):
    r = bench(tmp_path, nets, parts, rng=False, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "5.1 V"}]).one()
    assert r.verdict is IND and "U1.5 is connected to nothing" in r.reason


@needs_ngspice
def test_open_input(tmp_path):
    # AC coupled, no bias resistor: the operating point of the input is wherever leakage takes it
    nets = {**SUPPLY, "IN": ["J1.2", "C9.1"], "INP": ["C9.2", "U1.3"]}
    r = bench(tmp_path, nets, {"C9": C("1uF")}, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "5.1 V"}]).one()
    assert r.verdict is IND and "U1.3 is connected to nothing" in r.reason


@needs_ngspice
def test_an_open_pin_withholds_a_failure_too(tmp_path):
    """A model that supplies its own ground pin can fail a requirement as easily as pass it: the number is kept, the verdict is not given."""
    r = bench(tmp_path, OPEN_NEG[0][1], rng=False, reqs=[{"kind": "sim.voltage", "at": "J1.4", "min": "100 V"}]).one()
    assert r.verdict is IND and "U1.2 is connected to nothing" in r.reason and "Simulation output only" in r.reason
    assert r.evaluation["limits"]["state"] == "violated" and r.evaluation["model"]["state"] == "not_established" and value(r) < 100


SMALL = [{"kind": "sim.voltage", "at": "J1.4", "min": "0.99 V", "max": "1.01 V"}]
DIODE = {"D1": ("Device", "D", "SS14", {})}
DIODEM = {"D1": {"expect_value": "SS14", "include": "m.lib", "model": "DS", "type": "D", "pins": ["2", "1"], "source": "test"}}
FED = [
    ("follower", SUPPLY, {}, {}, {}),
    ("input_by_resistor", {**SUPPLY, "IN": ["J1.2", "R9.1"], "INP": ["R9.2", "U1.3", "C9.1"], "GND": [*SUPPLY["GND"], "C9.2"]}, {"R9": R("10k"), "C9": C("1nF")}, {}, {}),
    ("feedback_resistor", {**SUPPLY, "OUT": ["U1.1", "J1.4", "R1.1", "R9.1"], "FB": ["R9.2", "U1.4"]}, {"R9": R("10k")}, {}, {}),
    ("input_by_second_amplifier", {**SUPPLY, "IN": ["J1.2", "U2.3"], "M": ["U2.1", "U2.4", "U1.3"], "VP": ["J1.1", "U1.5", "U2.5"],
                                   "GND": [*SUPPLY["GND"], "U2.2"]}, {"U2": U()}, {"U2": amp()}, {"U2": PINS}),
    ("supply_by_diode", {**SUPPLY, "VP": ["J1.1", "D1.2"], "VS": ["D1.1", "U1.5", "C9.1"], "GND": [*SUPPLY["GND"], "C9.2"]}, {**DIODE, "C9": C("1uF")}, DIODEM, {}),
    ("supply_by_inductor", {**SUPPLY, "VP": ["J1.1", "L1.1"], "VS": ["L1.2", "U1.5", "C9.1"], "GND": [*SUPPLY["GND"], "C9.2"]}, {"L1": L("10uH"), "C9": C("1uF")}, {}, {}),
    ("ground_by_diode", {**SUPPLY, "GND": ["J1.3", "R1.2", "D1.1"], "RET": ["U1.2", "D1.2"]}, DIODE, DIODEM, {}),
    ("no_types_roles_stated", SUPPLY, {}, {"U1": {**{}, "expect_value": "OPA", "include": "m.lib", "subckt": "AMP", "pins": ["3", "4", "5", "2", "1"], "source": "test",
                                               "valid_range": RANGE, "roles": {"3": "input", "4": "input", "5": "supply", "2": "ground", "1": "output"}}},
     {"U1": {p: ("", "passive") for p in PINS}}),
]


@needs_ngspice
@pytest.mark.parametrize("nets,parts,models,types", [x[1:] for x in FED], ids=[x[0] for x in FED])
def test_fed_circuits_stay_decided(tmp_path, nets, parts, models, types):
    r = bench(tmp_path, nets, parts, models=models, types=types, reqs=SMALL).one()
    assert r.verdict is PASS and abs(value(r) - 1) < 0.01, r.reason


@needs_ngspice
def test_parts_that_bias_their_own_pins_stay_decided(tmp_path):
    """A timer's control pin (2/3 of the supply by its own divider) and a charge pump's flying capacitor are wired to capacitors only."""
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R1.2", "C9.2"], "CV": ["U1.3", "C9.1"], "OUT": ["U1.1", "R1.1", "J1.4"], "IN": ["J1.2", "R2.1"], "X": ["R2.2", "J1.5"]}
    timer = part("555", "TIMER", ["5", "2", "3", "1"], [{"between": ["5", "2"], "min": "4.5 V", "max": "16 V"}])
    for roles, want in (({}, IND), ({"3": "biased_input"}, PASS)):
        (tmp_path / str(want)).mkdir()
        r = bench(tmp_path / str(want), nets, {"U1": U("555"), "C9": C("10nF"), "R2": R("1k")}, models={"U1": {**timer, **({"roles": roles} if roles else {})}},
                  types={"U1": {**PINS, "3": ("CV", "input")}}, reqs=[{"kind": "sim.voltage", "at": "J1.4", "min": "3.2 V", "max": "3.4 V"}]).one()
        assert r.verdict is want and abs(value(r) - 5 * 10 / 15 * 10e3 / 10100) < 1e-3, r.reason
        # without the statement only the model's own divider holds the input: that is the model's, the part need not have it
        assert want is PASS or ("only the model's own input network holds it" in r.reason and 'roles: {"3": biased_input}' in r.reason)
    (tmp_path / "p").mkdir()
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R1.2"], "C+": ["U1.3", "C9.1"], "C-": ["U1.4", "C9.2"], "OUT": ["U1.1", "R1.1", "J1.4"], "IN": ["J1.2", "R2.1"], "X": ["R2.2", "J1.5"]}
    pump = part("PMP", "PUMP", ["5", "2", "3", "4", "1"], [*RANGE["voltage"], {"between": ["1", "2"], "min": "0 V", "max": "12 V"}])
    for roles, want in (({}, IND), ({"3": "passive", "4": "passive"}, PASS)):     # the flying capacitor's pins have no type that says what they are
        (tmp_path / f"p{want}").mkdir()
        r = bench(tmp_path / f"p{want}", nets, {"U1": U("PMP"), "C9": C("10nF"), "R2": R("1k")}, models={"U1": {**pump, **({"roles": roles} if roles else {})}},
                  types={"U1": {**PINS, "3": ("C1+", "passive"), "4": ("C1-", "passive")}}, reqs=[{"kind": "sim.voltage", "at": "J1.4", "min": "9.8 V", "max": "10 V"}]).one()
        assert r.verdict is want and abs(value(r) - 10 * 10e3 / 10100) < 1e-3, r.reason
        assert want is PASS or "the role of pin 3, 4 is not known" in r.reason


def test_which_ports_a_model_holds_itself():
    f = read_model(AMP.encode())
    assert f.held_ports("TIMER") == [True] * 4 and f.held_ports("AMP") == [False, False, True, True, True]
    f = read_model(b".subckt A a b\nr1 a b 2meg\n.ends\n.subckt B a b\nr1 a b 100k\n.ends\n.subckt CC a b\nd1 a b DX\n.ends\n.model DX D(is=1f)\n.subckt DD a b\nx1 a b B\n.ends")
    assert [f.held_ports(x) for x in ("A", "B", "CC", "DD")] == [[False] * 2, [True] * 2, [False] * 2, [True] * 2]


# ---- 2 and 3: sources that do not do what the scenario says

PULSE = {"initial": "5 V", "pulsed": "100 V", "delay": "1 ms", "rise": "1 us", "fall": "1 us", "width": "10 ms"}
SINE = {"offset": "2 V", "amplitude": "1 V", "frequency": "1 kHz"}
TRAN = {"type": "tran", "stop": "2 ms", "max_step": "10 us"}
OPA, ACA, DCA = {"type": "op"}, {"type": "ac", "start": "10 Hz", "stop": "10 kHz"}, {"type": "dc", "source": "VIN", "start": "0 V", "stop": "5 V", "step": "0.1 V"}
BND = {"kind": "sim.tran_bounds", "at": "J1.2", "from": "0 s", "to": "2 ms", "max": "60 V"}
SWP = {"kind": "sim.dc_sweep_bounds", "at": "J1.2", "from": "0 V", "to": "5 V", "max": "2.6 V"}
GAIN = {"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "V/V", "min": 0.49, "max": 0.51}
DROP = {"kind": "sim.voltage", "at": "J1.2", "max": "2.6 V"}


def source(an, **src):
    return {"s": {"ground": "J1.3", "sources": {"VIN": {"kind": "V", "plus": "J1.1", "minus": "J1.3", **src}}, "analysis": an}}


@needs_ngspice
@pytest.mark.parametrize("an,req,src,why", [
    (OPA, DROP, {"sine": SINE}, "sine does not act in this analysis (op)"),
    (OPA, DROP, {"pulse": {**PULSE, "initial": "0 V"}}, "pulse does not act"),
    (OPA, DROP, {"pwl": [["0 s", "1 V"], ["1 s", "9 V"]]}, "pwl does not act"),
    (ACA, GAIN, {"sine": SINE, "ac": "1 V"}, "sine does not act in this analysis (ac)"),
    (DCA, SWP, {"sine": SINE}, "sine does not act in this analysis (dc)"),
    (TRAN, BND, {"dc": "24 V", "pulse": PULSE}, "contradicts its pulse, which starts at 5"),
    (TRAN, BND, {"dc": "0 V", "sine": SINE}, "contradicts its sine, which starts at 2"),
    (TRAN, BND, {"pulse": {**PULSE, "delay": "100 ms"}}, "after the end of the run"),
    (TRAN, BND, {"pulse": {**PULSE, "delay": "1.9 ms", "rise": "0.2 ms"}}, "reaches its level at 0.0021 s, after the end"),
    (TRAN, BND, {"pwl": [["0 s", "1 V"], ["3 ms", "1 V"], ["4 ms", "200 V"]]}, "pwl still changes after the end"),
    (TRAN, BND, {"sine": {**SINE, "frequency": "400 Hz"}}, "before its sine completes one period"),
    (TRAN, BND, {"sine": {**SINE, "delay": "1.5 ms"}}, "before its sine completes one period"),
    (DCA, SWP, {"dc": "24 V"}, "24 is not part of the sweep"),
])
def test_sources_that_do_not_do_what_the_scenario_says(tmp_path, an, req, src, why):
    r = divider(tmp_path, [req], scenarios=source(an, **src)).one()
    assert r.verdict is NV and why in r.reason and "VIN" in r.reason, r.reason


@needs_ngspice
@pytest.mark.parametrize("an,req,src", [
    (OPA, DROP, {"dc": "2 V", "sine": SINE}),                                        # 1 V
    (ACA, GAIN, {"dc": "2 V", "sine": SINE, "ac": "1 V"}),                           # 0.5
    (DCA, SWP, {"dc": "5 V"}),                                                       # at the edge; 2.5 V at most
    (TRAN, BND, {"pulse": PULSE}),                                                   # 50 V
    (TRAN, BND, {"dc": "5 V", "pulse": PULSE}),
    (TRAN, BND, {"pulse": {**PULSE, "delay": "0 s", "rise": "2 ms"}}),               # a ramp over the whole run
    (TRAN, BND, {"pulse": {**PULSE, "pulsed": "5 V", "delay": "1 s"}}),              # no change that could be missed
    (TRAN, BND, {"pwl": [["0 s", "1 V"], ["2 ms", "100 V"], ["1 s", "100 V"]]}),
    (TRAN, BND, {"sine": {**SINE, "frequency": "500 Hz"}}),                          # exactly one period
])
def test_sources_that_do(tmp_path, an, req, src):
    r = divider(tmp_path, [req], scenarios=source(an, **src)).one()
    assert r.verdict is PASS, r.reason


@needs_ngspice
def test_rating_at_the_dc_value_of_a_moving_source(tmp_path):
    # 24 V peak over 20 kohm: 14.4 mW in each resistor; at the dc value of 12 V only 3.6 mW
    comp = {"R*": {"expect_value": "10k", "source": "ds", "power": {"absolute_maximum": "10 mW"}}}
    req = {"kind": "rating.power", "part": "R1", "basis": "absolute_maximum"}
    s = {"offset": "12 V", "amplitude": "12 V", "frequency": "1 kHz"}
    for i, (an, src, want) in enumerate([(OPA, {"dc": "12 V", "sine": s}, IND), (TRAN, {"sine": s}, FAIL), (OPA, {"dc": "12 V"}, PASS), (OPA, {"dc": "24 V", "sine": s}, FAIL)]):
        (tmp_path / str(i)).mkdir()
        r = divider(tmp_path / str(i), [req], scenarios=source(an, **src), components=comp).one()
        assert r.verdict is want, r.reason


@needs_ngspice
def test_a_transient_without_a_stimulus_says_so(tmp_path):
    r = divider(tmp_path, [{**BND, "max": "2.6 V"}], scenarios=source(TRAN, dc="5 V")).one()
    assert r.verdict is PASS and any("no source changes during this transient" in c for c in r.caveats)
    r = divider(tmp_path, [BND], scenarios=source(TRAN, pulse=PULSE)).one()
    assert not any("no source changes" in c for c in r.caveats)


# ---- 4: zero by the kind of analysis

@needs_ngspice
def test_zero_by_the_kind_of_analysis(tmp_path):
    parts = {"J1": J(), "R1": R("10"), "C1": C("100uF"), "L1": L("10uH"), "R2": R("100")}
    nets = {"IN": ["J1.1", "R1.1"], "A": ["R1.2", "C1.1", "L1.1"], "B": ["L1.2", "R2.1", "J1.2"], "GND": ["C1.2", "R2.2", "J1.3"]}
    comp = {"C1": {"expect_value": "100uF", "source": "ds", "voltage": {"absolute_maximum": "16 V"}, "current": {"absolute_maximum": "1 mA"}, "power": {"absolute_maximum": "1 mW"}},
            "L1": {"expect_value": "10uH", "source": "ds", "voltage": {"absolute_maximum": "1 mV"}, "current": {"absolute_maximum": "200 mA"}, "power": {"absolute_maximum": "1 mW"}}}
    zero = [{"kind": "rating.current", "part": "C1", "basis": "absolute_maximum"}, {"kind": "rating.power", "part": "C1", "basis": "absolute_maximum"},
            {"kind": "rating.voltage", "part": "L1", "basis": "absolute_maximum"}, {"kind": "rating.power", "part": "L1", "basis": "absolute_maximum"}]
    at_op = [{"kind": "sim.current", "through": "C1", "max": "1 mA"}, {"kind": "sim.power", "part": "L1", "max": "1 mW"}, {"kind": "sim.voltage", "at": "L1.1", "ref": "L1.2", "max": "1 mV"}]
    fine = [{"kind": "rating.voltage", "part": "C1", "basis": "absolute_maximum"}, {"kind": "rating.current", "part": "L1", "basis": "absolute_maximum"}]   # 12 V * 100/110, 109 mA
    by = Bench(tmp_path, parts, nets, scenarios=op("12 V"), requirements=[*zero, *at_op, *fine], components=comp).run()
    assert [r.verdict for r in by.values()] == [IND] * 7 + [PASS] * 2, [r.reason for r in by.values()]
    by = Bench(tmp_path, parts, nets, scenarios=source({**DCA, "stop": "12 V"}, dc="12 V"), requirements=[*zero, *fine], components=comp).run()
    assert [r.verdict for r in by.values()] == [IND] * 4 + [PASS] * 2
    # below a minimum it is still a failure
    assert Bench(tmp_path, parts, nets, scenarios=op("12 V"), requirements=[{"kind": "sim.current", "through": "C1", "min": "1 mA"}]).one().verdict is FAIL


# ---- 5: an output outside the supply

@needs_ngspice
@pytest.mark.parametrize("dc,an,want", [("0.5 V", ACA, IND), ("0.5 V", OPA, IND), ("20 mV", ACA, PASS), ("20 mV", OPA, PASS)])
def test_output_outside_the_supply(tmp_path, dc, an, want):
    # gain 100, no rails in the model: 0.5 V in would need 50 V out of a 5 V part; 20 mV gives 2 V
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R1.2"], "IN": ["J1.2", "U1.3"], "FB": ["R1.1", "R2.1", "U1.4"], "OUT": ["R2.2", "U1.1", "J1.4"]}
    req = {"kind": "sim.ac_gain", "at": "J1.4", "input": "VS", "frequency": "1 kHz", "unit": "dB", "min": "39 dB", "max": "41 dB"} if an is ACA else \
        {"kind": "sim.voltage", "at": "J1.4", "min": "1.9 V", "max": "101 V"}
    r = bench(tmp_path, nets, {"R1": R("1k"), "R2": R("99k")}, sub="IDEAL", an=an, src={"dc": dc, "ac": "1 V"}, reqs=[req]).one()
    assert r.verdict is want, r.reason
    if want is IND:
        assert "its output pin 1 lies 4" in r.reason and "state a range for pin 1" in r.reason and "above its supply" in r.reason


@needs_ngspice
def test_an_integrator_without_dc_feedback_that_runs_into_nowhere(tmp_path):
    # 0.2 mV at DC with an open loop gain of 1e5: -20 V at the output; the gain of 1/(2 pi f R C) = 1 at 1 kHz is computed there
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "U1.3", "R9.2"], "IN": ["J1.2", "R1.1"], "FB": ["R1.2", "C1.1", "U1.4"], "OUT": ["C1.2", "U1.1", "J1.4", "R9.1"]}
    r = bench(tmp_path, nets, {"C1": C("15.9nF"), "R9": R("10k")}, sub="IDEAL", an=ACA, src={"dc": "0.2 mV", "ac": "1 V"},
              reqs=[{"kind": "sim.ac_gain", "at": "J1.4", "input": "VS", "frequency": "1 kHz", "unit": "dB", "min": "-1 dB", "max": "1 dB"}]).one()
    assert r.verdict is IND and "below its supply" in r.reason


@needs_ngspice
@pytest.mark.parametrize("kind,rng,want", [("open_collector", None, PASS), ("output", None, IND), ("output", {"between": ["1", "2"], "min": "0 V", "max": "30 V"}, PASS)])
def test_an_open_collector_may_be_pulled_up_above_the_supply(tmp_path, kind, rng, want):
    # released (input 0 V): 12 V through 10k against 1 Gohm gives 12 V
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2"], "IN": ["J1.2", "U1.3"], "HV": ["J1.5", "R1.1"], "OUT": ["R1.2", "U1.1", "J1.4"]}
    v = {n: {"kind": "V", "plus": p, "minus": "J1.3", "dc": x} for n, p, x in (("VP", "J1.1", "5 V"), ("VS", "J1.2", "0 V"), ("HV", "J1.5", "12 V"))}
    r = bench(tmp_path, nets, {"U1": U("LM393")}, models={"U1": part("LM393", "OPENC", ["3", "5", "2", "1"], [*RANGE["voltage"], *([rng] if rng else [])])},
              types={"U1": {**PINS, "1": ("", kind)}}, sources=v, reqs=[{"kind": "sim.voltage", "at": "J1.4", "min": "11.9 V", "max": "12.1 V"}]).one()
    assert r.verdict is want and abs(value(r) - 12) < 1e-3, r.reason


# ---- 6: nothing arrives

@needs_ngspice
def test_nothing_arrives(tmp_path):
    gain = {"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "dB", "max": "-20 dB"}
    # 1 fF into 1 ohm at 1 kHz: 2 pi f R C = 6.3e-12, that is -224 dB; 1 pF: -164 dB, a real (if good) attenuation
    for c, want in (("0.001pF", IND), ("1pF", PASS)):
        nets = {"IN": ["J1.1", "C1.1"], "OUT": ["C1.2", "R1.1", "J1.2"], "GND": ["R1.2", "J1.3"]}
        b = Bench(tmp_path, {"J1": J(), "C1": C(c), "R1": R("1")}, nets, scenarios=source(ACA, dc="0 V", ac="1 V"),
                  requirements=[gain, {**gain, "unit": "V/V", "max": 0.1}])
        assert {r.verdict for r in b.run().values()} == {want}, [r.reason for r in b.by.values()]


@needs_ngspice
@pytest.mark.parametrize("nets,want", [
    ({"IN": ["J1.1", "R1.1", "C1.1"], "GND": ["J1.3", "R1.2", "C1.2"]}, PASS),       # 5 mA
    ({"IN": ["J1.1", "C1.1"], "A": ["R1.1", "J1.2"], "GND": ["J1.3", "R1.2", "C1.2"]}, IND),        # the supply reaches a capacitor only
])
def test_a_supply_that_supplies_nothing(tmp_path, nets, want):
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k"), "C1": C("1uF")}, nets, scenarios=op(), requirements=[
        {"kind": "sim.current", "through": "VIN", "max": "10 mA"}, {"kind": "sim.current", "through": "VIN", "sign": "signed", "min": "-1 A", "max": "10 mA"}])
    assert [r.verdict for r in b.run().values()] == [want] * 2


# ---- 7: the range a sweep requirement is about

@needs_ngspice
@pytest.mark.parametrize("window,want", [({}, IND), ({"from": "0 V"}, IND), ({"to": "5 V"}, IND), ({"from": "0 V", "to": "5 V"}, PASS), ({"max": "1 V"}, FAIL)])
def test_a_sweep_requirement_states_its_range(tmp_path, window, want):
    r = divider(tmp_path, [{"kind": "sim.dc_sweep_bounds", "at": "J1.2", "max": "2.6 V", **window}], scenarios=source(DCA, dc="0 V")).one()
    assert r.verdict is want and (want is not IND or "does not state the range" in r.reason)


def test_a_sweep_that_does_not_reach_the_stated_range_is_refused(tmp_path):
    from circuitique.verify.engines.ngspice import NgspiceEngine
    b = divider(tmp_path, [{**SWP, "to": "6 V"}], scenarios=source(DCA, dc="0 V"))
    assert any("inside the simulated span" in x for x in NgspiceEngine().validate(b.project))


# ---- 8: the initial condition is not a result

@needs_ngspice
@pytest.mark.parametrize("req,want", [
    ({"kind": "sim.tran_value", "time": "0 s", "min": "3.2 V", "max": "3.4 V"}, IND),
    ({"kind": "sim.tran_value", "time": "1 us", "min": "3.2 V", "max": "3.4 V"}, IND),
    ({"kind": "sim.tran_bounds", "from": "0 s", "to": "1 us", "min": "3.2 V", "max": "3.4 V"}, IND),
    ({"kind": "sim.tran_value", "time": "100 us", "min": "4.3 V", "max": "4.4 V"}, PASS),             # 5 - 1.7 exp(-1) = 4.3746 V
    ({"kind": "sim.tran_value", "time": "0 s", "min": "4 V"}, FAIL),
])
def test_initial_condition_is_not_a_result(tmp_path, req, want):
    sc = source({"type": "tran", "stop": "1 ms", "max_step": "1 us"}, dc="5 V")
    sc["s"]["initial"] = {"J1.2": "3.3 V"}
    r = rc(tmp_path, [{"at": "J1.2", **req}], sc).one()
    assert r.verdict is want, r.reason


@needs_ngspice
def test_a_value_soon_after_a_step_is_a_result(tmp_path):
    # no initial condition: RC = 100 us, 20 us after a 1 V step at 10 us: 1 - exp(-0.2) = 0.18127 V
    r = rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "30 us", "min": "0.18 V", "max": "0.183 V"}], step()).one()
    assert r.verdict is PASS, r.reason


# ---- statistics take the same view

@needs_ngspice
def test_statistics_do_not_count_it_as_ok_either(tmp_path):
    from circuitique.verify.engines.base import Context
    from circuitique.verify.spice import simulate as simmod
    from circuitique.verify.spice.deck import netlist_flags
    from circuitique.verify.stats import evaluate as ev
    b = divider(tmp_path, [{"kind": "sim.dc_sweep_bounds", "at": "J1.2", "max": "2.6 V"}, SWP], scenarios=source(DCA, dc="0 V"))
    (tmp_path / "work").mkdir(exist_ok=True)
    bench_ = ev.Bench(Context(b.project, design=b.design, workdir=str(tmp_path / "work"), timeout=30), simmod.find(), *netlist_flags(b.project), 1, 60)
    reqs = b.project.intent.requirements
    got = bench_.evaluate(bench_.deck("s", reqs), reqs)
    assert [got["Q1"].state, got["Q2"].state] == [ev.UNKNOWN, ev.OK] and got["Q1"].low is None


# ---- 10: the cross-check rests on kicad-cli as well

def _fake(path, version):
    path.write_text(f"#!/bin/sh\necho {version}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.mark.skipif(os.name == "nt", reason="uses a shell script as a stand-in")
def test_cross_check_is_outdated_when_kicad_changes(tmp_path, monkeypatch):
    from circuitique.verify.engines.base import Context
    from circuitique.verify.engines.ngspice import NgspiceEngine
    from circuitique.verify.evidence import assess, make_evidence, recompute_id, snapshot
    from circuitique.verify.model import Capability
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "cfg"))
    exe = _fake(tmp_path / "kicad-cli", "10.0.8")
    cap = Capability("ngspice", True, "47", exe, "external", (), "")
    eng = NgspiceEngine()
    monkeypatch.setattr(eng, "probe", lambda project=None: cap)
    (tmp_path / "x.kicad_sch").write_text("(kicad_sch)")
    evidence = {}
    for name, reqs in (("cross", [{"kind": "sim.deck_matches_kicad", "scenario": None}]), ("sim", [{"kind": "sim.voltage", "at": "J1.2", "max": "3 V"}])):
        monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", exe)
        b = divider(tmp_path, reqs)
        b.project.artifacts["schematic"] = str(tmp_path / "x.kicad_sch")
        (tmp_path / "work").mkdir(exist_ok=True)
        res = eng.run(Context(b.project, design=b.design, workdir=str(tmp_path / "work"), timeout=30), b.project.intent.requirements)
        ev = evidence[name] = make_evidence(res, cap, snapshot(b.project), b.project)
        assert recompute_id(ev) == ev["id"] and ("kicad_cli" in ev["config"]) == (name == "cross")
        for other, says in ((exe, ""), (_fake(tmp_path / "other_build", "10.0.8\n#"), "program file"), (_fake(tmp_path / "newer", "10.0.9"), "10.0.8 -> 10.0.9"),
                            (_fake(tmp_path / "truncated", ""), "10.0.8 -> None"), (str(tmp_path / "gone"), "no longer found")):
            monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", other)
            why = [x for x in assess(b.project, ev, "47", None, None, cap)[1] if "kicad-cli" in x]
            assert (len(why) == 1 and says in why[0]) if says and name == "cross" else not why, (other, why)


@needs_ngspice
def test_a_long_temporary_path_does_not_end_the_simulator(tmp_path):
    from circuitique.verify.spice.simulate import run_text
    from test_spice_support import NGSPICE
    deep = tmp_path / ("x" * 120) / ("y" * 120)
    deep.mkdir(parents=True)
    plot, status, message, _ = run_text("* t\nV1 a 0 DC 1\nR1 a 0 1k\n.save v(a)\n.op\n.end\n", "op", NGSPICE, str(deep), 20)
    assert plot is not None and plot.data["v(a)"][0] == 1.0, (status, message)


@needs_ngspice
@pytest.mark.parametrize("vin,ok", [("0.02 V", True), ("1 V", False)])
def test_an_untyped_amplifier_far_beyond_its_sources_is_no_operating_point(tmp_path, vin, ok):
    """Ideal amplifier without limits, inverting gain 100 (40 dB) on +/-5 V: 20 mV rests at -2 V, 1 V would rest at -100 V."""
    ideal = ".subckt OPA p m vp vn out\nrid p m 1e12\nrq vp vn 50k\nr1 vp vm 1k\nr2 vm vn 1k\ne1 out vm p m 1e5\n.ends\n"
    b = Bench(tmp_path, {"J1": J(), "J2": J(), "U1": ("X", "Y", "Z"), "R1": R("1k"), "R2": R("100k")},
              {"VP": ["J1.1", "U1.5"], "VN": ["J1.2", "U1.2"], "GND": ["J1.3", "U1.3"], "IN": ["J1.4", "R1.1"], "M": ["R1.2", "R2.1", "U1.4"], "OUT": ["R2.2", "U1.1", "J2.1"]},
              models={"J*": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "OPA", "pins": ["3", "4", "5", "2", "1"], "source": "t",
                                                                                "valid_range": {"voltage": [{"between": ["5", "2"], "min": "4 V", "max": "12 V"}]},
                                                                                "roles": {"3": "input", "4": "input", "1": "output"}}},
              scenarios={"s": {"ground": "J1.3", "stability": "assumed", "analysis": {"type": "ac", "start": "1 Hz", "stop": "1 kHz", "points_per_decade": 10},
                               "sources": {"P": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}, "N": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "-5 V"},
                                           "S": {"kind": "V", "plus": "J1.4", "minus": "J1.3", "dc": vin, "ac": "1 V"}}}},
              requirements=[{"kind": "sim.ac_gain", "at": "U1.1", "input": "S", "frequency": "10 Hz", "unit": "dB", "min": "39.5 dB", "max": "40.5 dB"}], files={"m.lib": ideal})
    r = b.one()
    assert r.verdict is (PASS if ok else IND), r.reason


# ---- the supply range a model was made for

OUTPUT = [{"kind": "sim.voltage", "at": "J1.4", "max": "5.1 V"}]
NAMED = {"U1": {p: (n, "passive") for p, (n, _) in PINS.items()}}
BARE_PINS = {"U1": {p: ("", "passive") for p in PINS}}


@needs_ngspice
@pytest.mark.parametrize("rng,types,want", [
    (None, {}, IND),                                                                # supply pins by their types
    (None, NAMED, IND),                                                             # by their names
    ([{"between": ["5", "2"], "min": "0 V", "max": "6 V"}], {}, IND),               # a range that 0 V is part of
    ([{"between": ["5", "2"], "min": "-6 V", "max": "6 V"}], {}, IND),
    ([{"between": ["5", "3"], "min": "0.5 V", "max": "6 V"}], {}, IND),             # says nothing about pin 2
    ([{"between": ["3", "2"], "min": "0.5 V", "max": "6 V"}], {}, IND),             # says nothing about pin 5
    (RANGE["voltage"], {}, PASS),
    ([{"between": ["2", "5"], "min": "-6 V", "max": "-1.8 V"}], {}, PASS),          # the same, the other way round
    ([{"between": ["2", "5"], "min": "-6 V", "max": "-5.5 V"}], {}, IND),           # 5 V is outside it
    (None, BARE_PINS, IND),                                                         # nothing tells what the pins are: the binding has to
])
def test_a_part_with_supply_pins_needs_a_range_that_excludes_zero(tmp_path, rng, types, want):
    b = bench(tmp_path, SUPPLY, models={"U1": {**amp(False), **({"valid_range": {"voltage": rng}} if rng else {})}}, types=types, reqs=SMALL)
    r = b.one()
    assert r.verdict is want, r.reason
    if want is IND and rng is None and types is not BARE_PINS:
        assert 'State in its binding' in r.reason and 'valid_range: {voltage: [{between: ["5", "2"], min: ..., max: ...}]}' in r.reason
        assert [f.kind for f in b.res.findings] == ["sim.no_supply_range"] + (["sim.pin_role_unknown"] if types else [])
    if types is BARE_PINS:
        # the suggestion comes from the model's own port names (inp inn vp vn out on pins 3 4 5 2 1); it is only a suggestion
        assert "the role of pin 1, 2, 3, 4, 5 is not known" in r.reason and 'roles: {"1": output, "2": ground, "3": input, "4": input, "5": supply}' in r.reason
        assert r.evaluation["model"]["state"] == "not_established" and abs(value(r) - 1) < 0.01      # the number is kept


@needs_ngspice
def test_without_a_supply_range_a_failure_is_not_verified_either(tmp_path):
    # the follower gives 1 V; whether its model applies to the supply it gets is not stated, so 1 V > 0.9 V is simulation output only
    r = bench(tmp_path, SUPPLY, rng=False, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "0.9 V"}]).one()
    assert r.verdict is IND and abs(value(r) - 1) < 0.01 and r.evaluation["limits"]["state"] == "violated"
    assert bench(tmp_path, SUPPLY, rng=True, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "0.9 V"}]).one().verdict is FAIL     # with it, a failure


@needs_ngspice
def test_statistics_need_the_supply_range_too(tmp_path):
    from circuitique.verify.engines.base import Context
    from circuitique.verify.spice import simulate as simmod
    from circuitique.verify.spice.deck import netlist_flags
    from circuitique.verify.stats import evaluate as ev
    for rng, want in ((True, ev.OK), (False, ev.UNKNOWN)):
        d = tmp_path / str(rng)
        (d / "work").mkdir(parents=True)
        b = bench(d, SUPPLY, rng=rng, reqs=SMALL)
        run = ev.Bench(Context(b.project, design=b.design, workdir=str(d / "work"), timeout=30), simmod.find(), *netlist_flags(b.project), 1, 60)
        reqs = b.project.intent.requirements
        assert run.evaluate(run.deck("s", reqs), reqs)["Q1"].state == want


@needs_ngspice
@pytest.mark.parametrize("listed", [True, False])
def test_a_supply_pin_the_model_leaves_out(tmp_path, listed):
    # the model has no port for pin 5 (V+), which is open: a follower that works without its supply
    model = ".subckt NOVP inp inn vn out\nrid inp inn 1e9\ne1 x vn inp inn 1e5\nr1 x out 1\n.ends\n"
    nets = {"GND": ["J1.3", "U1.2", "R1.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4", "R1.1"], "VP": ["J1.1", "R2.1"], "X": ["R2.2", "J1.5"]}
    nets.update({"unconnected-(U1-V+-Pad5)": ["U1.5"]} if listed else {})
    b = bench(tmp_path, nets, {"R2": R("1k")}, reqs=SMALL, models={"U1": part("OPA", "NOVP", ["3", "4", "2", "1"], [{"between": ["3", "2"], "min": "0.5 V", "max": "2 V"}])})
    (b.path / "m.lib").write_text(model)
    r = b.one()
    assert r.verdict is IND and "U1.5 is a supply pin that is not connected" in r.reason, r.reason


@needs_ngspice
def test_an_input_resistance_given_by_an_expression_is_no_bias(tmp_path):
    f = read_model(b".subckt A a b params: r=1e9\nr1 a b {r}\n.ends\n.subckt B a b\nr1 a b {2*3}\n.ends")
    assert f.held_ports("A") == f.held_ports("B") == [False, False]
    b = bench(tmp_path, {**SUPPLY, "IN": ["J1.2", "C9.1"], "INP": ["C9.2", "U1.3"]}, {"C9": C("1uF")}, reqs=OUTPUT)
    (b.path / "m.lib").write_text(AMP.replace("rid inp inn 1e12\nricm inp vn 1e12", "rid inp inn {1e12}\nricm inp vn {1e12}"))
    r = b.one()
    assert r.verdict is IND and "U1.3 is connected to nothing" in r.reason


# ---- zero by the kind of analysis, one element away

@needs_ngspice
@pytest.mark.parametrize("kind", ["op", "dc"])
def test_zero_one_element_away(tmp_path, kind):
    """R1 ends at a capacitor, R2 is parallel to an inductor: both carry nothing at DC. R3 carries 5 V / 110 ohm = 45.5 mA, L1 and R4 as well."""
    parts = {"J1": J(), "R1": R("10"), "C1": C("1uF"), "L1": L("1mH"), "R2": R("1k"), "R3": R("100"), "R4": R("10")}
    nets = {"IN": ["J1.1", "R1.1", "L1.1", "R2.1"], "A": ["R1.2", "C1.1"], "B": ["L1.2", "R2.2", "R4.1"], "OUT": ["R4.2", "R3.1", "J1.2"], "GND": ["C1.2", "R3.2", "J1.3"]}
    comp = {f"R{i}": {"expect_value": parts[f"R{i}"][2], "source": "ds", "power": {"absolute_maximum": "0.3 W"}, "current": {"absolute_maximum": "60 mA"},
                      "voltage": {"absolute_maximum": "6 V"}} for i in (1, 2, 3, 4)}
    comp["L1"] = {"expect_value": "1mH", "source": "ds", "current": {"absolute_maximum": "60 mA"}}
    rating = [{"id": f"{k}_R{i}", "kind": f"rating.{k}", "part": f"R{i}", "basis": "absolute_maximum"} for k in ("power", "current", "voltage") for i in (1, 2, 3, 4)]
    extra = [{"id": "L1", "kind": "rating.current", "part": "L1", "basis": "absolute_maximum"}]
    if kind == "op":
        extra += [{"id": "v_R1", "kind": "sim.voltage", "at": "R1.1", "ref": "R1.2", "max": "0.1 V"}, {"id": "v_R2", "kind": "sim.voltage", "at": "R2.1", "ref": "R2.2", "max": "0.1 V"},
                  {"id": "v_R4", "kind": "sim.voltage", "at": "R4.1", "ref": "R4.2", "max": "0.5 V"}, {"id": "i_R1", "kind": "sim.current", "through": "R1", "max": "1 mA"},
                  {"id": "i_R2", "kind": "sim.current", "through": "R2", "max": "1 mA"}, {"id": "p_R2", "kind": "sim.power", "part": "R2", "max": "1 mW"}]
    else:
        extra += [{"id": "v_R1", "kind": "sim.dc_sweep_bounds", "from": "0 V", "to": "5 V", "at": "R1.1", "ref": "R1.2", "max": "0.1 V"}]
    by = Bench(tmp_path, parts, nets, scenarios=op("5 V") if kind == "op" else source(DCA, dc="5 V"), requirements=[*rating, *extra], components=comp).run()
    for rid, r in by.items():
        want = IND if rid.endswith(("R1", "R2")) else PASS
        assert r.verdict is want, (rid, r.reason)
        assert want is PASS or "only capacitors are connected" in r.reason or "parallel to" in r.reason


@needs_ngspice
def test_what_is_zero_because_of_the_design_is_decided(tmp_path):
    # an AC coupled output with a bleeder is at 0 V; a resistor above a lower limit still fails
    nets = {"IN": ["J1.1", "C1.1"], "OUT": ["C1.2", "R1.1", "J1.2"], "GND": ["R1.2", "J1.3"]}
    r = Bench(tmp_path, {"J1": J(), "C1": C("1uF"), "R1": R("1M")}, nets, scenarios=op(),
              requirements=[{"kind": "sim.voltage", "at": "R1.1", "ref": "C1.1", "min": "-5.1 V", "max": "-4.9 V"}]).one()
    assert r.verdict is PASS, r.reason
    r = rc(tmp_path, [{"kind": "sim.current", "through": "R1", "min": "1 uA"}], op()).one()
    assert r.verdict is FAIL, r.reason


# ---- the current of a source against its limit

@needs_ngspice
@pytest.mark.parametrize("limit,want", [("1 uA", PASS), ("10 A", IND)])
def test_a_small_current_is_judged_against_the_limit(tmp_path, limit, want):
    # 5 V over 10 Gohm: 0.5 nA, against 1 uA a factor of 2000 below it, against 10 A a factor of 2e10
    nets = {"IN": ["J1.1", "R1.1"], "GND": ["J1.3", "R1.2"]}
    r = Bench(tmp_path, {"J1": J(), "R1": R("10G")}, nets, scenarios=op(), requirements=[{"kind": "sim.current", "through": "VIN", "max": limit}]).one()
    assert r.verdict is want and ("practically no current flows" in r.reason) == (want is IND), r.reason


# ---- what is no defect

BARE = {"U1": {p: ("", "passive") for p in PINS}}


@needs_ngspice
def test_an_untyped_pin_with_something_else_on_its_net(tmp_path):
    for name, out, want in (("connector", ["U1.1", "J1.4"], PASS), ("alone", ["U1.1"], IND)):
        (tmp_path / name).mkdir()
        nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R2.2"], "IN": ["J1.2", "U1.3", "U1.4"], "OUT": out, "X": ["R2.1", "J1.5"]}
        b = bench(tmp_path / name, nets, {"R1": R("1k"), "R2": R("1k")}, types=BARE, reqs=[{"kind": "sim.voltage", "at": "U1.2", "ref": "U1.5", "min": "-5.1 V", "max": "-4 V"}])
        d = deck_of(b)
        assert any("U1.1 is connected to nothing" in w for w in d.unfed) == (want is IND), d.unfed


@needs_ngspice
@pytest.mark.parametrize("current,want", [("10 uA", PASS), ("0 A", IND)])
def test_a_current_source_feeds_an_input(tmp_path, current, want):
    # a photodiode at the inverting input, with a capacitor only as feedback (a charge amplifier)
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "U1.3"], "IN": ["J1.2", "U1.4", "C9.1"], "OUT": ["U1.1", "J1.4", "R1.1", "C9.2"], "X": ["R1.2"]}
    b = bench(tmp_path, nets, {"C9": C("10p")}, sources={"VP": {"kind": "V", "plus": "J1.1", "minus": "J1.3", "dc": "5 V"}, "ID": {"kind": "I", "plus": "J1.3", "minus": "J1.2", "dc": current}},
              types={"U1": {**PINS, "1": ("OUT", "bidirectional")}}, reqs=OUTPUT)
    assert any("U1.4" in w for w in deck_of(b).unfed) == (want is IND)


@needs_ngspice
def test_a_supply_fed_by_a_current_loop(tmp_path):
    # 1.1 mA into the supply net, where the amplifier's 50 kohm and 5 kohm divide: 1.1 mA * 4545 ohm = 5.0 V less what the output takes
    nets = {"VP": ["J1.1", "U1.5", "R2.1"], "GND": ["J1.3", "U1.2", "R1.2", "R2.2"], "IN": ["J1.2", "U1.3"], "OUT": ["U1.1", "U1.4", "J1.4", "R1.1"]}
    b = bench(tmp_path, nets, {"R2": R("5k")}, sources={"IP": {"kind": "I", "plus": "J1.1", "minus": "J1.3", "dc": "1.1 mA"}, "VS": {"kind": "V", "plus": "J1.2", "minus": "J1.3", "dc": "1 V"}}, reqs=SMALL)
    assert b.one().verdict is PASS


@needs_ngspice
def test_an_output_beyond_the_supply_decides_nothing(tmp_path):
    # gain 100 on 0.5 V: the ideal model gives 50 V out of a 5 V part, where a real one would sit at its rail, so neither 'at most 5 V'
    # (which the real part might meet) nor anything else is decided by it; the number stays in the result
    nets = {"VP": ["J1.1", "U1.5"], "GND": ["J1.3", "U1.2", "R1.2"], "IN": ["J1.2", "U1.3"], "FB": ["R1.1", "R2.1", "U1.4"], "OUT": ["R2.2", "U1.1", "J1.4"]}
    r = bench(tmp_path, nets, {"R1": R("1k"), "R2": R("99k")}, sub="IDEAL", src={"dc": "0.5 V"}, reqs=[{"kind": "sim.voltage", "at": "J1.4", "max": "5 V"}]).one()
    assert r.verdict is IND and "above its supply" in r.reason and abs(value(r) - 0.5 * 100 * 1e5 / (1e5 + 100)) < 0.1
