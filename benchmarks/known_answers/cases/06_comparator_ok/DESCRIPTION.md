# 06_comparator_ok: op-amp used as a comparator

Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 input (pin 1 input, pin 2 ground), J3 output (pin 1 output, pin 2
ground). The output drives 100 kohm or more.

R1 = R2 = 10k divide +5V to a 2.500 V reference REF. U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-)
runs open loop: pin 3 (+) on the input, pin 4 (-) on REF, pin 2 on +5V, pin 5 on ground, C1 = 100 nF decoupling.
Inputs above 2.5 V drive the output high (to within 25 mV of +5 V), inputs below drive it low (within 25 mV of ground).
The op-amp's offset (at most 4.5 mV) is far below the 50 mV overdrive of the smallest input considered (2.55 V).
