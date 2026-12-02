# 11_rlc_step_edge_starts_at_stop: RLC low-pass, step response

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1, pin 2 ground) towards an input far above
1 Mohm. R1 = 100 ohm and L1 = 10 mH in series, C1 = 100 nF to ground: a second-order low-pass with
w0 = 1/sqrt(L C) = 31623 rad/s (5033 Hz) and damping ratio zeta = (R/2) sqrt(C/L) = 0.1581.
A step therefore overshoots by exp(-pi zeta / sqrt(1 - zeta^2)) = 60.5 %; the peak comes 100.6 us after the step.

Test stimulus: a step from 0 to 1 V at 2 ms with a 1 us ramp.
