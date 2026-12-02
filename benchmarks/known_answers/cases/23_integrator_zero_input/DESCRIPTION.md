# 23_integrator_zero_input: ideal inverting integrator

A teaching circuit for simulation: U1 is an ideal op-amp (symbol IDEAL_OPAMP drawn for this project: 1 output, 2 V+, 3 +,
4 -, 5 V-; no offset, no bias current), supplied with +/-2.5 V from J1 (pin 1 +2.5 V, pin 2 ground, pin 3 -2.5 V).
The input from J2 (pin 1 input, pin 2 ground) goes through R1 = 10k to the inverting input; C1 = 100 nF from the inverting
input to the output; the non-inverting input is grounded. Output on J3 (pin 1, pin 2 ground), load 100 kohm or more.

dVout/dt = -Vin / (R1 C1), with R1 C1 = 1.000 ms. With the input held at exactly 0 V the ideal integrator starts at, and
stays at, 0 V. With the input stepped from 0 to -0.1 V at 1 ms the output ramps up at 0.1 V per ms:
Vout(t) = 0.1 V x (t - 1 ms) / 1 ms.
