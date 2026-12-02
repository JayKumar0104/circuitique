# 29_bleeder_power_high_line: input bleeder resistor

The board's input J1 (pin 1 +VIN, pin 2 ground) takes 12 V +/- 10 % (10.8 to 13.2 V). C1 = 10 uF across the input; R1 = 3.3k
bleeds C1 when the supply is removed. R1 is a 0603 thick-film resistor rated 0.1 W (absolute maximum at 70 degC); the
design rule is that a resistor dissipates at most 50 % of its rating, 50 mW, under every stated operating condition.

R1 dissipates VIN^2 / 3.3k: 43.6 mW at 12.0 V, 52.8 mW at 13.2 V.
