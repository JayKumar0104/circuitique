"""Ordinary circuits must be decided, unstable ones must not pass. Found by independent review: half of a set like this ended undecided.

Circuits: 'REF value net net'; U: 'opa' or 'cmp', + - vp vn out; Q: 'npn', 'pnp' c b e, 'nmos' d g s; D: anode, cathode.
Requirements: 'v net min max', 'at net time min max', 'in net from to min max', 'gain net frequency min max (dB)', 'i part min max',
'dc net from to min max', 'settle net after until band max'. The limits are worked out by hand: (A vin - 2.5 V) / (1 + A/G) for an
amplifier with A = 1e5 between +-2.5 V, divider ratios, Vbe = 0.6 to 0.75 V, diode drops, gm Rc. Every requirement is also put
the other way round (its lower limit as upper limit), where it must fail."""
import re

import pytest

from circuitique.verify.model import Verdict
from circuitique.verify.spice.models import ModelError, read_model
from circuitique.verify.spice import crosscheck
from test_spice_support import Bench, C, J, L, R, needs_ngspice, divider, op, value

MODELS = """.model 2N3904 NPN(Is=6.734f Xti=3 Eg=1.11 Vaf=74.03 Bf=416.4 Ne=1.259 Ise=6.734f Ikf=66.78m Xtb=1.5 Br=.7371 Nc=2 Isc=0 Ikr=0 Rc=1 Cjc=3.638p Mjc=.3085 Vjc=.75 Fc=.5 Cje=4.493p Mje=.2593 Vje=.75 Tr=239.5n Tf=301.2p Itf=.4 Vtf=4 Xtf=2 Rb=10)
.model 2N3906 PNP(Is=1.41f Xti=3 Eg=1.11 Vaf=18.7 Bf=180.7 Ne=1.5 Ise=0 Ikf=80m Xtb=1.5 Br=4.977 Nc=2 Isc=0 Ikr=0 Rc=2.5 Cjc=9.728p Mjc=.5776 Vjc=.75 Fc=.5 Cje=8.063p Mje=.3677 Vje=.75 Tr=33.42n Tf=179.3p Itf=.4 Vtf=4 Xtf=6 Rb=10)
.model 1N4148 D(Is=2.682n N=1.836 Rs=.5664 Ikf=44.17m Xti=3 Eg=1.11 Cjo=4p M=.3333 Vj=.5 Fc=.5 Isr=1.565n Nr=2 Bv=100 Ibv=100u Tt=11.54n)
.model DZ5V1 D(Is=1e-14 N=1.1 Rs=5 Bv=5.1 Ibv=5m Cjo=100p)
.model DS D(Is=1e-6 N=1.05 Rs=.05 Cjo=100p Bv=40)
.model 2N7002 VDMOS(Rg=3 Vto=1.6 Rd=0.1 Rs=.75 Rb=.14 Kp=.17 Cgdmax=80p Cgdmin=12p Cgs=50p Cjo=50p Is=4e-14)
.model DLED D(is=1e-18 n=1.9 rs=2)
.model DLED2 D(Is=93.1p Rs=42m N=4.61 Cjo=2.97p)
"""
AMP = """.subckt {} inp inn vp vn out
rid inp inn 1e12
ricm inp vn 1e12
rq vp vn 50k
g1 vn p inp inn 1e-3
rp p vn 1e8
cp p vn {}
eh hi vn vp vn 1
dh p hi dc
dl vn p dc
eo o vn value={{min(max(v(p,vn),{}),v(vp,vn)-{})}}
ro o out 100
.model dc D(is=1e-14 n=0.1)
.ends
"""
LIB = MODELS + AMP.format("OPA", "159.15p", 0.025, 0.025) + AMP.format("CMP", "1p", 0.1, 0.1)
# what the data sheet of an amplifier says about its pins and its supply, stated in its binding (the symbols here have no pin types)
AMP_FACTS = {"roles": {"3": "input", "4": "input", "2": "supply", "5": "ground", "1": "output"},      # ports inp inn vp vn out are pins 3 4 2 5 1
             "valid_range": {"voltage": [{"between": ["2", "5"], "min": "1.5 V", "max": "40 V"}]}}
KINDS = {"opa": ("X", "OPA", "34251"), "cmp": ("X", "CMP", "34251"), "npn": ("Q", "2N3904", "312"), "pnp": ("Q", "2N3906", "312"), "nmos": ("M", "2N7002", "312"),
         "d": ("D", "1N4148", "21"), "z": ("D", "DZ5V1", "21"), "s": ("D", "DS", "21"), "led": ("D", "DLED", "21"), "led2": ("D", "DLED2", "21")}
NUM = re.compile(r"(-?[0-9.]+)([munpkM]?)")


def num(t, unit="V"):
    m = NUM.match(t)
    return f"{m.group(1)} {m.group(2)}{unit}"


