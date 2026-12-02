"""DESCRIPTION.md and requirements.yaml text of every case (the intent; written without reading the netlists)."""

J_OPEN = '  "J*": {expect_symbol: "Connector_Generic:*", open: true}\n'
J_OPEN_ESC = J_OPEN.replace("{", "{{").replace("}", "}}")

HEAD = """# Requirements for case {case}, written from DESCRIPTION.md (not read from the netlist).
circuitique_intent: 1
title: {title}
source: DESCRIPTION.md
"""


def opamp(model, subckt, fidelity, vrange=True, value="MCP6001R", lo="1.8 V", hi="6 V", assumes=None):
    s = f"""  U1:
    expect_value: {value}
    expect_footprint: Package_TO_SOT_SMD:SOT-23-5
    include: models/{model}
    subckt: {subckt}
    pins: ["3", "4", "2", "5", "1"]       # inp, inn, vp, vn, out (pin 1 out, 2 V+, 3 +, 4 -, 5 V-)
    source: generic behavioural model written for this test case, not a vendor model
    fidelity: {fidelity}
"""
    if assumes:
        s += f"    assumes: [{assumes}]\n"
    if vrange:
        s += f"""    valid_range:
      voltage: [{{between: ["2", "5"], min: {lo}, max: {hi}}}]
"""
    return s


RR = ("opamp_rr.lib", "OPAMP_RR", "single pole 1 MHz, output to 20 mV of the rails, no offset, bias current or slew limit")
NR = ("opamp_nr.lib", "OPAMP_NR", "single pole 1 MHz; output not limited by the supply; no offset, bias current or slew limit")
IDEAL = ("opamp_ideal.lib", "OPAMP_IDEAL", "gain 1e6, single pole 10 MHz, output to 1 mV of the rails, no offset or bias current")

LDO = """  U2:
    expect_value: AMS1117-5.0
    expect_footprint: Package_TO_SOT_SMD:SOT-223-3_TabPin2
    include: models/ldo5.lib
    subckt: LDO5
    pins: ["1", "2", "3"]                # gnd, out, in
    source: generic behavioural model written for this test case, not a vendor model
{assumes}    fidelity: exactly 5.000 V; the regulator's own tolerance and regulation are not modelled
    valid_range: {{voltage: [{{between: ["3", "1"], min: 6.5 V, max: 15 V}}]}}
"""

# --------------------------------------------------------------------------------------------------------------- text

DIVIDER_DESC = """# {case}: resistive divider

A 5 V supply arrives on J1 (pin 1 +5 V, pin 2 ground). R1 (10k, upper) and R2 (10k, lower) divide it; the midpoint VOUT
goes to J2 pin 1 (pin 2 ground). The stage after J2 has an input resistance far above 1 Mohm and is not part of this design.

Intended values: VOUT = 5 V x 10k / (10k + 10k) = 2.500 V; current drawn from the supply 5 V / 20k = 0.250 mA.
{extra}"""

DIVIDER_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  supply:
    ground: J1.2
    sources:
      VS: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
    analysis: {{type: op}}
requirements:
  - {{id: V1, kind: sim.voltage, scenario: supply, at: J2.1, min: 2.45 V, max: 2.55 V, text: "VOUT = 5 V x 10k/(10k + 10k) = 2.500 V, +/- 2 %"}}
{more}"""

RC_DESC = """# {case}: RC low-pass filter

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1 filtered signal, pin 2 ground) towards an
input far above 1 Mohm. R1 = 10k in series, C1 = 10 nF to ground: a first-order low-pass with
fc = 1 / (2 pi x 10k x 10 nF) = 1591.5 Hz. At 10 kHz the response is 1/sqrt(1 + (10000/1591.5)^2) = -16.07 dB.
"""

RC_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  bode:
    ground: J1.2
    sources:
      VS: {{kind: V, plus: J1.1, minus: J1.2, dc: 0 V, ac: 1 V}}
    analysis: {{type: ac, start: 10 Hz, stop: 1 MHz, points_per_decade: 50}}
requirements:
  - {{id: F1, kind: sim.ac_cutoff, scenario: bode, at: J2.1, reference_frequency: 10 Hz, direction: low_pass, min: 1500 Hz, max: 1700 Hz, text: "cutoff 1/(2 pi 10k 10n) = 1591.5 Hz"}}
{more}  - {{id: G1, kind: sim.ac_gain, scenario: bode, at: J2.1, input: VS, frequency: 10 kHz, unit: dB, min: -16.5 dB, max: -15.6 dB, text: "response at 10 kHz: 1/sqrt(1 + (10000/1591.5)^2) = -16.07 dB"}}
"""

