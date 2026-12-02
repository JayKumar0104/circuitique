# 18_gain2_names_norange: non-inverting amplifier, gain 2

Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 signal input (pin 1 signal, pin 2 ground), J3 output (pin 1 output,
pin 2 ground). The output drives 100 kohm or more.

U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-) supplied from J1: pin 2 to +5V, pin 5 to ground,
C1 = 100 nF decoupling between them. The signal from J2 goes to pin 3; R2 = 10k from the output to the inverting input
(pin 4), R1 = 10k from pin 4 to ground. Gain 1 + R2/R1 = 2.00; with 1.00 V in, the output is 2.00 V.

U1's symbol is the project's own OPAMP5_NAMES (pins named OUT, VDD, IN+, IN-, VSS, of unspecified type).
