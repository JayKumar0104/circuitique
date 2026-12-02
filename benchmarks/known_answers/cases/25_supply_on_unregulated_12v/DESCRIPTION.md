# 25_supply_on_unregulated_12v: 12 V input, 5 V sensor amplifier

J1 (pin 1 +12 V, pin 2 ground) feeds U2, an AMS1117-5.0 fixed regulator (pins: 1 ground, 2 output, 3 input), C1 = 10 uF at
its input and C2 = 10 uF at its output. The regulated +5V supplies the sensor on J2 (pin 1 +5V, pin 2 sensor signal, pin 3
ground) and the amplifier.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), is supplied from the regulated +5V rail: pin 2 on
+5V, pin 5 on ground, C3 = 100 nF decoupling at U1. Its data sheet gives a supply range of 1.8 to 6.0 V and an absolute
maximum of 7.0 V between V+ and V-. It amplifies the sensor signal by 1 + R2/R1 = 2 (R2 = 10k output to pin 4, R1 = 10k
pin 4 to ground; sensor on pin 3). Output on J3 (pin 1, pin 2 ground) into 100 kohm or more. Sensor at 1.00 V: output 2.00 V.