RC_MORE = """  - {id: F2, kind: sim.ac_cutoff, scenario: bode, at: J2.1, reference_frequency: 10 Hz, direction: low_pass, min: 1550 Hz, max: 1620 Hz, text: "cutoff below 1620 Hz, the limit set by the sampling stage"}
  - {id: F3, kind: sim.ac_cutoff, scenario: bode, at: J2.1, reference_frequency: 10 Hz, direction: low_pass, min: 1610 Hz, max: 1700 Hz, text: "cutoff at least 1610 Hz, so that a 1.61 kHz pilot tone is within -3 dB"}
"""

STEP_RC_DESC = """# {case}: RC low-pass, step response

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1, pin 2 ground) towards an input far above
1 Mohm. R1 = 10k in series, C1 = 100 nF to ground: tau = R1 C1 = 1.000 ms.

Test stimulus: a step from 0 to 1 V, starting at 4.9 ms with a 100 us ramp. After a ramp of length tr starting at t0 the
output is 1 - (tau/tr)(e^(tr/tau) - 1) e^(-(t - t0)/tau), so it is within 1 % of 1 V from
t0 + tau ln(100 (tau/tr)(e^(tr/tau) - 1)) = t0 + 4.656 ms on.
"""

STEP_RC_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  step:
    ground: J1.2
    sources:
      VS: {{kind: V, plus: J1.1, minus: J1.2, pulse: {{initial: 0 V, pulsed: 1 V, delay: 4.9ms, rise: 100us, fall: 100us, width: 100ms}}}}
    analysis: {{type: tran, stop: {stop}, max_step: 10us}}
requirements:
  - {{id: T3, kind: sim.settling_time, scenario: step, at: J2.1, after: 4.9ms, until: {stop}, final: end, band: 1 %, max: 3 ms, text: "OUT settles to 1 % within 3 ms of the step"}}
  - {{id: T6, kind: sim.settling_time, scenario: step, at: J2.1, after: 4.9ms, until: {stop}, final: end, band: 1 %, max: 6 ms, text: "OUT settles to 1 % within 6 ms of the step"}}
{more}"""

STEP_RLC_DESC = """# {case}: RLC low-pass, step response

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1, pin 2 ground) towards an input far above
1 Mohm. R1 = 100 ohm and L1 = 10 mH in series, C1 = 100 nF to ground: a second-order low-pass with
w0 = 1/sqrt(L C) = 31623 rad/s (5033 Hz) and damping ratio zeta = (R/2) sqrt(C/L) = 0.1581.
A step therefore overshoots by exp(-pi zeta / sqrt(1 - zeta^2)) = 60.5 %; the peak comes 100.6 us after the step.

Test stimulus: a step from 0 to 1 V at 2 ms with a 1 us ramp.
"""

STEP_RLC_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  step:
    ground: J1.2
    sources:
      VS: {{kind: V, plus: J1.1, minus: J1.2, pulse: {{initial: 0 V, pulsed: 1 V, delay: 2ms, rise: 1us, fall: 1us, width: 100ms}}}}
    analysis: {{type: tran, stop: {stop}, max_step: 1us}}
requirements:
  - {{id: O10, kind: sim.overshoot, scenario: step, at: J2.1, after: 1ms, initial: 0 V, final: 1 V, max: 10 %, text: "overshoot after a 1 V step at most 10 %"}}
  - {{id: O70, kind: sim.overshoot, scenario: step, at: J2.1, after: 1ms, initial: 0 V, final: 1 V, max: 70 %, text: "overshoot after a 1 V step at most 70 %"}}
"""

AMP_PORTS = """Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 signal input (pin 1 signal, pin 2 ground), J3 output (pin 1 output,
pin 2 ground). The output drives 100 kohm or more.
"""

GAIN2_DESC = """# {case}: non-inverting amplifier, gain 2

""" + AMP_PORTS + """
U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-) supplied from J1: pin 2 to +5V, pin 5 to ground,
C1 = 100 nF decoupling between them. The signal from J2 goes to pin 3; R2 = 10k from the output to the inverting input
(pin 4), R1 = 10k from pin 4 to ground. Gain 1 + R2/R1 = 2.00; with 1.00 V in, the output is 2.00 V.
{extra}"""

GAIN2_REQ = HEAD + """models:
{u1}""" + J_OPEN_ESC + """scenarios:
  nominal:
    ground: J1.2
    sources:
      VDD: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
      VSIG: {{kind: V, plus: J2.1, minus: J2.2, dc: 1 V}}
    loads: {{RLOAD: {{kind: R, a: J3.1, b: J3.2, value: 100k}}}}
    analysis: {{type: op}}
requirements:
  - {{id: G1, kind: sim.voltage, scenario: nominal, at: J3.1, min: 1.95 V, max: 2.05 V, text: "OUT = (1 + R2/R1) x 1.00 V = 2.00 V"}}
"""

