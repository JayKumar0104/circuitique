# 26_supply_on_3v3_rail: gain-2 amplifier on a board with two rails

J1 brings two rails: pin 1 +5 V, pin 2 +3.3 V, pin 3 ground (C1 and C2 = 100 nF decouple them). The +3.3 V rail is for
other circuits; the amplifier runs from +5V.

U1, an MCP6001R op-amp (SOT-23-5, pins: 1 output, 2 V+, 3 +, 4 -, 5 V-), on +5V (pin 2) and ground (pin 5), amplifies the
signal from J2 (pin 1 signal, pin 2 ground; to pin 3) by 1 + R2/R1 = 2 (R2 = 10k output to pin 4, R1 = 10k pin 4 to
ground). Output on J3 (pin 1, pin 2 ground) into 100 kohm or more. The output swings to within 25 mV of its supply
rails, so a 2.00 V input gives 4.00 V out with headroom.
