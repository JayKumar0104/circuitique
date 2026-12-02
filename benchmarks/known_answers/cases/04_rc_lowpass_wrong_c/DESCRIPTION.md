# 04_rc_lowpass_wrong_c: RC low-pass filter

The signal arrives on J1 (pin 1 signal, pin 2 ground) and leaves on J2 (pin 1 filtered signal, pin 2 ground) towards an
input far above 1 Mohm. R1 = 10k in series, C1 = 10 nF to ground: a first-order low-pass with
fc = 1 / (2 pi x 10k x 10 nF) = 1591.5 Hz. At 10 kHz the response is 1/sqrt(1 + (10000/1591.5)^2) = -16.07 dB.