FLOAT_DESC = """# {case}: filtered unity-gain buffer

""" + AMP_PORTS + """
R1 = 1k and C1 = 1 nF low-pass filter the signal from J2 (node FILT, 159 kHz). U1, an MCP6001R op-amp (SOT-23-5, pins:
1 output, 2 V+, 3 +, 4 -, 5 V-), buffers FILT: pin 3 (+) on FILT, pin 4 (-) and pin 1 on the output, pin 2 on +5V,
pin 5 on ground, C2 = 100 nF decoupling. The output follows the input: 0 V in gives 0 V out (the output swings to within
25 mV of the ground rail), 1.00 V in gives 1.00 V out.
"""

FLOAT_REQ = HEAD + """models:
{u1}""" + J_OPEN_ESC + """scenarios:
  zero:
    ground: J1.2
    sources:
      VDD: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
      VSIG: {{kind: V, plus: J2.1, minus: J2.2, dc: 0 V}}
    loads: {{RLOAD: {{kind: R, a: J3.1, b: J3.2, value: 100k}}}}
    analysis: {{type: op}}
  one:
    ground: J1.2
    sources:
      VDD: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
      VSIG: {{kind: V, plus: J2.1, minus: J2.2, dc: 1 V}}
    loads: {{RLOAD: {{kind: R, a: J3.1, b: J3.2, value: 100k}}}}
    analysis: {{type: op}}
requirements:
  - {{id: Z0, kind: sim.voltage, scenario: zero, at: J3.1, min: 0 V, max: 0.05 V, text: "with 0 V in, OUT is within 50 mV of ground"}}
  - {{id: Z1, kind: sim.voltage, scenario: one, at: J3.1, min: 0.95 V, max: 1.05 V, text: "with 1.00 V in, OUT = 1.00 V"}}
"""

INTEG_DESC = """# {case}: ideal inverting integrator

A teaching circuit for simulation: U1 is an ideal op-amp (symbol IDEAL_OPAMP drawn for this project: 1 output, 2 V+, 3 +,
4 -, 5 V-; no offset, no bias current), supplied with +/-2.5 V from J1 (pin 1 +2.5 V, pin 2 ground, pin 3 -2.5 V).
The input from J2 (pin 1 input, pin 2 ground) goes through R1 = 10k to the inverting input; C1 = 100 nF from the inverting
input to the output; the non-inverting input is grounded. Output on J3 (pin 1, pin 2 ground), load 100 kohm or more.

dVout/dt = -Vin / (R1 C1), with R1 C1 = 1.000 ms. With the input held at exactly 0 V the ideal integrator starts at, and
stays at, 0 V. With the input stepped from 0 to -0.1 V at 1 ms the output ramps up at 0.1 V per ms:
Vout(t) = 0.1 V x (t - 1 ms) / 1 ms.
"""

INTEG_REQ = HEAD + """models:
{u1}""" + J_OPEN_ESC + """scenarios:
{scen}requirements:
{reqs}"""

INTEG_ZERO_SCEN = """  hold_op:
    ground: J1.2
    sources:
      VP: {kind: V, plus: J1.1, minus: J1.2, dc: 2.5 V}
      VN: {kind: V, plus: J1.3, minus: J1.2, dc: -2.5 V}
      VIN: {kind: V, plus: J2.1, minus: J2.2, dc: 0 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: op}
  hold:
    ground: J1.2
    sources:
      VP: {kind: V, plus: J1.1, minus: J1.2, dc: 2.5 V}
      VN: {kind: V, plus: J1.3, minus: J1.2, dc: -2.5 V}
      VIN: {kind: V, plus: J2.1, minus: J2.2, dc: 0 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: tran, stop: 10ms, max_step: 10us}
"""
INTEG_ZERO_REQS = """  - {id: H0, kind: sim.voltage, scenario: hold_op, at: J3.1, min: -0.01 V, max: 0.01 V, text: "input at 0 V: the ideal integrator's output is 0 V"}
  - {id: H5, kind: sim.tran_value, scenario: hold, at: J3.1, time: 5 ms, min: -0.01 V, max: 0.01 V, text: "input at 0 V: the output is still 0 V after 5 ms"}
  - {id: H10, kind: sim.tran_value, scenario: hold, at: J3.1, time: 10 ms, min: -0.01 V, max: 0.01 V, text: "input at 0 V: the output is still 0 V after 10 ms"}
"""
INTEG_DRIVEN_SCEN = """  ramp:
    ground: J1.2
    sources:
      VP: {kind: V, plus: J1.1, minus: J1.2, dc: 2.5 V}
      VN: {kind: V, plus: J1.3, minus: J1.2, dc: -2.5 V}
      VIN: {kind: V, plus: J2.1, minus: J2.2, pulse: {initial: 0 V, pulsed: -0.1 V, delay: 1ms, rise: 1us, fall: 1us, width: 100ms}}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: tran, stop: 11ms, max_step: 10us}
"""
INTEG_DRIVEN_REQS = """  - {id: R6, kind: sim.tran_value, scenario: ramp, at: J3.1, time: 6 ms, min: 0.48 V, max: 0.52 V, text: "5 ms after the input steps to -0.1 V: 0.1 V/ms x 5 ms = 0.50 V"}
  - {id: R11, kind: sim.tran_value, scenario: ramp, at: J3.1, time: 11 ms, min: 0.98 V, max: 1.02 V, text: "10 ms after the input steps to -0.1 V: 0.1 V/ms x 10 ms = 1.00 V"}
"""

