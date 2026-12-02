# 07_ldo_fed_buffer: regulator-fed unity-gain buffer

J1 (pin 1 +12 V, pin 2 ground) feeds U2, an AMS1117-5.0 fixed regulator (pins: 1 ground, 2 output, 3 input), with
C1 = 10 uF at its input and C2 = 10 uF at its output. The regulator's data sheet gives 5.0 V +/- 2 % over line, load and
temperature, so the +5V rail is 4.90 to 5.10 V.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), runs from +5V (pin 2; pin 5 ground; C3 = 100 nF
decoupling) and buffers the signal from J2 (pin 1 signal, pin 2 ground): pin 3 on the signal, pins 1 and 4 on the output,
which leaves on J3 (pin 1, pin 2 ground) into 100 kohm or more. With 1.50 V in, the output is 1.50 V.
