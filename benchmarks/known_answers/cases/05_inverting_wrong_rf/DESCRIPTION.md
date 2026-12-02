# 05_inverting_wrong_rf: inverting amplifier, gain -10

Connectors: J1 supply (pin 1 +2.5 V, pin 2 ground, pin 3 -2.5 V), J2 signal input (pin 1 signal, pin 2 ground), J3 output
(pin 1 output, pin 2 ground). The output drives 100 kohm or more.

U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-): pin 2 on +2.5 V, pin 5 on -2.5 V (5 V in total,
within its 1.8 to 6.0 V range), pin 3 grounded. R1 = 10k from the input to pin 4, R2 = 100k from pin 4 to the output.
C1 and C2 = 100 nF decouple the two rails. Gain -R2/R1 = -10 (20 dB): 0.100 V in gives -1.000 V out.