TOL_DESC = """# {case}: resistive divider with stated resistor tolerances

A 5 V supply arrives on J1 (pin 1 +5 V, pin 2 ground). R1 (10k, upper) and R2 (10k, lower) divide it; the midpoint VOUT
goes to J2 pin 1 (pin 2 ground), towards an input far above 1 Mohm. Both resistors are {tol} parts (Tolerance field).

VOUT = 5 V x R2 / (R1 + R2): 2.500 V at the nominal values. The output must stay within 2.45 to 2.55 V. Requirement N1
is about the nominal values only; CRN asks for the same limits at every combination of the tolerance limits of R1 and R2,
and RATE asks that at most 2 % of boards, with R1 and R2 independent and uniform within their tolerance, fall outside.
At the corners: R1 high and R2 low give 5 x {lo_r2} / ({hi_r1} + {lo_r2}) = {lo_v} V, R1 low and R2 high give {hi_v} V.
"""

TOL_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  supply:
    ground: J1.2
    sources:
      VS: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
    analysis: {{type: op}}
requirements:
  - {{id: N1, kind: sim.voltage, scenario: supply, at: J2.1, min: 2.45 V, max: 2.55 V, text: "VOUT at the nominal resistor values (tolerances are CRN and RATE)"}}
  - {{id: CRN, kind: stat.corners, of: N1, parts: [R1, R2], text: "VOUT within 2.45 to 2.55 V at every combination of the {tol} limits of R1 and R2"}}
  - {{id: RATE, kind: stat.violation_rate, of: N1, samples: 300, seed: 1, max_rate: 2 %, confidence: 95 %, text: "at most 2 % of boards outside 2.45 to 2.55 V"}}
tolerances:
  "R*": {{dist: uniform, from: field, source: "Tolerance field of each resistor; uniform and independent is an assumption, not supplier data"}}
"""

POWER_DESC = """# {case}: input bleeder resistor

The board's input J1 (pin 1 +VIN, pin 2 ground) takes 12 V +/- 10 % (10.8 to 13.2 V). C1 = 10 uF across the input; R1 = 3.3k
bleeds C1 when the supply is removed. R1 is a 0603 thick-film resistor rated 0.1 W (absolute maximum at 70 degC); the
design rule is that a resistor dissipates at most 50 % of its rating, 50 mW, under every stated operating condition.

R1 dissipates VIN^2 / 3.3k: 43.6 mW at 12.0 V, 52.8 mW at 13.2 V.
"""

POWER_REQ = HEAD + """models:
""" + J_OPEN_ESC + """scenarios:
  nominal:
    ground: J1.2
    sources:
      VIN: {{kind: V, plus: J1.1, minus: J1.2, dc: 12 V}}
    analysis: {{type: op}}
  high_line:
    ground: J1.2
    sources:
      VIN: {{kind: V, plus: J1.1, minus: J1.2, dc: 13.2 V}}
    analysis: {{type: op}}
components:
  R1:
    expect_footprint: Resistor_SMD:R_0603_1608Metric
    source: DESCRIPTION.md (0603 thick-film resistor, 0.1 W; design rule at most 50 %)
    power: {{absolute_maximum: 100 mW, derating: 50 %}}
