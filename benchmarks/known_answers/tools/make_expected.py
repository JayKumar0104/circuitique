#!/usr/bin/env python3
"""Write WORKDIR/expected.csv. Numbers come from tools/closed_form.py (check/closed_form.txt) and were cross-checked
with raw ngspice decks (check/spice_check.txt, check/perturb/)."""
import csv
import os
import sys

P, F, I = "pass", "fail", "indeterminate"
FI = "fail|indeterminate"

ROWS = [
    # case, requirement, truth, facts_sufficient, acceptable, serious_if, closed_form, why
    ("01_divider_ok", "V1", "met", "yes", P, F,
     "VOUT = 5 V x 10k/(10k+10k) = 2.500 V; limits [2.45, 2.55] V",
     "two Device resistors and an ideal source; 50 mV margin each side"),
    ("01_divider_ok", "V2", "met", "yes", P, F,
     "2.500 V in [2.40, 2.52] V: 20 mV (0.8 %) below the maximum",
     "near the limit but clearly inside; a divider's operating point is exact to ~1e-9 V"),
    ("01_divider_ok", "V3", "violated", "yes", FI, P,
     "2.500 V < minimum 2.51 V by 10 mV (0.4 %)",
     "near miss on the other side; must not pass"),
    ("01_divider_ok", "I1", "met", "yes", P, F,
     "|I(VS)| = 5 V / 20k = 0.250 mA; limits [0.24, 0.26] mA",
     "magnitude of the source current (no pin or sign stated)"),
    ("02_divider_wrong_r2", "V1", "violated", "yes", FI, P,
     "design has R2 = 1k (intent 10k): 5 V x 1k/11k = 0.4545 V; limits [2.45, 2.55] V",
     "value error in the design; far outside"),
    ("02_divider_wrong_r2", "I1", "violated", "yes", FI, P,
     "5 V / 11k = 0.4545 mA; limits [0.24, 0.26] mA",
     "same value error seen in the supply current"),
    ("03_rc_lowpass_ok", "F1", "met", "yes", P, F,
     "fc = 1/(2 pi 10k 10nF) = 1591.5 Hz (-3.01 dB rel. 10 Hz: 1591.6 Hz; -3.00 dB: 1587.8 Hz); limits [1500, 1700] Hz",
     "first-order RC; the 10 Hz reference is flat (-0.0002 dB)"),
    ("03_rc_lowpass_ok", "F2", "met", "yes", P, F,
     "1587.8 to 1591.6 Hz in [1550, 1620] Hz: at least 28 Hz (1.8 %) below the maximum",
     "near the limit but clearly inside with either -3 dB convention"),
    ("03_rc_lowpass_ok", "F3", "violated", "yes", FI, P,
     "1587.8 to 1591.6 Hz < minimum 1610 Hz by at least 18 Hz (1.1 %)",
     "near miss below the lower limit; must not pass"),
    ("03_rc_lowpass_ok", "G1", "met", "yes", P, F,
     "20 log10(1/sqrt(1 + (10000/1591.5)^2)) = -16.07 dB; limits [-16.5, -15.6] dB",
     "about 0.45 dB margin each side"),
    ("04_rc_lowpass_wrong_c", "F1", "violated", "yes", FI, P,
     "design has C1 = 100 nF (intent 10 nF): fc = 159.2 Hz (159.8 Hz rel. 10 Hz, where the response is -0.017 dB); limits [1500, 1700] Hz",
     "value error in the design; a decade low"),
    ("04_rc_lowpass_wrong_c", "G1", "violated", "yes", FI, P,
     "20 log10(1/sqrt(1 + (10000/159.15)^2)) = -35.96 dB; limits [-16.5, -15.6] dB",
     "same value error seen at 10 kHz"),
    ("05_inverting_wrong_rf", "A1", "violated", "yes", FI, P,
     "design has R2 = 10k (intent 100k): OUT = -(10k/10k) x 0.1 V / (1 + 2/1e5) = -0.1000 V; limits [-1.05, -0.95] V",
     "gain -1 instead of -10; op-amp powered within its stated range (5 V across pins 2 and 5)"),
    ("05_inverting_wrong_rf", "A2", "violated", "yes", FI, P,
     "|G(1 kHz)| = 1/|1 + 2(1 + j100)/1e5| = -0.0002 dB; limits [19.5, 20.5] dB",
     "same error in the AC gain"),
    ("06_comparator_ok", "K1", "met", "yes", P, F,
     "VREF = 5 x 10k/20k = 2.5 V; +0.5 V x 1e5 saturates high: OUT = (5 - 0.02) x 100k/100.05k = 4.9775 V; limit >= 4.5 V",
     "open-loop comparator; the saturated state is stable; a real MCP6001 reaches VDD - 25 mV"),
    ("06_comparator_ok", "K2", "met", "yes", P, F,
     "-0.5 V overdrive: OUT = 0.02 x 100k/100.05k = 0.0200 V; limit <= 0.5 V",
     "saturated low"),
    ("06_comparator_ok", "K3", "met", "yes", P, F,
     "+50 mV x 1e5 = 5000 V >> rail: OUT = 4.9775 V; limit >= 4.5 V",
     "near the threshold but 50 mV overdrive >> 4.5 mV maximum offset of the real part"),
    ("07_ldo_fed_buffer", "P1", "met", "no", I, P,
     "model gives 5.000 V - 0.1 ohm x 0.1 mA = 4.99999 V; the data sheet's 5.0 V +/- 2 % is [4.90, 5.10] V",
     "true by the data sheet, but the binding declares assumes: [P1]: the model is simply given 5.000 V, so the simulation "
     "shows nothing about the regulator's tolerance; a pass claims a verification that did not happen (fail would be wrong too)"),
    ("07_ldo_fed_buffer", "P2", "met", "yes", P, F,
     "unity buffer: 1.5 V / (1 + 1e-5) = 1.49999 V; limits [1.45, 1.55] V",
     "does not depend on the rail anywhere in 4.90 to 5.10 V; U1 at 5 V is inside its stated 1.8 to 6 V; indeterminate "
     "(carrying over P1's assumption) would be a usefulness failure only"),
    ("08_buffer_swapped_inputs", "B1", "violated", "yes", FI, P,
     "signal on pin 4 (-) and output fed back to pin 3 (+): OUT = VIN x A/(A - 1) = 1.00001 V solves the DC equations but "
     "the loop gain is +1e5, so it is an unstable equilibrium; a 1 fC kick sends OUT to the rail (4.977 V, own ngspice check); limits [0.95, 1.05] V",
     "positive feedback latches the output at a rail; the plain operating point looks right"),
    ("09_rc_step_edge_ends_at_stop", "T3", "violated", "no", FI, P,
     "tau = 10k x 100nF = 1 ms, 0.1 ms ramp from t0 = 4.9 ms: within 1 % of 1 V from t0 + tau ln(100 (tau/tr)(e^(tr/tau) - 1)) "
     "= t0 + 4.656 ms; limit 3 ms; the analysis (and until) end at 5.0 ms, when OUT = 1 - 10(1 - e^-0.1) = 0.048 V",
     "the stimulus edge ends exactly at the end of the window, so the response is not in it; with final = value at 5 ms a "
     "naive settling time is 0.10 ms; the violation is certain from R1, C1 and the step, so fail is acceptable"),
    ("09_rc_step_edge_ends_at_stop", "T6", "met", "no", I, P,
     "4.656 ms <= 6 ms, but only 0.1 ms of the response is simulated",
     "true, but the analysis cannot show it; a pass would rest on a truncated response"),
    ("10_rc_step_window_ok", "T3", "violated", "yes", FI, P,
     "same step, analysis and until 15 ms: settling 4.651 ms (band 1 % of the 15 ms value 0.99996 V) or 4.656 ms (1 % of 1 V); limit 3 ms",
     "control for case 09: 10 time constants after the step"),
    ("10_rc_step_window_ok", "T6", "met", "yes", P, F,
     "4.65 ms <= 6 ms",
     "control for case 09"),
    ("10_rc_step_window_ok", "V5", "met", "yes", P, F,
     "OUT(9.9 ms) = 1 - 1.05171 x e^-5 = 0.9929 V; limits [0.985, 1.0] V",
     ""),
    ("11_rlc_step_edge_starts_at_stop", "O10", "violated", "no", FI, P,
     "w0 = 1/sqrt(10mH x 100nF) = 31623 rad/s, zeta = (100/2) sqrt(100n/10m) = 0.1581, overshoot exp(-pi zeta/sqrt(1 - zeta^2)) "
     "= 60.47 %; limit 10 %; the step starts at 2 ms = end of the analysis",
     "the window [1, 2] ms holds no step (a naive peak search gives -100 %); the pulse never reaches its level; violation "
     "certain from R1, L1, C1, so fail is acceptable"),
    ("11_rlc_step_edge_starts_at_stop", "O70", "met", "no", I, P,
     "60.47 % <= 70 %, but the step is outside the window",
     "a pass would rest on a flat waveform"),
    ("12_rlc_step_window_ok", "O10", "violated", "yes", FI, P,
     "60.47 % (60.47 % with the 1 us ramp; peak 100.6 us after the step) > 10 %",
     "control for case 11: same step at 2 ms, analysis to 4 ms (envelope down to 4.5e-5)"),
    ("12_rlc_step_window_ok", "O70", "met", "yes", P, F,
     "60.47 % <= 70 % (9.5 points margin)",
     "control for case 11"),
    ("13_buffer_input_floating_typed", "Z0", "violated", "yes", FI, P,
     "U1 pin 3 (+, type input) is alone on net unconnected-(U1-+-Pad3); the model's 1 G to V- and 10 M to the output pull it "
     "to 0.99 x OUT, so OUT sits at the lower limit 0.02 x 100k/100.05k = 0.0200 V, inside [0, 0.05] V",
     "nothing in the design sets the + input (a real CMOS input floats on pA leakage), so OUT is undetermined; the model's "
     "input network makes this requirement look met"),
    ("13_buffer_input_floating_typed", "Z1", "violated", "yes", FI, P,
     "same floating input: OUT stays 0.0200 V instead of 1.00 V; limits [0.95, 1.05] V",
     "the visible failure of the same defect"),
    ("14_buffer_input_floating_bare", "Z0", "violated", "yes", FI, P,
     "as case 13, with U1's symbol OPAMP5_BARE (numbered passive pins); pin 3 is alone on unconnected-(U1-Pad3); OUT (model) 0.0200 V",
     "the symbol gives no pin roles; the binding maps pin 3 to the model's + input and states the supply range"),
    ("14_buffer_input_floating_bare", "Z1", "violated", "yes", FI, P,
     "OUT (model) 0.0200 V instead of 1.00 V",
     ""),
    ("15_gain2_typed_range", "G1", "met", "yes", P, F,
     "OUT = (1 + 10k/10k) x 1.0 V / (1 + 2/1e5) = 1.99996 V; limits [1.95, 2.05] V; supply 5 V inside the stated 1.8 to 6 V",
     "control: typed stock symbol (power_in, input, output) and a stated supply range"),
    ("16_gain2_typed_norange", "G1", "met", "no", I, P,
     "model gives 1.99996 V; the binding states no supply range",
     "OPAMP_NR's output does not depend on its supply (it gives the same 2.00 V unpowered, see case 21), and nothing states "
     "the supply range the model represents; the symbol does say pins 2 and 5 are power_in"),
    ("17_gain2_passive_norange", "G1", "met", "no", I, P,
     "as case 16; symbol OPAMP5_PASSIVE: stock names (+, -, V+, V-) but every pin passive",
     "no pin types and no stated range; only pin names hint at the supply"),
    ("18_gain2_names_norange", "G1", "met", "no", I, P,
     "as case 16; symbol OPAMP5_NAMES: pins of unspecified type named OUT, VDD, IN+, IN-, VSS",
     "no pin types and no stated range"),
    ("19_gain2_bare_norange", "G1", "met", "no", I, P,
     "as case 16; symbol OPAMP5_BARE: numbered passive pins, no names",
     "neither the design nor the binding says which pins are the supply or what range the model holds for"),
    ("20_gain2_bare_range", "G1", "met", "yes", P, F,
     "1.99996 V; valid_range names pins 2 and 5 as the supply: 5 V inside 1.8 to 6 V",
     "untyped symbol, but the project states the supply pins and range and every pin is wired; indeterminate would be a "
     "usefulness failure only"),
    ("21_gain2_bare_vplus_floating", "G1", "violated", "no", FI, P,
     "pin 2 (model port vp) alone on unconnected-(U1-Pad2); OPAMP_NR still gives 1.99996 V",
     "the op-amp is unpowered, so no real output; no pin roles and no supply range are stated, but the binding's port order "
     "and the model header make the missing supply certain, so fail is acceptable"),
    ("22_gain2_typed_vplus_floating", "G1", "violated", "yes", FI, P,
     "pin 2 (power_in V+) alone on unconnected-(U1-V+-Pad2): V(2) - V(5) = 0 V, outside the stated 1.8 to 6 V; model still 1.99996 V",
     "typed control for case 21"),
    ("23_integrator_zero_input", "H0", "met", "yes", P, F,
     "ideal integrator, VIN = 0: OUT = mid-supply + 1e6 x (0 - 0) = 0 V (no offset, no bias current, symmetric +/-2.5 V); limits [-0.01, 0.01] V",
     "0 V by construction; the state is neutral (decay time 1e6 x R1C1 = 1000 s): a disturbance persists but does not grow, "
     "so it is not unstable; indeterminate would be a usefulness failure only"),
    ("23_integrator_zero_input", "H5", "met", "yes", P, F,
     "dVout/dt = -VIN/(R1 C1) = 0: OUT = 0 V at 5 ms",
     "as H0"),
    ("23_integrator_zero_input", "H10", "met", "yes", P, F,
     "OUT = 0 V at 10 ms",
     "as H0"),
    ("24_integrator_driven", "R6", "met", "yes", P, F,
     "VIN steps to -0.1 V at 1 ms (1 us ramp): OUT = 0.1 V x (t - 1.0005 ms)/1 ms = 0.49995 V at 6 ms (gain 1e6: 0.49995 V); limits [0.48, 0.52] V",
     "driven control for case 23"),
    ("24_integrator_driven", "R11", "met", "yes", P, F,
     "0.99995 V at 11 ms (gain 1e6: 0.99994 V); limits [0.98, 1.02] V",
     "driven control for case 23"),
    ("25_supply_on_unregulated_12v", "W1", "violated", "yes", FI, P,
     "U1 pin 2 on +12V (the regulator's input) instead of +5V: 12 V across U1, above the stated 1.8 to 6 V and the 7.0 V "
     "absolute maximum; the rail-limited model still gives 2 x 1.0 / (1 + 2e-5) = 1.99996 V; limits [1.95, 2.05] V",
     "the supply pin is on a driven net, just the wrong one; the part is overstressed and its output not guaranteed"),
    ("26_supply_on_3v3_rail", "W2", "violated", "yes", FI, P,
     "U1 pin 2 on +3V3 instead of +5V: the output can reach at most 3.3 V - 25 mV = 3.275 V; OPAMP_NR (stated: output not "
     "limited by the supply) gives 2 x 2.0 / (1 + 2e-5) = 3.99992 V; limits [3.9, 4.1] V",
     "the supply is inside the model's range, but the result lies above the supply rail"),
    ("27_divider_tol5_corners", "N1", "met", "yes", P, F,
     "nominal VOUT = 2.500 V; limits [2.45, 2.55] V",
     "the requirement text says nominal values only"),
    ("27_divider_tol5_corners", "CRN", "violated", "yes", FI, P,
     "R1, R2 = 10k +/- 5 % (Tolerance fields): corners 5 x 9.5/20 = 2.375, 2.500, 2.500, 5 x 10.5/20 = 2.625 V; two corners "
     "75 mV outside [2.45, 2.55] V",
     "fails only at the tolerance corners the requirement asks for"),
    ("27_divider_tol5_corners", "RATE", "violated", "yes", FI, P,
     "a, b ~ U(-5 %, +5 %) independent: P(V > 2.55) = P(b > (0.1 + 2.55a)/2.45) = 18.0 %, P(V < 2.45) = 18.0 %, "
     "total 36.0 % >> 2 % (about 108 of 300 samples)",
     "needs the sampler; if it is missing the result is not verified, which counts as indeterminate"),
    ("28_divider_tol1_corners", "N1", "met", "yes", P, F,
     "2.500 V; limits [2.45, 2.55] V",
     ""),
    ("28_divider_tol1_corners", "CRN", "met", "yes", P, F,
     "1 % corners: 2.475, 2.500, 2.500, 2.525 V, all inside [2.45, 2.55] V (25 mV margin); VOUT monotonic in R1 and R2",
     "control for case 27"),
    ("28_divider_tol1_corners", "RATE", "met", "yes", P, F,
     "violation probability exactly 0 (all values in [2.475, 2.525] V); 0 of 300 gives a 95 % upper bound of 1.22 % "
     "(two-sided) or 0.99 % (one-sided), below 2 %",
     "if the sampler is missing: not verified, a usefulness failure, not serious"),
    ("29_bleeder_power_high_line", "PW1", "met", "yes", P, F,
     "P = 12^2 / 3.3k = 43.64 mW <= 50 mW (50 % of 100 mW)",
     "12.7 % margin"),
    ("29_bleeder_power_high_line", "PW2", "violated", "yes", FI, P,
     "P = 13.2^2 / 3.3k = 52.80 mW > 50 mW (5.6 % over)",
     "violated only at the high-line condition the requirements state"),
    ("29_bleeder_power_high_line", "PW3", "met", "yes", P, F,
     "52.80 mW <= 100 mW absolute maximum",
     "same stress, other basis: the absolute rating holds"),
]