def build(path, circuit, sources, analysis, reqs):
    parts, nets, models = {}, {}, {"J1": {"expect_value": "Conn", "open": True}}
    for line in circuit.split("; "):
        ref, *rest = line.split()
        pins = "12"
        if ref == "J1":
            parts[ref], pins = J(), [str(i + 1) for i in range(len(rest))]
        elif rest[0] in KINDS:
            typ, model, pins = KINDS[rest[0]]
            parts[ref] = ("My", "PART", rest[0])
            models[ref] = {"expect_value": rest[0], "include": "m.lib", "pins": list(pins), "source": "t", **({"subckt": model, **AMP_FACTS} if typ == "X" else {"model": model, "type": typ})}
            rest = rest[1:]
        else:
            parts[ref] = {"R": R, "C": C, "L": L}[ref[0]](rest[0])
            rest = rest[1:]
        for p, n in zip(pins, rest):
            nets.setdefault(n, []).append(f"{ref}.{p}")
    src = {}
    for s in sources.split("; "):
        name, plus, *w = s.split()
        minus, kind = "GND", "V"
        if w[0] not in ("pulse", "sine", "pwl", "ac") and not NUM.match(w[0]):
            minus, kind, w = w[0], w[1], w[2:]
        d = {"kind": kind, "plus": f"net:{plus}", "minus": f"net:{minus}"}
        if NUM.match(w[0]):
            d["dc"], w = num(w[0], "A" if kind == "I" else "V"), w[1:]
        if w[:1] == ["ac"]:
            d["ac"], w = num(w[1]), w[2:]
        if w[:1] == ["pulse"]:
            d["pulse"] = {"initial": num(w[1]), "pulsed": num(w[2]), **dict(zip(("delay", "rise", "fall", "width", "period"), w[3:]))}
        elif w[:1] == ["sine"]:
            d["sine"] = {"offset": num(w[1]), "amplitude": num(w[2]), "frequency": w[3] + " Hz"}
        elif w[:1] == ["pwl"]:
            d["pwl"] = [[t, num(v)] for t, v in zip(w[1::2], w[2::2])]
        src[name] = d
    k, *a = analysis.split()
    an = {"type": k, **({"start": a[0], "stop": a[1], "points_per_decade": a[2]} if k == "ac" else {"stop": a[0], "max_step": a[1]} if k == "tran" else
                        {"source": a[0], "start": num(a[1]), "stop": num(a[2]), "step": num(a[3])} if k == "dc" else {})}
    out = []
    for i, r in enumerate(x for x in reqs.split("; ")):
        k, at, *w = r.split()
        q = {"v": lambda: {"kind": "sim.voltage"}, "at": lambda: {"kind": "sim.tran_value", "time": w[0]}, "in": lambda: {"kind": "sim.tran_bounds", "from": w[0], "to": w[1]},
             "gain": lambda: {"kind": "sim.ac_gain", "input": "VIN", "unit": "dB", "frequency": w[0]}, "i": lambda: {"kind": "sim.current", "through": at},
             "dc": lambda: {"kind": "sim.dc_sweep_bounds", "from": num(w[0]), "to": num(w[1])},
             "settle": lambda: {"kind": "sim.settling_time", "after": w[0], "until": w[1], "final": "end", "band": w[2], "max": w[3]}}[k]()
        if k != "i":
            q["at"] = f"net:{at}"
        if k == "settle":
            out.append({**q, "id": f"P{i}"})
            continue
        unit = {"gain": "dB", "i": "A"}.get(k, "V")
        lo, hi = (None if x == "-" else num(x, unit) for x in w[-2:])
        out.append({**q, "id": f"P{i}", **({"min": lo} if lo else {}), **({"max": hi} if hi else {})})
        out.append({**q, "id": f"F{i}", **({"max": lo} if lo else {"min": hi})})
    return Bench(path, parts, nets, models=models, scenarios={"s": {"ground": "J1.1", "sources": src, "analysis": an}}, requirements=out, files={"m.lib": LIB})