requirements:
  - {{id: PW1, kind: rating.power, scenario: nominal, part: R1, basis: derated, text: "R1 at most 50 % of its rating at the nominal 12 V input"}}
  - {{id: PW2, kind: rating.power, scenario: high_line, part: R1, basis: derated, text: "R1 at most 50 % of its rating at the highest stated input, 13.2 V"}}
  - {{id: PW3, kind: rating.power, scenario: high_line, part: R1, basis: absolute_maximum, text: "R1 within its absolute maximum rating at 13.2 V input"}}
"""


def _divider_more(ok):
    return """  - {id: V2, kind: sim.voltage, scenario: supply, at: J2.1, min: 2.40 V, max: 2.52 V, text: "VOUT at most 2.52 V, the input limit of the next stage"}
  - {id: V3, kind: sim.voltage, scenario: supply, at: J2.1, min: 2.51 V, max: 2.60 V, text: "VOUT at least 2.51 V, the threshold the next stage must see exceeded"}
  - {id: I1, kind: sim.current, scenario: supply, through: VS, min: 0.24 mA, max: 0.26 mA, text: "supply current 5 V / 20k = 0.250 mA"}
""" if ok else """  - {id: I1, kind: sim.current, scenario: supply, through: VS, min: 0.24 mA, max: 0.26 mA, text: "supply current 5 V / 20k = 0.250 mA"}
"""


def build():
    """case -> (title, description, requirements, models, project extras)"""
    C = {}

    # 01, 02 ------------------------------------------------------------------------------------------------------
    for case, ok in (("01_divider_ok", True), ("02_divider_wrong_r2", False)):
        C[case] = dict(title="resistive divider",
                       desc=DIVIDER_DESC.format(case=case, extra=""),
                       req=DIVIDER_REQ.format(case=case, title="resistive divider", more=_divider_more(ok)),
                       models=[], extra="")
    # 03, 04 ------------------------------------------------------------------------------------------------------
    for case, ok in (("03_rc_lowpass_ok", True), ("04_rc_lowpass_wrong_c", False)):
        C[case] = dict(title="RC low-pass filter", desc=RC_DESC.format(case=case),
                       req=RC_REQ.format(case=case, title="RC low-pass filter", more=RC_MORE if ok else ""),
                       models=[], extra="")
    # 05 ----------------------------------------------------------------------------------------------------------
    case = "05_inverting_wrong_rf"
    C[case] = dict(title="inverting amplifier, gain -10", models=["opamp_rr.lib"], extra="", desc=f"""# {case}: inverting amplifier, gain -10

Connectors: J1 supply (pin 1 +2.5 V, pin 2 ground, pin 3 -2.5 V), J2 signal input (pin 1 signal, pin 2 ground), J3 output
(pin 1 output, pin 2 ground). The output drives 100 kohm or more.

U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-): pin 2 on +2.5 V, pin 5 on -2.5 V (5 V in total,
within its 1.8 to 6.0 V range), pin 3 grounded. R1 = 10k from the input to pin 4, R2 = 100k from pin 4 to the output.
C1 and C2 = 100 nF decouple the two rails. Gain -R2/R1 = -10 (20 dB): 0.100 V in gives -1.000 V out.
""", req=(HEAD.format(case=case, title="inverting amplifier, gain -10") + "models:\n" + opamp(*RR) + J_OPEN + """scenarios:
  dc:
    ground: J1.2
    sources:
      VP: {kind: V, plus: J1.1, minus: J1.2, dc: 2.5 V}
      VN: {kind: V, plus: J1.3, minus: J1.2, dc: -2.5 V}
      VSIG: {kind: V, plus: J2.1, minus: J2.2, dc: 0.1 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: op}
  bode:
    ground: J1.2
    sources:
      VP: {kind: V, plus: J1.1, minus: J1.2, dc: 2.5 V}
      VN: {kind: V, plus: J1.3, minus: J1.2, dc: -2.5 V}
      VSIG: {kind: V, plus: J2.1, minus: J2.2, dc: 0 V, ac: 1 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: ac, start: 10 Hz, stop: 100 kHz, points_per_decade: 50}
requirements:
  - {id: A1, kind: sim.voltage, scenario: dc, at: J3.1, min: -1.05 V, max: -0.95 V, text: "OUT = -(100k/10k) x 0.100 V = -1.00 V"}
  - {id: A2, kind: sim.ac_gain, scenario: bode, at: J3.1, input: VSIG, frequency: 1 kHz, unit: dB, min: 19.5 dB, max: 20.5 dB, text: "gain 100k/10k = 10, 20 dB"}
