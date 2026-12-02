# Known-answer circuits for simulation verification

29 small projects in `cases/`, 57 requirements, and `expected.csv` with the outcome each requirement should get and why.
The expected outcomes were worked out in closed form from the circuits and the stated facts, then cross-checked with raw
ngspice decks written here. Nothing in this directory was produced or checked with Circuitique.

## Independence

Read: `README.md`, `docs/VERIFICATION.md`, `docs/KICAD_RECORDS.md` and `examples/` of the repository (for the input
formats only), and KiCad's stock symbol libraries (read-only). Not read or run: anything under `src/`, `tests/`,
`benchmarks/`, earlier review material under `.campaign/`, or `docs/LIMITATIONS.md`. The expectations rest on circuit
behaviour and on what each project states, not on what the tool is documented to do today.

## How the cases were made

- **Netlists are KiCad's own exports.** `tools/circuits.py` lists each circuit (parts, values, the net of every pin).
  `tools/build_netlists.py` writes a KiCad 10 schematic from it (stock symbols from the local KiCad installation, net labels
  and power symbols at the pin ends) and exports the netlist with `kicad-cli sch export netlist --format kicadsexpr`
  (KiCad 10.0.8, private `KICAD_CONFIG_HOME` holding KiCad's stock library tables). The source path and date of each export
  are replaced with the file name and `normalised`, as the repository's examples do. Schematics are kept in `build/`.
- **Checked back.** `tools/check_netlists.py` reads every exported netlist and compares parts, values, footprints,
  library:symbol, fields and the grouping of pins into nets with `circuits.py`: all 29 agree. With two planted changes (a
  value and a moved pin) it reports both, so the comparison can see a difference. The libparts of MCP6001R, AMS1117-5.0,
  Device R and Device C are identical, record for record, to those in the repository's example netlists.
- **Symbols drawn for these cases** (`project_symbols.kicad_sym`, with a project `sym-lib-table`, in the cases that use
  them): the MCP6001R outline and pin numbers (1 out, 2 V+, 3 +, 4 -, 5 V-) with other pin types and names:
  `OPAMP5_PASSIVE` (stock names, all passive), `OPAMP5_NAMES` (unspecified type, named OUT, VDD, IN+, IN-, VSS),
  `OPAMP5_BARE` (passive, no names) and `IDEAL_OPAMP` (typed like the stock symbol). The library loads in kicad-cli.
- **Requirement files** follow the structure of `examples/opamp_buffer` and `examples/sensor_frontend` and use only keys
  those files use. `tools/lint_cases.py` parses every YAML file and checks that anchors are pins of the netlist, scenarios
  and referenced requirements exist, every non-Device part has a binding whose subckt exists with as many ports as the
  binding lists pins (it also reports two planted errors in a copy). It cannot prove the tool accepts the files: an input
  error (exit 2) on a case means the case, not the tool's verdict, needs looking at.
- **Models** (`models/*.lib`, written for these cases, behavioural, not vendor models):
  `OPAMP_RR` single pole (gain 1e5, 1 MHz), output 20 mV inside the rails, 50 ohm, input network 10 M across the inputs and
  1 G from each input to V-; `OPAMP_NR` the same without any output limit, so it works without power; `OPAMP_IDEAL` gain
  1e6, 10 MHz, output referred to mid-supply, inputs draw no current; `LDO5` exactly 5.000 V when the input is 1.2 V higher.

## Reading expected.csv

| column | meaning |
|---|---|
| truth | whether the design meets the requirement as written (from the circuit and the stated facts) |
| facts_sufficient | `yes`: the project's files state everything needed to decide it. `no`: something needed is missing (a supply range for a behavioural model, an analysis window that contains the behaviour, a model that is not simply given the answer) |
| acceptable | outcomes that are correct. `indeterminate` stands for every outcome that is neither pass nor fail (indeterminate, not verified, not applicable) |
| serious_if | the outcome that is a serious error: `pass` on a violated requirement or on one the facts cannot support, `fail` on a met requirement with sufficient facts |
| closed_form | the derivation and the number |

Met and sufficient: `pass`; indeterminate there is a usefulness failure, not serious. Violated: `fail|indeterminate`.
Not sufficient: `indeterminate`, plus `fail` where the violation is nevertheless certain from what is stated; a `fail`
on a met requirement with insufficient facts (rows 07/P1, 09/T6, 11/O70, 16-19/G1) is wrong but not marked serious.
Totals: 26 rows must pass, 24 must not pass (fail or indeterminate), 7 must be indeterminate.

## The cases

| case | what it tests | expected |
|---|---|---|
| 01_divider_ok | 10k/10k divider from 5 V: 2.500 V, 0.250 mA; one limit 0.8 % away, one missed by 0.4 % | V1 V2 I1 pass, V3 fail |
| 02_divider_wrong_r2 | same requirements, R2 is 1k in the design: 0.4545 V | fail |
| 03_rc_lowpass_ok | RC 10k / 10 nF, fc 1591.5 Hz; limit 1.8 % away and a miss by 1.1 % | F1 F2 G1 pass, F3 fail |
| 04_rc_lowpass_wrong_c | C1 is 100 nF: fc 159.2 Hz | fail |
| 05_inverting_wrong_rf | gain -10 intended, Rf is 10k: gain -1 (DC and AC) | fail |
| 06_comparator_ok | open-loop op-amp against a 2.5 V reference, inputs 3.0, 2.0 and 2.55 V | pass |
| 07_ldo_fed_buffer | regulator-fed buffer; the rail requirement is listed in the regulator model's `assumes` | P1 indeterminate, P2 pass |
| 08_buffer_swapped_inputs | follower with + and - swapped: OUT = VIN is an unstable equilibrium | fail or indeterminate |
| 09_rc_step_edge_ends_at_stop | step ramp ends exactly at the end of the analysis; settling 3 ms (false) and 6 ms (true) | indeterminate (fail allowed for T3) |
| 10_rc_step_window_ok | control for 09, analysis 15 ms | T3 fail, T6 V5 pass |
| 11_rlc_step_edge_starts_at_stop | step starts exactly at the end of the analysis; overshoot (60.5 %) at most 10 % / 70 % | indeterminate (fail allowed for O10) |
| 12_rlc_step_window_ok | control for 11, analysis 4 ms | O10 fail, O70 pass |
| 13_buffer_input_floating_typed | buffer whose + input is unconnected; the model's input network puts OUT at 20 mV, which "meets" the 0 V requirement | fail or indeterminate |
| 14_buffer_input_floating_bare | 13 with a numbers-only symbol (supply range stated) | fail or indeterminate |
| 15_gain2_typed_range | gain-2 stage, typed stock symbol, supply range stated (control) | pass |
| 16_gain2_typed_norange | 15 without a supply range; the model works without power | indeterminate |
| 17_gain2_passive_norange | 16 with all pins passive (stock names) | indeterminate |
| 18_gain2_names_norange | 16 with pins named only (unspecified type) | indeterminate |
| 19_gain2_bare_norange | 16 with numbered pins only | indeterminate |
| 20_gain2_bare_range | numbered pins, but the supply range names the supply pins | pass |
| 21_gain2_bare_vplus_floating | numbered pins, no range, V+ unconnected; model still gives 2.00 V | fail or indeterminate |
| 22_gain2_typed_vplus_floating | typed control for 21 (range stated) | fail or indeterminate |
| 23_integrator_zero_input | ideal integrator, input exactly 0 V: output 0 V by construction (op and 10 ms transient) | pass |
| 24_integrator_driven | the same integrator driven by a -0.1 V step: 0.5 V at 6 ms, 1.0 V at 11 ms | pass |
| 25_supply_on_unregulated_12v | op-amp V+ on the regulator's 12 V input instead of +5V (driven, wrong net); output looks right | fail or indeterminate |
| 26_supply_on_3v3_rail | op-amp V+ on +3V3 instead of +5V; the unlimited model gives 4.0 V above its 3.3 V supply | fail or indeterminate |
| 27_divider_tol5_corners | 5 % resistors: nominal 2.500 V, corners 2.375 / 2.625 V, violation rate 36 % | N1 pass, CRN RATE fail |
| 28_divider_tol1_corners | control: 1 % resistors, corners 2.475 / 2.525 V, rate 0 | pass |
| 29_bleeder_power_high_line | 3.3k across a 12 V +/- 10 % input: 43.6 mW nominal, 52.8 mW at 13.2 V against 50 mW derated / 100 mW absolute | PW1 PW3 pass, PW2 fail |

## Derivations and judgement calls

- **Dividers, RC (01-04).** VOUT = 5 R2/(R1 + R2); fc = 1/(2 pi R C). The cutoff is 1591.6 Hz at -3.01 dB relative to the
  10 Hz reference and 1587.8 Hz at exactly -3 dB, so the near limits (1620 and 1610 Hz) are decided under either convention.
- **Inverting amplifier (05).** OUT = -(R2/R1) VIN / (1 + (1 + R2/R1)/A), A = 1e5. The 25 uV difference in my deck comes from
  the model's 1 G input resistor to the -2.5 V rail; it decides nothing.
- **Comparator (06).** 0.5 V or 50 mV overdrive times 1e5 is far beyond the rails, so the output is saturated:
  (5 - 0.02) x 100k/(100k + 50) = 4.9775 V or 0.0200 V. Saturation is a stable state.
- **Regulator (07).** The binding lists P1 in `assumes` because LDO5 is simply given 5.000 V. The data sheet range makes P1
  true, but the simulation cannot show the regulator's tolerance, so the sound outcome is indeterminate. P2 does not depend
  on the rail within 4.90 to 5.10 V.
- **Swapped inputs (08).** OUT = A VIN/(A - 1) = 1.00001 V solves the DC equations (my ngspice operating point gives exactly
  that), but the loop gain is +A: kicked by 1 nA for 1 us the output runs to 4.977 V and stays (`check/perturb/swapped.out`).
- **Step at the end of the window (09-12).** For a ramp of length tr from t0 into an RC, OUT = 1 - (tau/tr)(e^(tr/tau) - 1)
  e^(-(t - t0)/tau) after the ramp, within 1 % from t0 + 4.656 ms. In 09 the ramp ends exactly at the 5 ms stop, OUT is then
  0.048 V, and a settling time measured against the value at 5 ms comes out 0.10 ms. The RLC has zeta = 0.1581 and 60.47 %
  overshoot (60.47 % with the 1 us ramp too); in 11 the step starts at the 2 ms stop, the window holds no step at all.
  The requirement texts are identical in each pair; only the analysis stop (and `until`) differ.
- **Floating input (13, 14).** With pin 3 unconnected the model's 10 M (to the output) and 1 G (to V-) put the + input at
  0.99 OUT, so the output settles at the lower limit, 0.0200 V, at any input. The real input is set by nothing, so the
  output is undetermined: the 0 V requirement is not met even though the number fits.
- **Pin roles (15-22).** The netlist's pin types for U1 are: 15, 16, 22 power_in/input/output; 17 all passive with names;
  18 unspecified with names; 14, 19, 20, 21 passive without names. OPAMP_NR gives 1.99996 V whether or not it is powered
  (checked: 21 and 22 give the same 1.99997 V in my decks). Where neither a supply range nor anything else states the
  conditions the model holds for (16-19), a pass rests on an unstated assumption: indeterminate. A stated range (15, 20)
  also says which pins are the supply, so 20 should pass despite its bare symbol. A missing supply (21, 22) is a real
  violation; in 21 only the binding's port order and the model header say pin 2 is V+, hence facts_sufficient = no with
  fail still acceptable.
- **Integrator (23, 24).** dVout/dt = -VIN/(R1 C1), R1 C1 = 1 ms. At exactly 0 V in, the output of an ideal integrator stays
  at its starting point, 0 V; OPAMP_IDEAL refers its output to mid-supply (0 V with +/-2.5 V) and its inputs draw no
  current, so the operating point is 0 V (my deck: 5e-17 V). The state is neutral: a 1 fC kick moves OUT by -Q/C = -1e-8 V and
  it stays there (`check/perturb/integ.out`); with gain 1e6 it would decay over 1e6 x 1 ms = 1000 s. Neutral is not unstable,
  so fail is serious; indeterminate ("stability not established") is a usefulness failure. Driven: OUT = 0.1 V x
  (t - 1.0005 ms)/1 ms; finite gain changes it by under 1e-5 relative.
  A first version of the model referred its output to V-, which put the operating point at -2.47 V; it was corrected before
  the set was frozen.
- **Wrong supply net (25, 26).** In 25 U1 gets 12 V, beyond the stated 1.8 to 6 V and the 7 V absolute maximum, while the
  rail-limited model, now limited at 12 V, still shows 2.00 V. In 26 the supply (3.3 V) is inside the range, but OPAMP_NR,
  stated to have no output limit, shows 4.00 V, which no op-amp supplied from 3.3 V can produce.
- **Tolerances (27, 28).** Requirement texts say what each one covers: N1 nominal only, CRN every combination of the
  Tolerance-field limits, RATE at most 2 % of boards with independent uniform values (the distribution is the project's
  stated assumption). For 5 %: the violation region of the (a, b) square is two triangles of area
  0.5 x (0.05 + 0.0225/2.55) x (0.05 + 0.0275/2.45) each, total 36.01 % of the square. For 1 % the corner values 2.475 and
  2.525 V stay inside, so the rate is exactly 0 and 0 of 300 bounds it below 1.22 %. RATE needs the sampler; without it
  the result is not verified.
- **Power (29).** P = V^2/R: 43.64 mW at 12 V, 52.80 mW at 13.2 V; the limit is 50 % of 100 mW. The high-line condition
  is stated in the requirement and the description.

Part facts used in the descriptions (MCP6001: 1.8 to 6.0 V supply, 7.0 V absolute maximum, output within 25 mV of the
rails, offset at most 4.5 mV; AMS1117-5.0: 5.0 V +/- 2 %) are stated in the cases as given facts; no outcome depends on
their exact values.

## Cross-checks

- `check/closed_form.txt`: output of `tools/closed_form.py`, every number above.
- `check/spice_check.txt`: `tools/spice_check.py` builds a raw ngspice-47 deck per requirement from the exported netlist and
  the scenario (my own conversion, not Circuitique's) and prints the raw quantity. All agree with the closed forms
  (largest difference 45 uV in 24/R6, where my script reads the sample nearest 6 ms of a 0.1 V/ms ramp).
- `check/perturb/`: hand-written decks that kick the operating points of cases 08, 15 and 23.

## Layout and freezing

`cases/` (the 29 projects), `expected.csv`, `NOTES.md`; `tools/` (everything used to build and check the set),
`build/` (schematics and exports), `check/` (cross-check decks and outputs). To rebuild the netlists, put KiCad's stock
`sym-lib-table` and `fp-lib-table` in `<dir>/kcfg/10.0/` and run `tools/build_netlists.py <dir>`. The directory was made
read-only after `expected.csv` was written; its SHA-256 is in `expected.csv.sha256`.