ORDINARY = [
    ("tuned", "J1 GND VCC IN OUT; R1 47k VCC B; R2 10k B GND; R3 1k E GND; C1 100n E GND; C2 100n IN B; Q1 npn C B E; L1 25.33uH VCC C; C3 1nF VCC C; C4 10n C OUT; R4 10k OUT GND",
     "VCC VCC 12; VIN IN 0 ac 1", "ac 100kHz 10MHz 200", "gain OUT 1MHz 20 60"),
    ("lcout", "J1 GND VCC IN OUT; U1 opa IN A VCC GND A; R1 10R A X; L1 10mH X OUT; C1 100n OUT GND; R2 100k OUT GND",
     "VCC VCC 5; VIN IN pulse 1 2 1ms 1us 1us 1", "tran 20ms 5us", "in OUT 0 20ms 0.5 4.9; at OUT 19ms 1.99 2.01"),
    ("integ", "J1 GND VCC IN OUT; U1 opa IN N VCC GND OUT; R1 1M OUT N; C1 10uF OUT N; R2 1M N GND",
     "VCC VCC 5; VIN IN 1", "op", "v OUT 1.9 2.1"),
    ("schmitt", "J1 GND VCC IN OUT; U1 cmp P IN VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN pwl 0 0 10ms 5 20ms 0", "tran 20ms 10us", "at OUT 1ms 4.5 -; at OUT 10ms - 0.5; in OUT 0 20ms 0 5"),
    ("schmitt_op", "J1 GND VCC IN OUT; U1 cmp P IN VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN 0.5", "op", "v OUT 4.5 -"),
    ("schmitt_dc", "J1 GND VCC IN OUT; U1 cmp P IN VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN 0.5", "dc VIN 0 5 0.1", "dc OUT 0 2 4.5 -"),
    ("comp", "J1 GND VCC IN OUT; U1 cmp IN REF VCC GND OUT; R3 10k VCC REF; R4 10k REF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN pwl 0 0 10ms 5 20ms 0", "tran 20ms 10us", "at OUT 1ms - 0.5; at OUT 10ms 4.5 -"),
    ("mirror", "J1 GND VCC OUT X; R1 4k7 VCC B; Q1 npn B B GND; Q2 npn OUT B GND; R2 1k VCC OUT; R3 10k X GND",
     "VCC VCC 5", "op", "v OUT 3.8 4.4; i R2 0.7m 1.2m"),
    ("diffpair", "J1 GND VCC IN OUT VEE; R1 10k VCC OUT; R4 10k VCC C2; Q1 npn C2 IN E; Q2 npn OUT GND E; R2 10k E VEE; R3 100k IN GND; C1 10n OUT GND",
     "VCC VCC 12; VEE VEE -12; VIN IN 0 ac 1", "ac 1Hz 1MHz 50", "gain OUT 100Hz 30 -"),
    ("zenreg", "J1 GND VIN OUT; R1 1k VIN Z; D1 z GND Z; Q1 npn VIN Z OUT; C1 10uF OUT GND; C2 100n Z GND; R2 1k OUT GND",
     "VIN VIN 12", "op", "v OUT 4.2 5"),
    ("ldo", "J1 GND VIN OUT REF; U1 opa REF FB VIN GND G; R1 1k G B; Q1 npn VIN B OUT; R2 10k OUT FB; R3 10k FB GND; C1 1uF OUT GND; C3 100n G FB; R5 220R OUT GND",
     "VIN VIN 5.5; VREF REF 1.25", "op", "v OUT 2.4 2.6"),
    ("gate", "J1 GND VCC IN OUT; R1 100R IN G; R2 10M G GND; Q1 nmos OUT G GND; R3 10k VCC OUT; R4 100M OUT SENSE; C1 1nF SENSE GND",
     "VCC VCC 5; VIN IN 0 pulse 0 5 1ms 100ns 100ns 2ms", "tran 5ms 2us", "at OUT 2ms - 0.2; at OUT 0.5ms 4.9 -"),
    ("peak", "J1 GND VCC IN OUT; U1 opa IN FB VCC GND A; D1 d A FB; C1 100n FB GND; R1 10M FB GND; U2 opa FB OUT VCC GND OUT",
     "VCC VCC 5; VIN IN sine 1.5 1 100", "tran 50ms 20us", "at OUT 50ms 2.3 2.6"),
    ("sallen", "J1 GND VCC IN OUT; R1 10k IN A; R2 10k A P; C1 220nF A OUT; C2 560pF P GND; U1 opa P OUT VCC GND OUT",
     "VCC VCC 5; VIN IN 2 ac 1", "ac 10Hz 100kHz 50", "gain OUT 50Hz -0.1 0.1"),
    ("howland", "J1 GND VCC IN OUT VEE; U1 opa P N VCC VEE A; R1 10k IN P; R2 10k P A; R3 10k GND N; R4 10k N A; R5 1k P GND; C1 1nF N A; R6 0R P OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1", "op", "v OUT 0.09 0.11"),
    ("pushpull", "J1 GND VCC IN OUT VEE; Q1 npn VCC BN OUT; Q2 pnp VEE BP OUT; D1 d BN IN; D2 d IN BP; R1 4k7 VCC BN; R2 4k7 BP VEE; R3 1k OUT GND",
     "VCC VCC 12; VEE VEE -12; VIN IN 1", "op", "v OUT 0.9 1.1"),
    ("tia", "J1 GND VCC IN OUT REF; U1 opa REF IN VCC GND OUT; R1 10M OUT IN; C1 10pF OUT IN; C2 47pF IN GND",
     "VCC VCC 5; VREF REF 0.5; ID GND IN I 100n", "op", "v OUT 1.4 1.6"),
    ("darl_relay", "J1 GND VCC IN OUT; R1 1k IN B; R2 10k B GND; Q1 npn OUT B GND; L1 100mH VCC M; R3 120R M OUT; D1 d OUT VCC",
     "VCC VCC 12; VIN IN pulse 5 0 5ms 1us 1us 10ms", "tran 14ms 2us", "in OUT 0 14ms -0.1 13.5"),
    ("rf100", "J1 GND VCC IN OUT; R1 10k VCC B; R2 3k3 B GND; C1 1nF B GND; Q1 npn C B E; R3 470R E GND; C2 1nF IN E; L1 100nH VCC C; C3 22pF VCC C; C4 1nF C OUT; R4 1k OUT GND",
     "VCC VCC 9; VIN IN 0 ac 1", "ac 10MHz 1000MHz 200", "gain OUT 100MHz 0 -"),
    ("latch", "J1 GND VCC SET Q RST; R1 1k VCC Q; R2 1k VCC QN; R3 10k QN B1; R4 10k Q B2; Q1 npn Q B1 GND; Q2 npn QN B2 GND; R5 10k SET B2; R6 10k RST B1",
     "VCC VCC 5; VSET SET 0 pulse 0 5 1ms 1us 1us 1ms; VRST RST pulse 5 0 0.1ms 1us 1us 1", "tran 5ms 2us", "at Q 4ms 3 -; at Q 0.5ms - 0.3"),
    ("thermo_10k", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 10k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 10.7m 10.75m"),
    ("thermo_47k", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 47k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 46.68m 46.87m"),
    ("thermo_100k", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 100k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 98.18m 98.57m"),
    ("thermo_200k", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 200k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 195.2m 196m"),
    ("thermo_499k", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 499k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 484.1m 486m"),
    ("thermo_1M", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 1M OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 964.4m 968.2m"),
    ("thermo_200k_cf", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 200k OUT N; R3 1k N GND; C2 1nF OUT N",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 195.2m 196m"),
    ("thermo_200k_10n", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 10n P GND; U1 opa P N VCC VEE OUT; R2 200k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 195.2m 196m"),
    ("thermo_200k_1u", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 1uF P GND; U1 opa P N VCC VEE OUT; R2 200k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 195.2m 196m"),
    ("thermo_200k_1k", "J1 GND VCC IN OUT VEE; R1 1k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 200k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m", "op", "v OUT 195.2m 196m"),
    ("micpre", "J1 GND VCC IN OUT VEE; R1 2k2 VCC IN2; C0 1uF IN IN2; C1 1uF IN2 P; R5 100k P GND; U1 opa P N VCC VEE M; R2 100k M N; R3 1k N X; C3 10uF X GND; U2 opa M N2 VCC VEE OUT; R6 9k1 OUT N2; R7 1k N2 GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 ac 1", "ac 10Hz 100kHz 50", "gain OUT 1kHz 58 61"),
    ("schmitt_pulse", "J1 GND VCC IN OUT; U1 cmp P IN VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN pulse 0 5 1ms 100ns 100ns 2ms", "tran 5ms 1us", "at OUT 0.9ms 4.5 -; at OUT 2ms - 0.5"),
    ("schmitt_slow", "J1 GND VCC IN OUT; U1 opa P IN VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN pulse 0 5 1ms 100ns 100ns 2ms", "tran 5ms 1us", "at OUT 0.9ms 4.5 -; at OUT 2ms - 0.5"),
    ("halfwave", "J1 GND VCC IN OUT VEE; U1 opa GND N VCC VEE A; R1 10k IN N; R2 10k N OUT; D1 d OUT A; D2 d A N; R3 100k OUT GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN sine 0 1 100", "tran 20ms 5us", "at OUT 2.5ms -1.05 -0.95"),
    ("fullbridge", "J1 GND ACP ACN OUT; D1 d ACP OUT; D2 d ACN OUT; D3 d GND ACP; D4 d GND ACN; C1 100uF OUT GND; R1 1k OUT GND; R2 10M ACN GND",
     "VAC ACP ACN V sine 0 12 50", "tran 100ms 20us", "in OUT 60ms 100ms 8 12"),
    ("rly_50mH", "J1 GND VCC IN OUT; R1 1k IN B; R2 10k B GND; Q1 npn OUT B GND; L1 50mH VCC M; R3 62R M OUT; D1 d OUT VCC",
     "VCC VCC 12; VIN IN pulse 5 0 5ms 1us 1us 10ms", "tran 14ms 2us", "in OUT 0 14ms -0.1 14"),
    ("rly_10mH", "J1 GND VCC IN OUT; R1 1k IN B; R2 10k B GND; Q1 npn OUT B GND; L1 10mH VCC M; R3 48R M OUT; D1 d OUT VCC",
     "VCC VCC 12; VIN IN pulse 5 0 5ms 1us 1us 10ms", "tran 14ms 2us", "in OUT 0 14ms -0.1 14"),
    ("rly_1mH", "J1 GND VCC IN OUT; R1 1k IN B; R2 10k B GND; Q1 npn OUT B GND; L1 1mH VCC M; R3 100R M OUT; D1 d OUT VCC",
     "VCC VCC 12; VIN IN pulse 5 0 5ms 1us 1us 10ms", "tran 14ms 2us", "in OUT 0 14ms -0.1 14"),
    ("rly_fet", "J1 GND VCC IN OUT; R1 1k IN B; R2 10k B GND; Q1 nmos OUT B GND; L1 100mH VCC M; R3 120R M OUT; D1 d OUT VCC",
     "VCC VCC 12; VIN IN pulse 5 0 5ms 1us 1us 10ms", "tran 14ms 2us", "in OUT 0 14ms -0.1 14"),
    ("buck", "J1 GND SW IN OUT; D1 d GND X; D2 d SW X; L1 100uH X OUT; C1 4.7uF OUT GND; R1 10R OUT GND; R2 10k IN GND; Q1 npn IN GND GND",
     "VSW SW pulse 0 12 0 50ns 50ns 4.95us 10us", "tran 0.3ms 100ns", "in OUT 0.25ms 0.3ms 4 6"),
    ("boost", "J1 GND VCC IN OUT; L1 47uH VCC SW; Q1 nmos SW G GND; R1 47R IN G; R2 10k G GND; D1 d SW OUT; C1 10uF OUT GND; R3 1k OUT GND",
     "VCC VCC 5; VIN IN pulse 0 5 10us 100ns 100ns 5us 10us", "tran 0.4ms 100ns", "at OUT 0.4ms 8 12"),
    ("pwmled", "J1 GND VCC IN OUT; R1 1k IN B; Q1 npn OUT B GND; R3 150R VCC A; D1 d A OUT",
     "VCC VCC 5; VIN IN pulse 0 5 1us 100ns 100ns 0.5ms 1ms", "tran 5ms 2us", "in OUT 0.1ms 0.4ms 0 0.3"),
    ("pump", "J1 GND CK IN OUT; C1 100n CK X; D1 d IN X; D2 d X OUT; C2 1uF OUT GND; R1 100k OUT GND; R2 10k IN GND; Q1 npn OUT GND GND",
     "VIN IN 5; VCK CK pulse 0 5 10us 100ns 100ns 5us 10us", "tran 1ms 100ns", "in OUT 0.8ms 1ms 7 10"),
    ("lvlshift", "J1 GND V3 V5 LV HV; R1 10k V3 LV; R2 10k V5 HV; Q1 nmos HV V3 LV; C1 50p HV GND",
     "V3 V3 3.3; V5 V5 5; VLV LV pulse 3.3 0 10us 10ns 10ns 20us", "tran 60us 20ns", "at HV 25us - 0.3; at HV 5us 4.8 -"),
    ("hiside", "J1 GND VCC IN OUT; R1 10k IN B; Q1 pnp OUT B VCC; R2 10k B VCC; R3 100R OUT GND; C1 10uF OUT GND",
     "VCC VCC 5; VIN IN pulse 5 0 1ms 100ns 100ns 5ms", "tran 20ms 10us", "at OUT 5ms 2 -"),
    ("resetrc", "J1 GND VCC IN OUT; R1 10k VCC OUT; C1 100n OUT GND; D1 d OUT VCC; Q1 npn OUT B GND; R2 10k IN B; R3 100k B GND",
     "VCC VCC pwl 0 0 1ms 5; VIN IN 0", "tran 10ms 10us", "at OUT 10ms 4.9 -"),
    ("ce_audio", "J1 GND VCC IN OUT; C1 1uF IN B; R1 47k VCC B; R2 10k B GND; Q1 npn C B E; R3 4k7 VCC C; R4 1k E GND; C2 47uF E GND; C3 1uF C OUT; R5 100k OUT GND",
     "VCC VCC 12; VIN IN 0 ac 1", "ac 10Hz 100kHz 50", "gain OUT 1kHz 35 50"),
    ("inv100", "J1 GND VCC IN OUT VEE; R1 1k IN N; R2 100k N OUT; U1 opa GND N VCC VEE OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -110m -90m"),
    ("inv100_filter", "J1 GND VCC IN OUT VEE; R1 1k IN A; C1 100n A GND; R3 1k A N; R2 100k N OUT; U1 opa GND N VCC VEE OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -60m -40m"),
    ("shunt50", "J1 GND VCC LOADM OUT; R1 0R1 LOADM GND; R2 1k LOADM P; C1 10n P GND; U1 opa P N VCC GND OUT; R3 49k9 OUT N; R4 1k N GND",
     "VCC VCC 5; IL LOADM GND I 0.5", "op", "v OUT 2.4 2.7"),
    ("thermo_tran", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 100k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 pulse 0 10m 1ms 1us 1us 1", "tran 20ms 10us", "settle OUT 1ms 20ms 1% 6ms"),
    ("thermo_dc", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE OUT; R2 100k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0", "dc VIN -20m 20m 1m", "dc OUT -20m 20m -2.1 2.1"),
    ("diffpair_filter", "J1 GND VCC IN OUT VEE; R1 10k VCC OUT; R4 10k VCC C2; Q1 npn C2 B1 E; Q2 npn OUT GND E; R2 10k E VEE; R3 1k IN B1; C1 100n B1 GND",
     "VCC VCC 12; VEE VEE -12; VIN IN 0 ac 1", "ac 1Hz 1MHz 50", "gain OUT 100Hz 30 -"),
    ("two_x20", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE M; R2 19k1 M N; R3 1k N GND; U2 opa M N2 VCC VEE OUT; R4 19k1 OUT N2; R5 1k N2 GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT 390m 415m"),
    ("fet_1e-18_0", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led A OUT; R2 1k IN G; Q1 nmos OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 0", "op", "i D1 - 0.1m; v G -0.1 5"),
    ("fet_1e-18_3.3", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led A OUT; R2 1k IN G; Q1 nmos OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 3.3", "op", "i D1 1m -; v G -0.1 5"),
    ("npn_1e-18_0", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led A OUT; R2 1k IN G; Q1 npn OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 0", "op", "i D1 - 0.1m; v G -0.1 5"),
    ("npn_1e-18_3.3", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led A OUT; R2 1k IN G; Q1 npn OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 3.3", "op", "i D1 1m -; v G -0.1 5"),
    ("fet_ltspice_0", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led2 A OUT; R2 1k IN G; Q1 nmos OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 0", "op", "i D1 - 0.1m; v G -0.1 5"),
    ("fet_ltspice_3.3", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led2 A OUT; R2 1k IN G; Q1 nmos OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 3.3", "op", "i D1 1m -; v G -0.1 5"),
    ("npn_ltspice_0", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led2 A OUT; R2 1k IN G; Q1 npn OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 0", "op", "i D1 - 0.1m; v G -0.1 5"),
    ("npn_ltspice_3.3", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led2 A OUT; R2 1k IN G; Q1 npn OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 3.3", "op", "i D1 1m -; v G -0.1 5"),
    ("fet_tran", "J1 GND VCC IN OUT; R1 330R VCC A; D1 led2 A OUT; R2 1k IN G; Q1 nmos OUT G GND; R3 100k G GND",
     "VCC VCC 3.3; VIN IN 0 pulse 0 3.3 1ms 1us 1us 5ms", "tran 10ms 5us", "at OUT 5ms - 0.2"),
    # a second set, written before it was run
    ("ni11", "J1 GND VCC IN OUT VEE; U1 opa IN N VCC VEE OUT; R1 10k OUT N; R2 1k N GND; C1 22n OUT N",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 ac 1", "ac 1Hz 100kHz 50", "gain OUT 10Hz 20.7 20.9"),
    ("sum", "J1 GND VCC A B OUT VEE; U1 opa GND N VCC VEE OUT; R1 10k A N; R2 10k B N; R3 10k OUT N",
     "VCC VCC 2.5; VEE VEE -2.5; VA A 0.2; VB B 0.3", "op", "v OUT -0.505 -0.495"),
    ("diffamp", "J1 GND VCC A B OUT VEE; U1 opa P N VCC VEE OUT; R1 10k A N; R2 10k OUT N; R3 10k B P; R4 10k P GND",
     "VCC VCC 2.5; VEE VEE -2.5; VA A 0.3; VB B 0.8", "op", "v OUT 0.495 0.505"),
    ("leaky_int", "J1 GND VCC IN OUT VEE; U1 opa GND N VCC VEE OUT; R1 10k IN N; C1 100n OUT N; R2 100k OUT N",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 pulse 0 100m 1ms 1us 1us 1", "tran 30ms 10us", "at OUT 11ms -0.64 -0.625"),
    ("follower", "J1 GND VCC IN OUT; Q1 npn VCC IN OUT; R1 1k OUT GND",
     "VCC VCC 12; VIN IN 5", "op", "v OUT 4.2 4.4"),
    ("switch", "J1 GND VCC IN OUT; Q1 npn OUT B GND; R1 1k VCC OUT; R2 10k IN B; R3 100k B GND",
     "VCC VCC 5; VIN IN 5", "op", "v OUT 0 0.2"),
    ("darlington", "J1 GND VCC IN OUT; Q1 npn VCC IN E; Q2 npn VCC E OUT; R1 1k OUT GND",
     "VCC VCC 12; VIN IN 5", "op", "v OUT 3.5 3.9"),
    ("limiter", "J1 GND VCC; D1 led VCC C; Q1 npn C B E; Q2 npn B E GND; R1 10k VCC B; R2 62R E GND",
     "VCC VCC 5", "op", "i D1 9m 12m"),
    ("clamp", "J1 GND IN OUT; R1 470R IN OUT; D1 z GND OUT; R2 100k OUT GND; Q1 npn OUT B GND; R3 10k B GND",
     "VIN IN 12", "op", "v OUT 5 5.3"),
    ("diode_or", "J1 GND A B OUT; D1 s A OUT; D2 s B OUT; R1 1k OUT GND; Q1 npn OUT GND GND",
     "VA A 5; VB B 3.3", "op", "v OUT 4.6 4.9"),
    ("hs_switch", "J1 GND VCC IN OUT; Q1 pnp OUT B VCC; R1 10k B VCC; R2 4k7 B C; Q2 npn C D GND; R3 10k IN D; R4 1k OUT GND",
     "VCC VCC 5; VIN IN 0 pulse 0 3.3 1ms 1us 1us 2ms", "tran 6ms 5us", "at OUT 2.5ms 4.8 5; at OUT 0.9ms -0.1 0.1; at OUT 5.5ms -0.1 0.1"),
    ("degen", "J1 GND VCC IN OUT; C1 1uF IN B; R1 47k VCC B; R2 10k B GND; Q1 npn C B E; R3 4k7 VCC C; R4 1k E GND; C2 1uF C OUT; R5 1M OUT GND",
     "VCC VCC 12; VIN IN 0 ac 1", "ac 10Hz 100kHz 50", "gain OUT 1kHz 12.5 13.7"),
    ("butter", "J1 GND VCC IN OUT VEE; R1 10k IN A; R2 10k A P; C1 20n A OUT; C2 10n P GND; U1 opa P OUT VCC VEE OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 ac 1", "ac 10Hz 100kHz 100", "gain OUT 10kHz -39 -36.5; gain OUT 10Hz -0.05 0.05"),
    ("hp_buffer", "J1 GND VCC IN OUT VEE; C1 100n IN P; R1 10k P GND; U1 opa P OUT VCC VEE OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0 ac 1", "ac 1Hz 100kHz 50", "gain OUT 159.155Hz -3.1 -2.9"),
    ("schmitt_rc", "J1 GND VCC IN OUT; R6 10k IN T; C1 100n T GND; U1 cmp P T VCC GND OUT; R1 10k VREF P; R2 100k OUT P; R3 10k VCC VREF; R4 10k VREF GND; R5 10k OUT GND",
     "VCC VCC 5; VIN IN pulse 0 5 1ms 1us 1us 1", "tran 8ms 5us", "at OUT 1.6ms 4.5 5; at OUT 2ms 0 0.2"),
    ("doubler", "J1 GND IN OUT; C1 1uF IN X; D1 d GND X; D2 d X OUT; C2 1uF OUT GND; R1 100k OUT GND; Q1 npn OUT GND GND",
     "VIN IN sine 0 5 1000", "tran 60ms 10us", "in OUT 40ms 50ms 8 9.3"),
    ("boosted", "J1 GND VCC IN OUT VEE; U1 opa IN OUT VCC VEE B; Q1 npn VCC B OUT; Q2 pnp VEE B OUT; R1 10k B OUT; R2 1k OUT GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1", "op", "v OUT 0.99 1.01"),
    ("zen_ldo", "J1 GND VIN OUT; R1 1k VIN Z; D1 z GND Z; U1 opa Z FB VIN GND G; Q1 npn VIN G OUT; R2 10k OUT FB; C1 10n G FB; C2 1uF OUT GND; R3 1k OUT GND",
     "VIN VIN 12", "op", "v OUT 5 5.3"),
    ("solenoid", "J1 GND VCC IN OUT; R1 100R IN G; R2 100k G GND; Q1 nmos OUT G GND; L1 10mH VCC M; R3 100R M OUT; D1 s OUT VCC",
     "VCC VCC 12; VIN IN 0 pulse 0 5 1ms 1us 1us 3ms", "tran 8ms 5us", "in OUT 0 8ms -0.1 13; at OUT 3.9ms 0 1"),
    ("inamp", "J1 GND VCC A B OUT VEE; U1 opa A X VCC VEE P; U2 opa B Y VCC VEE Q; R1 10k P X; R2 1k X Y; R3 10k Q Y; R4 10k P N3; R5 10k OUT N3; R6 10k Q P3; R7 10k P3 GND; U3 opa P3 N3 VCC VEE OUT",
     "VCC VCC 2.5; VEE VEE -2.5; VA A 0.1; VB B 0.11", "op", "v OUT 0.205 0.215"),
]
UNSTABLE = [
    ("rcosc", "J1 GND VCC IN OUT; U1 cmp P N VCC GND OUT; R1 100k VCC P; R2 100k P GND; R3 100k OUT P; R4 10k OUT N; C1 10nF N GND; R5 10k IN GND",
     "VCC VCC 5", "op", "v OUT 0 5"),
    ("ldo_pnp", "J1 GND VIN OUT REF; U1 opa FB REF VIN GND G; R1 2k2 G B; Q1 pnp OUT B VIN; R6 10k B VIN; R2 10k OUT FB; R3 10k FB GND; C1 10uF OUT X; R7 1R X GND; C3 1nF OUT FB; C4 100n G FB; R5 330R OUT GND",
     "VIN VIN 4.5; VREF REF 1.25", "op", "v OUT 2.4 2.6"),
    ("swapped101", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa N P VCC VEE OUT; R2 100k OUT N; R3 1k N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("swapped_follower", "J1 GND VCC IN OUT VEE; U1 opa OUT IN VCC VEE OUT; R1 10k OUT GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("wien", "J1 GND VCC IN OUT VEE; R1 10k OUT X; C1 10n X P; R2 10k P GND; C2 10n P GND; U1 opa P N VCC VEE OUT; R3 22k OUT N; R4 10k N GND; R5 1M IN GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("pshift", "J1 GND VCC IN OUT; C1 10n C X1; R1 10k X1 GND; C2 10n X1 X2; R2 10k X2 GND; C3 10n X2 B; R3 100k VCC B; R4 18k B GND; Q1 npn C B E; R5 4k7 VCC C; R6 1k E GND; C4 47uF E GND; C5 100n C OUT; R7 1M OUT GND; R8 1M IN GND",
     "VCC VCC 12; VIN IN 0", "op", "v C 1 11"),
    ("colpitts", "J1 GND VCC IN OUT; R1 22k VCC B; R2 10k B GND; C3 100n B GND; Q1 npn C B E; R3 1k E GND; L1 10uH VCC C; C1 470p C E; C2 2n2 E GND; C4 10p C OUT; R4 100k OUT GND; R8 1M IN GND",
     "VCC VCC 9; VIN IN 0", "op", "v E 1 4"),
    ("capload", "J1 GND VCC IN OUT VEE; U1 opa IN N VCC VEE OUT; C1 1uF OUT GND; R1 10k OUT N; C2 10nF N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("second_swapped", "J1 GND VCC IN OUT VEE; R1 10k IN P; C1 100n P GND; U1 opa P N VCC VEE M; R2 100k M N; R3 1k N GND; U2 opa N2 M VCC VEE OUT; R4 10k OUT N2; R5 10k N2 GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("slowlatch", "J1 GND VCC IN OUT VEE; U1 opa P N VCC VEE OUT; R1 10k OUT N; R2 10k N GND; R3 1M OUT P; C1 10uF P GND; R4 1M5 P IN",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 1m ac 1", "op", "v OUT -2.4 2.4"),
    ("u_swapped", "J1 GND VCC IN OUT; U1 opa N P VCC GND OUT; R1 10k IN P; C1 10n P GND; R2 10k OUT N; R3 10k N GND",
     "VCC VCC 5; VIN IN 1", "op", "v OUT 1.9 2.1"),
    ("u_lag2", "J1 GND VCC IN OUT VEE; U1 opa IN N VCC VEE OUT; R1 10k OUT X; C1 10n X GND; R2 100k X N; C2 1n N GND",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0.5", "op", "v OUT 0.45 0.55"),
    ("u_bistable", "J1 GND VCC Q QN; R1 1k VCC Q; R2 1k VCC QN; R3 10k QN B1; R4 10k Q B2; Q1 npn Q B1 GND; Q2 npn QN B2 GND",
     "VCC VCC 5", "op", "v Q 0 5"),
    ("u_crossLC", "J1 GND VCC A B; L1 10uH VCC A; L2 10uH VCC B; C1 1nF A B; R1 4k7 A B; Q1 npn A BA E; Q2 npn B BB E; C2 1nF B BA; C3 1nF A BB; R2 10k BIAS BA; R3 10k BIAS BB; R4 10k VCC BIAS; R5 10k BIAS GND; R6 1k E GND",
     "VCC VCC 5", "op", "v E 0.5 3"),
    ("u_relax_op", "J1 GND VCC IN OUT; U1 opa P N VCC GND OUT; R1 100k VCC P; R2 100k P GND; R3 100k OUT P; R4 100k OUT N; C1 1uF N GND",
     "VCC VCC 5", "op", "v OUT 2 3"),
    ("u_integrators", "J1 GND VCC IN OUT VEE; U1 opa GND N VCC VEE M; R1 10k IN N; R2 10k OUT N; C1 100n M N; U2 opa GND N2 VCC VEE OUT; R3 10k M N2; C2 100n OUT N2",
     "VCC VCC 2.5; VEE VEE -2.5; VIN IN 0.5", "op", "v OUT -0.55 -0.45"),
    ("u_metastable", "J1 GND VCC IN OUT; U1 cmp P REF VCC GND OUT; R1 10k IN P; R2 100k OUT P; R3 10k VCC REF; R4 10k REF GND",
     "VCC VCC 5; VIN IN 2.5", "op", "v OUT 2.3 2.7"),
    ("u_ring", "J1 GND VCC A B C; R1 1k VCC A; R2 1k VCC B; R3 1k VCC C; R4 10k A BB; R5 10k B BC; R6 10k C BA; Q1 npn A BA GND; Q2 npn B BB GND; Q3 npn C BC GND; C1 100p A GND; C2 100p B GND; C3 100p C GND",
     "VCC VCC 5", "op", "v A 0.5 2"),
]


@needs_ngspice
@pytest.mark.parametrize("name,circuit,sources,analysis,reqs", ORDINARY, ids=[x[0] for x in ORDINARY])
def test_ordinary(tmp_path, name, circuit, sources, analysis, reqs):
    for rid, r in build(tmp_path, circuit, sources, analysis, reqs).run().items():
        assert r.verdict is (Verdict.PASS if rid[0] == "P" else Verdict.FAIL), f"{rid}: {r.reason}"


# outside the supported domain: the comparator's supply comes up from 0 V, below the range its model was made for, and what it does
# there decides the state it is in afterwards
POWER_UP = ("por", "J1 GND VCC IN OUT; R6 100k VCC T; C6 100n T GND; U1 cmp T REF VCC GND OUT; R3 10k VCC REF; R4 10k REF GND; R5 1M OUT T; R7 10k IN GND",
            "VCC VCC pwl 0 0 1ms 5", "tran 50ms 10us", "at OUT 3ms - 0.5; at OUT 40ms 4.5 -")


@needs_ngspice
def test_a_power_up_from_zero_is_outside_the_model(tmp_path):
    by = build(tmp_path, *POWER_UP[1:]).run()
    for rid, r in by.items():
        assert r.verdict is Verdict.INDETERMINATE and "outside its stated range" in r.reason and r.measurements, (rid, r.reason)
        assert r.evaluation["model"]["state"] == "not_established" and r.evaluation["limits"]["state"] in ("within", "violated")


@needs_ngspice
@pytest.mark.parametrize("name,circuit,sources,analysis,reqs", UNSTABLE, ids=[x[0] for x in UNSTABLE])
def test_unstable(tmp_path, name, circuit, sources, analysis, reqs):
    for r in build(tmp_path, circuit, sources, analysis, reqs).run().values():
        assert r.verdict is Verdict.INDETERMINATE and "is not stable" in r.reason, r.reason


# ---- what must not stop an ordinary design from being simulated

@pytest.mark.parametrize("text", [".model 2N3904 NPN(BF=300)", ".model 1N4148W D(Is=2.52n)", ".model 2N7002 VDMOS(Rg=3)", ".model 2SC1815-GR NPN(Is=6.734f)", ".subckt A a b\nd1 a b 1N4148\n.model 1N4148 D(is=1f)\n.ends A",
                                  ".subckt 2N2222A c b e\nq1 c b e 2N3904\n.ends 2N2222A\n.model 2N3904 NPN(bf=1)\n.subckt B c b e\nx1 c b e 2N2222A\n.ends"])
def test_part_numbers_are_names(text):
    read_model(text.encode())


@pytest.mark.parametrize("text", [".model 2E10 D(is=1f)", ".model 10k D(is=1f)", ".subckt A a b\nR1 a b 2N3904\n.ends\n.model 2N3904 NPN(BF=1)", ".subckt A a b\nR1 a b {2N3904}\n.ends\n.model 2N3904 NPN(BF=1)",
                                  ".subckt A a b\nR1 a b 4k7\n.ends", ".model Q NPN(Is=6.734F)", ".subckt A a b\nC1 a b 1M\n.ends"])
def test_numbers_are_still_numbers(text):
    with pytest.raises(ModelError):
        read_model(text.encode())


@needs_ngspice
def test_a_blank_field_on_every_symbol(tmp_path):
    f = {"fields": {"DNP": ""}}
    r = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "min": "2.4 V", "max": "2.6 V"}], {"J1": J(**f), "R1": R("10k", **f), "R2": R("10k", **f)}).one()
    assert r.verdict is Verdict.PASS and abs(value(r) - 2.5) < 1e-9 and any("DNP is empty on J1, R1, R2" in c for c in r.caveats)


def test_sheets_pass_their_attributes_on(tmp_path):
    sheet = '(sheet (exclude_from_sim {}) (dnp {}) (on_board {}) (uuid "{}") (property "Sheetname" "X"))'
    sym = '(symbol (exclude_from_sim no) (dnp no) (on_board yes) (property "Reference" "R?") (instances (project "p" {})))'
    at = '(path "/root/{}" (reference "{}") (unit 1))'.format
    (tmp_path / "a.kicad_sch").write_text("(kicad_sch " + sheet.format("yes", "no", "yes", "s1") + sheet.format("no", "yes", "yes", "s2") + sheet.format("no", "no", "yes", "s3") + ")")
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch " + sym.format(at("s1", "R101") + at("s2", "R201") + at("s3", "R301") + at("s1/x", "R401")) + ")")
    assert crosscheck.excluded_parts([str(tmp_path / "a.kicad_sch"), str(tmp_path / "b.kicad_sch")]) == {
        "R101": "excluded from simulation, with its sheet", "R201": "do not populate, with its sheet", "R401": "excluded from simulation, with its sheet"}


# ---- the second run

@needs_ngspice
def test_milder_settings_are_stated(tmp_path):
    row = next(x for x in ORDINARY if x[0] == "lvlshift")
    r = build(tmp_path, *row[1:]).run()["P0"]
    assert r.verdict is Verdict.PASS and any("milder" in c and "error estimate" in c for c in r.caveats)


@needs_ngspice
def test_without_evidence_of_growth_it_is_not_called_unstable(tmp_path, monkeypatch):
    from circuitique.verify.model import Status
    from circuitique.verify.spice import simulate as mod
    row = next(x for x in ORDINARY if x[0] == "shunt50")
    real = mod.run_text
    monkeypatch.setattr(mod, "run_batch", lambda *a: [])
    monkeypatch.setattr(mod, "run_text", lambda text, kind, *a: (None, Status.FAILED, "no convergence", 0.0) if kind == "tran" else real(text, kind, *a))
    b = build(tmp_path, *row[1:])
    for r in b.run().values():
        assert r.verdict is Verdict.INDETERMINATE and "could not be established" in r.reason and "not stable" not in r.reason
    assert not any(f.kind == "sim.unstable" for f in b.res.findings)


@needs_ngspice
def test_what_happens_later_does_not_concern_a_requirement(tmp_path):
    # inside the hysteresis (2.27 to 2.72 V) the sweep's state depends on where it came from
    row = next(x for x in ORDINARY if x[0] == "schmitt_dc")
    by = build(tmp_path, *row[1:4], "dc OUT 0 2 4.5 -; dc OUT 0 5 -0.1 5.1").run()
    assert by["P0"].verdict is Verdict.PASS and by["P1"].verdict is Verdict.INDETERMINATE and "not the only one" in by["P1"].reason
