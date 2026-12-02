"""Circuits of the known-answer cases: parts and the net of every pin (None = pin left unconnected).

Written by hand from each case's DESCRIPTION.md. build_netlists.py turns them into KiCad schematics and exports the
netlists with kicad-cli; check_netlists.py reads the exported netlists back and compares them with this file.
"""

R0603 = "Resistor_SMD:R_0603_1608Metric"
C0603 = "Capacitor_SMD:C_0603_1608Metric"
C1206 = "Capacitor_SMD:C_1206_3216Metric"
L1206 = "Inductor_SMD:L_1206_3216Metric"
SOT235 = "Package_TO_SOT_SMD:SOT-23-5"
SOT223 = "Package_TO_SOT_SMD:SOT-223-3_TabPin2"
HDR = {2: "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
       3: "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical",
       4: "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical"}


def R(ref, value, n1, n2, fields=None):
    return dict(ref=ref, lib="Device", sym="R", value=value, fp=R0603, pins={"1": n1, "2": n2}, fields=fields or {})


def C(ref, value, n1, n2, fp=C0603, fields=None):
    return dict(ref=ref, lib="Device", sym="C", value=value, fp=fp, pins={"1": n1, "2": n2}, fields=fields or {})


def L(ref, value, n1, n2):
    return dict(ref=ref, lib="Device", sym="L", value=value, fp=L1206, pins={"1": n1, "2": n2}, fields={})


def J(ref, *nets):
    n = len(nets)
    return dict(ref=ref, lib="Connector_Generic", sym=f"Conn_01x{n:02d}", value=f"Conn_01x{n:02d}", fp=HDR[n],
                pins={str(i + 1): net for i, net in enumerate(nets)}, fields={})


def OPA(ref, out, vplus, inp, inn, vminus, sym="MCP6001R", lib="Amplifier_Operational", value="MCP6001R"):
    """Op-amp in the MCP6001R pin order: 1 output, 2 V+, 3 +, 4 -, 5 V-."""
    return dict(ref=ref, lib=lib, sym=sym, value=value, fp=SOT235,
                pins={"1": out, "2": vplus, "3": inp, "4": inn, "5": vminus}, fields={})


def LDO(ref, gnd, out, vin):
    return dict(ref=ref, lib="Regulator_Linear", sym="AMS1117-5.0", value="AMS1117-5.0", fp=SOT223,
                pins={"1": gnd, "2": out, "3": vin}, fields={})


def P(lib_sym):
    lib, sym = lib_sym.split(":")
    return dict(lib="project_symbols", sym=sym) if lib == "project_symbols" else dict(lib=lib, sym=sym)


def divider(r2="10k", tol=None):
    f = {"Tolerance": tol} if tol else None
    return [J("J1", "VIN", "GND"), R("R1", "10k", "VIN", "VOUT", f), R("R2", r2, "VOUT", "GND", f),
            J("J2", "VOUT", "GND")]


def rc(c="10nF", r="10k"):
    return [J("J1", "IN", "GND"), R("R1", r, "IN", "OUT"), C("C1", c, "OUT", "GND"), J("J2", "OUT", "GND")]


def rlc():
    return [J("J1", "IN", "GND"), R("R1", "100", "IN", "N1"), L("L1", "10mH", "N1", "OUT"),
            C("C1", "100nF", "OUT", "GND"), J("J2", "OUT", "GND")]


def gain2(sym="MCP6001R", lib="Amplifier_Operational", vplus="+5V"):
    """Non-inverting amplifier, gain 1 + R2/R1 = 2, from a 5 V supply."""
    return [J("J1", "+5V", "GND"), J("J2", "SIG", "GND"), J("J3", "OUT", "GND"),
            OPA("U1", "OUT", vplus, "SIG", "FB", "GND", sym=sym, lib=lib),
            R("R1", "10k", "FB", "GND"), R("R2", "10k", "OUT", "FB"), C("C1", "100nF", "+5V", "GND")]


def buffer_floating(sym="MCP6001R", lib="Amplifier_Operational"):
    """Unity buffer whose + input was never wired to the input filter node FILT."""
    return [J("J1", "+5V", "GND"), J("J2", "SIG", "GND"), J("J3", "OUT", "GND"),
            R("R1", "1k", "SIG", "FILT"), C("C1", "1nF", "FILT", "GND"),
            OPA("U1", "OUT", "+5V", None, "OUT", "GND", sym=sym, lib=lib), C("C2", "100nF", "+5V", "GND")]


def integrator():
    return [J("J1", "+2V5", "GND", "-2V5"), J("J2", "IN", "GND"), J("J3", "OUT", "GND"),
            R("R1", "10k", "IN", "INN"), C("C1", "100nF", "INN", "OUT"),
            OPA("U1", "OUT", "+2V5", "GND", "INN", "-2V5", sym="IDEAL_OPAMP", lib="project_symbols", value="IDEAL_OPAMP"),
            C("C2", "100nF", "+2V5", "GND"), C("C3", "100nF", "-2V5", "GND")]


