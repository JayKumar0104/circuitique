#!/usr/bin/env python3
"""Closed-form values behind expected.csv (no simulator). Prints one line per quantity."""
import math

out = {}


def put(k, v):
    out[k] = v
    print(f"{k:42s} {v!r}")


A0_RR = 1e5          # OPAMP_RR / OPAMP_NR open-loop DC gain
A0_ID = 1e6          # OPAMP_IDEAL

# 01 / 02 divider -------------------------------------------------------------------------------------------------
put("01 VOUT", 5 * 10e3 / 20e3)
put("01 I(VS) mA", 5 / 20e3 * 1e3)
put("02 VOUT (R2=1k)", 5 * 1e3 / 11e3)
put("02 I(VS) mA", 5 / 11e3 * 1e3)

# 03 / 04 RC low-pass ---------------------------------------------------------------------------------------------
for tag, R, C in (("03", 10e3, 10e-9), ("04", 10e3, 100e-9)):
    fc = 1 / (2 * math.pi * R * C)
    put(f"{tag} fc (1/2piRC) Hz", fc)
    ref = 1 / math.sqrt(1 + (10 / fc) ** 2)
    # frequency where |H| = |H(10 Hz)| / sqrt(2)  and where |H| = |H(10 Hz)| x 10^(-3/20)
    put(f"{tag} f(-3.01 dB rel 10 Hz) Hz", fc * math.sqrt(1 + 2 * (10 / fc) ** 2))
    g = 10 ** (-3 / 20) * ref
    put(f"{tag} f(-3.00 dB rel 10 Hz) Hz", fc * math.sqrt(1 / g ** 2 - 1))
    put(f"{tag} |H(10 kHz)| dB", 20 * math.log10(1 / math.sqrt(1 + (10e3 / fc) ** 2)))
    put(f"{tag} |H(10 Hz)| dB", 20 * math.log10(ref))

# 05 inverting, R1 = R2 = 10k (design), intended R2 = 100k ---------------------------------------------------------
beta_ng = 1 + 10e3 / 10e3
put("05 OUT dc (gain -1, A0 1e5)", -0.1 * (10e3 / 10e3) / (1 + beta_ng / A0_RR))
A1k = A0_RR / complex(1, 1e3 / 10)
put("05 |gain| 1 kHz dB", 20 * math.log10(abs((10e3 / 10e3) / (1 + beta_ng / A1k))))
put("05 intended OUT dc", -0.1 * 10)

# 06 comparator: output 20 mV inside the rails, 50 ohm into 100k ---------------------------------------------------
put("06 VREF", 5 * 10e3 / 20e3)
put("06 OUT high", (5 - 0.02) * 100e3 / (100e3 + 50))
put("06 OUT low", 0.02 * 100e3 / (100e3 + 50))
put("06 overdrive x A0 at 2.55 V (V)", 0.05 * A0_RR)

# 07 regulator-fed buffer -------------------------------------------------------------------------------------------
put("07 rail (model) V", 5.0 - 0.1 * (5.0 / 50e3))          # 0.1 ohm x op-amp quiescent current
put("07 OUT", 1.5 / (1 + 1 / A0_RR))

# 08 swapped inputs: equilibrium OUT = VIN is unstable (loop gain +A0 around the + input) ---------------------------
put("08 unstable equilibrium OUT", 1.0 * A0_RR / (A0_RR - 1))
put("08 rails (model) low/high", (0.02 * 100e3 / 100.05e3, 4.98 * 100e3 / 100.05e3))

# 09 / 10 RC step: tau 1 ms, ramp 0.1 ms from t0 = 4.9 ms ----------------------------------------------------------
tau, tr = 1e-3, 1e-4
k = (tau / tr) * (math.exp(tr / tau) - 1)
put("09 k = (tau/tr)(e^(tr/tau)-1)", k)
put("09 1% settling after t0 (final 1 V) ms", tau * math.log(100 * k) * 1e3)
put("09 OUT at end of ramp (5 ms)", 1 - (tau / tr) * (1 - math.exp(-tr / tau)))
F15 = 1 - k * math.exp(-(15e-3 - 4.9e-3) / tau)
put("10 OUT at 15 ms", F15)
put("10 1% settling, band 1% of final at 15 ms, ms",
    -tau * math.log(0.01 * F15 / k + math.exp(-(15e-3 - 4.9e-3) / tau)) * 1e3)
put("10 OUT at 9.9 ms", 1 - k * math.exp(-5e-3 / tau))

