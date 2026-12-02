# 09_rc_step_edge_ends_at_stop: RC low-pass, step response

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1, pin 2 ground) towards an input far above
1 Mohm. R1 = 10k in series, C1 = 100 nF to ground: tau = R1 C1 = 1.000 ms.

Test stimulus: a step from 0 to 1 V, starting at 4.9 ms with a 100 us ramp. After a ramp of length tr starting at t0 the
output is 1 - (tau/tr)(e^(tr/tau) - 1) e^(-(t - t0)/tau), so it is within 1 % of 1 V from
t0 + tau ln(100 (tau/tr)(e^(tr/tau) - 1)) = t0 + 4.656 ms on.
