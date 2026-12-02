# 27_divider_tol5_corners: resistive divider with stated resistor tolerances

A 5 V supply arrives on J1 (pin 1 +5 V, pin 2 ground). R1 (10k, upper) and R2 (10k, lower) divide it; the midpoint VOUT
goes to J2 pin 1 (pin 2 ground), towards an input far above 1 Mohm. Both resistors are +/- 5 % parts (Tolerance field).

VOUT = 5 V x R2 / (R1 + R2): 2.500 V at the nominal values. The output must stay within 2.45 to 2.55 V. Requirement N1
is about the nominal values only; CRN asks for the same limits at every combination of the tolerance limits of R1 and R2,
and RATE asks that at most 2 % of boards, with R1 and R2 independent and uniform within their tolerance, fall outside.
At the corners: R1 high and R2 low give 5 x 9.5k / (10.5k + 9.5k) = 2.375 V, R1 low and R2 high give 2.625 V.