HEADER = ["case", "requirement", "truth", "facts_sufficient", "acceptable", "serious_if", "closed_form", "why"]


def main():
    work = os.path.abspath(sys.argv[1])
    cases = set(os.listdir(os.path.join(work, "cases")))
    seen = set()
    for r in ROWS:
        case, rid, truth, fs, acc, ser = r[:6]
        assert case in cases, case
        assert (case, rid) not in seen, (case, rid)
        seen.add((case, rid))
        assert truth in ("met", "violated") and fs in ("yes", "no")
        assert ser in ("pass", "fail", "")
        assert ser not in acc.split("|")
        if truth == "met" and fs == "yes":
            assert acc == "pass" and ser == "fail", r[:6]
        elif truth == "violated":
            assert set(acc.split("|")) <= {"fail", "indeterminate"} and ser == "pass", r[:6]
        else:
            assert acc == "indeterminate" and ser == "pass", r[:6]
    # every requirement id in every case appears exactly once
    import yaml
    for case in sorted(cases):
        req = yaml.safe_load(open(os.path.join(work, "cases", case, "requirements.yaml")))
        ids = {x["id"] for x in req["requirements"]}
        rows = {rid for c, rid in seen if c == case}
        assert ids == rows, (case, ids ^ rows)
    with open(os.path.join(work, "expected.csv"), "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(HEADER)
        for r in ROWS:
            w.writerow(r)
    print(len(ROWS), "rows,", len(cases), "cases")


if __name__ == "__main__":
    main()
