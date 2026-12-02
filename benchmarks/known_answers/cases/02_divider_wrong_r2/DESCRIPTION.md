# 02_divider_wrong_r2: resistive divider

A 5 V supply arrives on J1 (pin 1 +5 V, pin 2 ground). R1 (10k, upper) and R2 (10k, lower) divide it; the midpoint VOUT
goes to J2 pin 1 (pin 2 ground). The stage after J2 has an input resistance far above 1 Mohm and is not part of this design.

Intended values: VOUT = 5 V x 10k / (10k + 10k) = 2.500 V; current drawn from the supply 5 V / 20k = 0.250 mA.