# 11 / 12 RLC step ---------------------------------------------------------------------------------------------------
R, L, C = 100.0, 10e-3, 100e-9
w0 = 1 / math.sqrt(L * C)
z = R / 2 * math.sqrt(C / L)
wd = w0 * math.sqrt(1 - z * z)
put("11 w0 rad/s", w0)
put("11 f0 Hz", w0 / 2 / math.pi)
put("11 zeta", z)
os_ = math.exp(-math.pi * z / math.sqrt(1 - z * z))
put("11 overshoot % (ideal step)", 100 * os_)
put("11 peak time after step us", math.pi / wd * 1e6)
put("11 overshoot % with 1 us ramp", 100 * os_ * abs(math.sin(wd * 1e-6 / 2) / (wd * 1e-6 / 2)))
put("12 envelope after 2 ms (fraction)", math.exp(-z * w0 * 2e-3))

# 13 / 14 floating + input: model input network --------------------------------------------------------------------
# inp sees rin (10 Meg) to inn = out and rcp (1 G) to vn = 0: inp = out x 1G/(1G + 10Meg); A0 (inp - inn) < 0 for any
# out > 0, so the output sits at the lower clamp, 20 mV inside the ground rail.
put("13 inp/out ratio", 1e9 / (1e9 + 10e6))
put("13 OUT (model, any input)", 0.02 * 100e3 / 100.05e3)

# 15 - 22 gain 2 ------------------------------------------------------------------------------------------------------
put("15 OUT", 2 * 1.0 / (1 + 2 / A0_RR))

# 23 / 24 integrator, RC = 1 ms ------------------------------------------------------------------------------------
RC = 10e3 * 100e-9
put("23 OUT at 0 V input", 0.0)
for t in (6e-3, 11e-3):
    tp = t - 1e-3 - 0.5e-6        # ramp of the input step counts half
    ideal = 0.1 * tp / RC
    leaky = 0.1 * A0_ID * (1 - math.exp(-tp / (RC * (A0_ID + 1))))
    put(f"24 OUT at {t*1e3:.0f} ms (ideal)", ideal)
    put(f"24 OUT at {t*1e3:.0f} ms (A0 1e6)", leaky)

# 25 / 26 wrong supply net ---------------------------------------------------------------------------------------------
put("25 OUT (model)", 2 * 1.0 / (1 + 2 / A0_RR))
put("25 U1 supply V", 12.0)
put("26 OUT (model, no output limit)", 2 * 2.0 / (1 + 2 / A0_RR))
put("26 highest possible OUT (3.3 V - 25 mV)", 3.3 - 0.025)

# 27 / 28 tolerances ---------------------------------------------------------------------------------------------------
for tag, t in (("27", 0.05), ("28", 0.01)):
    corners = sorted(5 * 10e3 * (1 + b) / (10e3 * (1 + a) + 10e3 * (1 + b)) for a in (-t, t) for b in (-t, t))
    put(f"{tag} corner VOUTs", corners)
    # exact violation probability for a, b ~ U(-t, t): V > 2.55 iff b > (0.1 + 2.55 a)/2.45,
    # V < 2.45 iff b < (2.45 a - 0.1)/2.55; integrate the strip lengths (piecewise linear, done finely)
    n = 200000
    hi = lo = 0.0
    for i in range(n):
        a = -t + (i + 0.5) * (2 * t / n)
        g1 = (0.1 + 2.55 * a) / 2.45
        g2 = (2.45 * a - 0.1) / 2.55
        hi += max(0.0, t - max(-t, g1))
        lo += max(0.0, min(t, g2) + t)
    rate = (hi + lo) * (2 * t / n) / (2 * t) ** 2
    put(f"{tag} violation probability", rate)
put("27 triangle area check", 2 * 0.5 * (0.05 + (0.1225 - 0.1) / 2.55) * (0.05 + 0.0275 / 2.45) / 0.01)
put("28 0/300 upper bound, two-sided 95 %", 1 - 0.025 ** (1 / 300))
put("28 0/300 upper bound, one-sided 95 %", 1 - 0.05 ** (1 / 300))
# 27: binomial 300 at p = 0.36: mean and the Clopper-Pearson lower bound for the expected count
p = 0.3601
put("27 expected violations in 300", 300 * p)

# 29 power -------------------------------------------------------------------------------------------------------------
put("29 P(12 V) mW", 12 ** 2 / 3.3e3 * 1e3)
put("29 P(13.2 V) mW", 13.2 ** 2 / 3.3e3 * 1e3)
put("29 margin at 13.2 V over 50 mW %", (13.2 ** 2 / 3.3e3 * 1e3 / 50 - 1) * 100)
put("29 margin at 12 V under 50 mW %", (1 - 12 ** 2 / 3.3e3 * 1e3 / 50) * 100)