CASES = {
    "01_divider_ok": dict(file="divider_ok", parts=divider()),
    "02_divider_wrong_r2": dict(file="divider_wrong_r2", parts=divider(r2="1k")),
    "03_rc_lowpass_ok": dict(file="rc_lowpass_ok", parts=rc()),
    "04_rc_lowpass_wrong_c": dict(file="rc_lowpass_wrong_c", parts=rc(c="100nF")),
    "05_inverting_wrong_rf": dict(file="inverting_wrong_rf", parts=[
        J("J1", "+2V5", "GND", "-2V5"), J("J2", "IN", "GND"), J("J3", "OUT", "GND"),
        R("R1", "10k", "IN", "INN"), R("R2", "10k", "INN", "OUT"),
        OPA("U1", "OUT", "+2V5", "GND", "INN", "-2V5"),
        C("C1", "100nF", "+2V5", "GND"), C("C2", "100nF", "-2V5", "GND")]),
    "06_comparator_ok": dict(file="comparator_ok", parts=[
        J("J1", "+5V", "GND"), J("J2", "IN", "GND"), J("J3", "OUT", "GND"),
        R("R1", "10k", "+5V", "REF"), R("R2", "10k", "REF", "GND"),
        OPA("U1", "OUT", "+5V", "IN", "REF", "GND"), C("C1", "100nF", "+5V", "GND")]),
    "07_ldo_fed_buffer": dict(file="ldo_fed_buffer", parts=[
        J("J1", "+12V", "GND"), LDO("U2", "GND", "+5V", "+12V"),
        C("C1", "10uF", "+12V", "GND", fp=C1206), C("C2", "10uF", "+5V", "GND", fp=C1206),
        J("J2", "SIG", "GND"), OPA("U1", "OUT", "+5V", "SIG", "OUT", "GND"), C("C3", "100nF", "+5V", "GND"),
        J("J3", "OUT", "GND")]),
    "08_buffer_swapped_inputs": dict(file="buffer_swapped_inputs", parts=[
        J("J1", "+5V", "GND"), J("J2", "SIG", "GND"), J("J3", "OUT", "GND"),
        OPA("U1", "OUT", "+5V", "OUT", "SIG", "GND"), C("C1", "100nF", "+5V", "GND")]),
    "09_rc_step_edge_ends_at_stop": dict(file="rc_step", parts=rc(c="100nF")),
    "10_rc_step_window_ok": dict(file="rc_step", parts=rc(c="100nF")),
    "11_rlc_step_edge_starts_at_stop": dict(file="rlc_step", parts=rlc()),
    "12_rlc_step_window_ok": dict(file="rlc_step", parts=rlc()),
    "13_buffer_input_floating_typed": dict(file="buffer_floating", parts=buffer_floating()),
    "14_buffer_input_floating_bare": dict(file="buffer_floating", parts=buffer_floating(
        sym="OPAMP5_BARE", lib="project_symbols")),
    "15_gain2_typed_range": dict(file="gain2", parts=gain2()),
    "16_gain2_typed_norange": dict(file="gain2", parts=gain2()),
    "17_gain2_passive_norange": dict(file="gain2", parts=gain2(sym="OPAMP5_PASSIVE", lib="project_symbols")),
    "18_gain2_names_norange": dict(file="gain2", parts=gain2(sym="OPAMP5_NAMES", lib="project_symbols")),
    "19_gain2_bare_norange": dict(file="gain2", parts=gain2(sym="OPAMP5_BARE", lib="project_symbols")),
    "20_gain2_bare_range": dict(file="gain2", parts=gain2(sym="OPAMP5_BARE", lib="project_symbols")),
    "21_gain2_bare_vplus_floating": dict(file="gain2", parts=gain2(sym="OPAMP5_BARE", lib="project_symbols",
                                                                   vplus=None)),
    "22_gain2_typed_vplus_floating": dict(file="gain2", parts=gain2(vplus=None)),
    "23_integrator_zero_input": dict(file="integrator", parts=integrator()),
    "24_integrator_driven": dict(file="integrator", parts=integrator()),
    "25_supply_on_unregulated_12v": dict(file="sensor_amp", parts=[
        J("J1", "+12V", "GND"), LDO("U2", "GND", "+5V", "+12V"),
        C("C1", "10uF", "+12V", "GND", fp=C1206), C("C2", "10uF", "+5V", "GND", fp=C1206),
        J("J2", "+5V", "SIG", "GND"),
        OPA("U1", "OUT", "+12V", "SIG", "FB", "GND"), R("R1", "10k", "FB", "GND"), R("R2", "10k", "OUT", "FB"),
        C("C3", "100nF", "+5V", "GND"), J("J3", "OUT", "GND")]),
    "26_supply_on_3v3_rail": dict(file="gain2_two_rails", parts=[
        J("J1", "+5V", "+3V3", "GND"), J("J2", "SIG", "GND"), J("J3", "OUT", "GND"),
        OPA("U1", "OUT", "+3V3", "SIG", "FB", "GND"), R("R1", "10k", "FB", "GND"), R("R2", "10k", "OUT", "FB"),
        C("C1", "100nF", "+5V", "GND"), C("C2", "100nF", "+3V3", "GND")]),
    "27_divider_tol5_corners": dict(file="divider_tol", parts=divider(tol="5%")),
    "28_divider_tol1_corners": dict(file="divider_tol", parts=divider(tol="1%")),
    "29_bleeder_power_high_line": dict(file="input_bleeder", parts=[
        J("J1", "VIN", "GND"), R("R1", "3.3k", "VIN", "GND"), C("C1", "10uF", "VIN", "GND", fp=C1206)]),
}

POWER_NETS = {"GND", "+5V", "+12V", "+3V3", "+2V5", "-2V5"}
