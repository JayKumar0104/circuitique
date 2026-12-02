# 08_buffer_swapped_inputs: unity-gain buffer

Connectors: J1 supply (pin 1 +5 V, pin 2 ground), J2 signal input (pin 1 signal, pin 2 ground), J3 output (pin 1 output,
pin 2 ground). The output drives 100 kohm or more.

U1 is an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-) on +5V (pin 2) and ground (pin 5), C1 = 100 nF
decoupling. Unity-gain follower: the signal from J2 to pin 3 (+), the output (pin 1) fed back to pin 4 (-).
With 1.00 V in, the output is 1.00 V.