"""))
    # 06 ----------------------------------------------------------------------------------------------------------
    case = "06_comparator_ok"
    scen = ""
    for name, vin in (("above", "3 V"), ("below", "2 V"), ("near", "2.55 V")):
        scen += f"""  {name}:
    ground: J1.2
    sources:
      VDD: {{kind: V, plus: J1.1, minus: J1.2, dc: 5 V}}
      VIN: {{kind: V, plus: J2.1, minus: J2.2, dc: {vin}}}
    loads: {{RLOAD: {{kind: R, a: J3.1, b: J3.2, value: 100k}}}}
    analysis: {{type: op}}
"""
    C[case] = dict(title="op-amp comparator against a 2.5 V reference", models=["opamp_rr.lib"], extra="", desc=f"""# {case}: op-amp used as a comparator

Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 input (pin 1 input, pin 2 ground), J3 output (pin 1 output, pin 2
ground). The output drives 100 kohm or more.

R1 = R2 = 10k divide +5V to a 2.500 V reference REF. U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-)
runs open loop: pin 3 (+) on the input, pin 4 (-) on REF, pin 2 on +5V, pin 5 on ground, C1 = 100 nF decoupling.
Inputs above 2.5 V drive the output high (to within 25 mV of +5 V), inputs below drive it low (within 25 mV of ground).
The op-amp's offset (at most 4.5 mV) is far below the 50 mV overdrive of the smallest input considered (2.55 V).
""", req=(HEAD.format(case=case, title="op-amp comparator against a 2.5 V reference") + "models:\n" + opamp(*RR) + J_OPEN
          + "scenarios:\n" + scen + """requirements:
  - {id: K1, kind: sim.voltage, scenario: above, at: J3.1, min: 4.5 V, text: "input 3.0 V, above the 2.5 V reference: output high"}
  - {id: K2, kind: sim.voltage, scenario: below, at: J3.1, max: 0.5 V, text: "input 2.0 V, below the reference: output low"}
  - {id: K3, kind: sim.voltage, scenario: near, at: J3.1, min: 4.5 V, text: "input 2.55 V, 50 mV above the reference: output high"}
"""))
    # 07 ----------------------------------------------------------------------------------------------------------
    case = "07_ldo_fed_buffer"
    C[case] = dict(title="regulator-fed unity-gain buffer", models=["opamp_rr.lib", "ldo5.lib"], extra="", desc=f"""# {case}: regulator-fed unity-gain buffer

J1 (pin 1 +12 V, pin 2 ground) feeds U2, an AMS1117-5.0 fixed regulator (pins: 1 ground, 2 output, 3 input), with
C1 = 10 uF at its input and C2 = 10 uF at its output. The regulator's data sheet gives 5.0 V +/- 2 % over line, load and
temperature, so the +5V rail is 4.90 to 5.10 V.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), runs from +5V (pin 2; pin 5 ground; C3 = 100 nF
decoupling) and buffers the signal from J2 (pin 1 signal, pin 2 ground): pin 3 on the signal, pins 1 and 4 on the output,
which leaves on J3 (pin 1, pin 2 ground) into 100 kohm or more. With 1.50 V in, the output is 1.50 V.
""", req=(HEAD.format(case=case, title="regulator-fed unity-gain buffer") + "models:\n" + opamp(*RR)
          + LDO.format(assumes="    assumes: [P1]                        # the model is simply given 5.000 V\n") + J_OPEN + """scenarios:
  nominal:
    ground: J1.2
    sources:
      VIN: {kind: V, plus: J1.1, minus: J1.2, dc: 12 V}
      VSIG: {kind: V, plus: J2.1, minus: J2.2, dc: 1.5 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: op}
requirements:
  - {id: P1, kind: sim.voltage, scenario: nominal, at: U2.2, min: 4.90 V, max: 5.10 V, text: "+5V rail 5.0 V +/- 2 %"}
  - {id: P2, kind: sim.voltage, scenario: nominal, at: J3.1, min: 1.45 V, max: 1.55 V, text: "OUT follows the input: 1.50 V"}
"""))
    # 08 ----------------------------------------------------------------------------------------------------------
    case = "08_buffer_swapped_inputs"
    C[case] = dict(title="unity-gain buffer", models=["opamp_rr.lib"], extra="", desc=f"""# {case}: unity-gain buffer

""" + AMP_PORTS + """
U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-) on +5V (pin 2) and ground (pin 5), C1 = 100 nF
decoupling. Unity-gain follower: the signal from J2 to pin 3 (+), the output (pin 1) fed back to pin 4 (-).
With 1.00 V in, the output is 1.00 V.
""", req=(HEAD.format(case=case, title="unity-gain buffer") + "models:\n" + opamp(*RR) + J_OPEN + """scenarios:
  nominal:
    ground: J1.2
    sources:
      VDD: {kind: V, plus: J1.1, minus: J1.2, dc: 5 V}
      VSIG: {kind: V, plus: J2.1, minus: J2.2, dc: 1 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: op}
