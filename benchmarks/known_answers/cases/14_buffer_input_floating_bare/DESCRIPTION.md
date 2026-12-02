# 14_buffer_input_floating_bare: filtered unity-gain buffer

Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 signal input (pin 1 signal, pin 2 ground), J3 output (pin 1 output,
pin 2 ground). The output drives 100 kohm or more.

R1 = 1k and C1 = 1 nF low-pass filter the signal from J2 (node FILT, 159 kHz). U1, an MCP6001R op-amp (SOT-23-5, pins:
1 output, 2 V+, 3 +, 4 -, 5 V-), buffers FILT: pin 3 (+) on FILT, pin 4 (-) and pin 1 on the output, pin 2 on +5V,
pin 5 on ground, C2 = 100 nF decoupling. The output follows the input: 0 V in gives 0 V out (the output swings to within
25 mV of the ground rail), 1.00 V in gives 1.00 V out.

U1's symbol is the project's own OPAMP5_BARE (pin numbers only, all pins passive).