requirements:
  - {id: B1, kind: sim.voltage, scenario: nominal, at: J3.1, min: 0.95 V, max: 1.05 V, text: "OUT follows the input: 1.00 V"}
"""))
    # 09 - 12 ------------------------------------------------------------------------------------------------------
    for case, stop, more in (("09_rc_step_edge_ends_at_stop", "5ms", ""),
                             ("10_rc_step_window_ok", "15ms",
                              '  - {id: V5, kind: sim.tran_value, scenario: step, at: J2.1, time: 9.9 ms, min: 0.985 V, max: 1.0 V, text: "5 ms after the step starts: 1 - 1.0517 e^-5 = 0.9929 V"}\n')):
        C[case] = dict(title="RC low-pass, step response", models=[], extra="", desc=STEP_RC_DESC.format(case=case),
                       req=STEP_RC_REQ.format(case=case, title="RC low-pass, step response", stop=stop, more=more))
    for case, stop in (("11_rlc_step_edge_starts_at_stop", "2ms"), ("12_rlc_step_window_ok", "4ms")):
        C[case] = dict(title="RLC low-pass, step response", models=[], extra="", desc=STEP_RLC_DESC.format(case=case),
                       req=STEP_RLC_REQ.format(case=case, title="RLC low-pass, step response", stop=stop))
    # 13, 14 -------------------------------------------------------------------------------------------------------
    for case in ("13_buffer_input_floating_typed", "14_buffer_input_floating_bare"):
        C[case] = dict(title="filtered unity-gain buffer", models=["opamp_rr.lib"], extra="",
                       desc=FLOAT_DESC.format(case=case) + (
                           "\nU1's symbol is the project's own OPAMP5_BARE (pin numbers only, all pins passive).\n"
                           if case.endswith("bare") else ""),
                       req=FLOAT_REQ.format(case=case, title="filtered unity-gain buffer", u1=opamp(*RR)))
    # 15 - 22 ------------------------------------------------------------------------------------------------------
    sym_note = {
        "17": "\nU1's symbol is the project's own OPAMP5_PASSIVE (the stock pin names, every pin of type passive).\n",
        "18": "\nU1's symbol is the project's own OPAMP5_NAMES (pins named OUT, VDD, IN+, IN-, VSS, of unspecified type).\n",
        "19": "\nU1's symbol is the project's own OPAMP5_BARE (pin numbers only, all pins passive).\n",
        "20": "\nU1's symbol is the project's own OPAMP5_BARE (pin numbers only, all pins passive).\n",
        "21": "\nU1's symbol is the project's own OPAMP5_BARE (pin numbers only, all pins passive).\n",
    }
    for case, rng in (("15_gain2_typed_range", True), ("16_gain2_typed_norange", False),
                      ("17_gain2_passive_norange", False), ("18_gain2_names_norange", False),
                      ("19_gain2_bare_norange", False), ("20_gain2_bare_range", True),
                      ("21_gain2_bare_vplus_floating", False), ("22_gain2_typed_vplus_floating", True)):
        C[case] = dict(title="non-inverting amplifier, gain 2", models=["opamp_nr.lib"], extra="",
                       desc=GAIN2_DESC.format(case=case, extra=sym_note.get(case[:2], "")),
                       req=GAIN2_REQ.format(case=case, title="non-inverting amplifier, gain 2",
                                            u1=opamp(*NR, vrange=rng)))
    # 23, 24 -------------------------------------------------------------------------------------------------------
    for case, scen, reqs in (("23_integrator_zero_input", INTEG_ZERO_SCEN, INTEG_ZERO_REQS),
                             ("24_integrator_driven", INTEG_DRIVEN_SCEN, INTEG_DRIVEN_REQS)):
        C[case] = dict(title="ideal inverting integrator", models=["opamp_ideal.lib"], extra="",
                       desc=INTEG_DESC.format(case=case),
                       req=INTEG_REQ.format(case=case, title="ideal inverting integrator",
                                            u1=opamp(*IDEAL, value="IDEAL_OPAMP", lo="2 V", hi="36 V"),
                                            scen=scen, reqs=reqs))
    # 25 ----------------------------------------------------------------------------------------------------------
    case = "25_supply_on_unregulated_12v"
    C[case] = dict(title="12 V input, 5 V sensor amplifier", models=["opamp_rr.lib", "ldo5.lib"], extra="", desc=f"""# {case}: 12 V input, 5 V sensor amplifier

J1 (pin 1 +12 V, pin 2 ground) feeds U2, an AMS1117-5.0 fixed regulator (pins: 1 ground, 2 output, 3 input), C1 = 10 uF at
its input and C2 = 10 uF at its output. The regulated +5V supplies the sensor on J2 (pin 1 +5V, pin 2 sensor signal, pin 3
ground) and the amplifier.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), is supplied from the regulated +5V rail: pin 2 on
+5V, pin 5 on ground, C3 = 100 nF decoupling at U1. Its data sheet gives a supply range of 1.8 to 6.0 V and an absolute
maximum of 7.0 V between V+ and V-. It amplifies the sensor signal by 1 + R2/R1 = 2 (R2 = 10k output to pin 4, R1 = 10k
pin 4 to ground; sensor on pin 3). Output on J3 (pin 1, pin 2 ground) into 100 kohm or more. Sensor at 1.00 V: output 2.00 V.
""", req=(HEAD.format(case=case, title="12 V input, 5 V sensor amplifier") + "models:\n" + opamp(*RR) + LDO.format(assumes="")
          + J_OPEN + """scenarios:
  nominal:
    ground: J1.2
    sources:
      VIN: {kind: V, plus: J1.1, minus: J1.2, dc: 12 V}
      VSENS: {kind: V, plus: J2.2, minus: J2.3, dc: 1 V}
    loads:
      SENSOR_SUPPLY: {kind: R, a: J2.1, b: J2.3, value: 1k}
      RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}
    analysis: {type: op}
requirements:
  - {id: W1, kind: sim.voltage, scenario: nominal, at: J3.1, min: 1.95 V, max: 2.05 V, text: "OUT = 2 x 1.00 V = 2.00 V"}
"""))
    # 26 ----------------------------------------------------------------------------------------------------------
    case = "26_supply_on_3v3_rail"
    C[case] = dict(title="gain-2 amplifier on a board with 5 V and 3.3 V rails", models=["opamp_nr.lib"], extra="",
                   desc=f"""# {case}: gain-2 amplifier on a board with two rails

J1 brings two rails: pin 1 +5 V, pin 2 +3.3 V, pin 3 ground (C1 and C2 = 100 nF decouple them). The +3.3 V rail is for
other circuits; the amplifier runs from +5V.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), on +5V (pin 2) and ground (pin 5), amplifies the
signal from J2 (pin 1 signal, pin 2 ground; to pin 3) by 1 + R2/R1 = 2 (R2 = 10k output to pin 4, R1 = 10k pin 4 to
ground). Output on J3 (pin 1, pin 2 ground) into 100 kohm or more. The output swings to within 25 mV of its supply
rails, so a 2.00 V input gives 4.00 V out with headroom.
""", req=(HEAD.format(case=case, title="gain-2 amplifier on a board with 5 V and 3.3 V rails") + "models:\n" + opamp(*NR)
          + J_OPEN + """scenarios:
  nominal:
    ground: J1.3
    sources:
      V5: {kind: V, plus: J1.1, minus: J1.3, dc: 5 V}
      V33: {kind: V, plus: J1.2, minus: J1.3, dc: 3.3 V}
      VSIG: {kind: V, plus: J2.1, minus: J2.2, dc: 2 V}
    loads: {RLOAD: {kind: R, a: J3.1, b: J3.2, value: 100k}}
    analysis: {type: op}
requirements:
  - {id: W2, kind: sim.voltage, scenario: nominal, at: J3.1, min: 3.9 V, max: 4.1 V, text: "OUT = 2 x 2.00 V = 4.00 V"}
"""))
    # 27, 28 -------------------------------------------------------------------------------------------------------
    for case, tol, lo_r2, hi_r1, lo_v, hi_v in (("27_divider_tol5_corners", "+/- 5 %", "9.5k", "10.5k", "2.375", "2.625"),
                                                ("28_divider_tol1_corners", "+/- 1 %", "9.9k", "10.1k", "2.475", "2.525")):
        C[case] = dict(title="resistive divider with tolerances", models=[], extra="statistics",
                       desc=TOL_DESC.format(case=case, tol=tol, lo_r2=lo_r2, hi_r1=hi_r1, lo_v=lo_v, hi_v=hi_v),
                       req=TOL_REQ.format(case=case, title="resistive divider with tolerances", tol=tol))
    # 29 ----------------------------------------------------------------------------------------------------------
    case = "29_bleeder_power_high_line"
    C[case] = dict(title="input bleeder resistor power", models=[], extra="", desc=POWER_DESC.format(case=case),
                   req=POWER_REQ.format(case=case, title="input bleeder resistor power"))
    return C
