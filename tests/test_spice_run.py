"""Raw files, guarded runs, model files, decks and the KiCad cross-check, including simulators that lie."""
import math
import os
import struct
import sys
import threading
import time

import pytest

from circuitique.model import LoadError
from circuitique.verify.model import Requirement, Status, Verdict
from circuitique.verify.spice import crosscheck
from circuitique.verify.spice.bindings import identity_problems, part_fields
from circuitique.verify.spice.deck import automatic, build_deck, netlist_flags
from circuitique.verify.spice.measure import Measured, Unmeasurable, decimate, judge, measure
from circuitique.verify.spice.models import ModelError, read_model
from circuitique.verify.spice.rawfile import RawError, read_raw
from circuitique.verify.spice.simulate import selftest, simulate
from test_spice_support import NGSPICE, OPAMP, Bench, C, J, L, R, ac, divider, needs_ngspice, op, rc, step

posix = pytest.mark.skipif(os.name != "posix", reason="needs executable scripts")


# ---- raw files

def raw(names=("v(n1)", "v(n2)"), rows=((1.0, 2.0),), plot="Operating Point", flags="real", points=None, nvars=None, extra=""):
    head = (f"Title: t\nDate: d\nPlotname: {plot}\nFlags: {flags}\nNo. Variables: {len(names) if nvars is None else nvars}\n"
            f"No. Points: {len(rows) if points is None else points}\n{extra}Variables:\n")
    head += "".join(f"\t{i}\t{n}\tvoltage\n" for i, n in enumerate(names)) + "Binary:\n"
    body = b""
    for row in rows:
        for x in row:
            body += struct.pack("<2d", x.real, x.imag) if flags == "complex" else struct.pack("<d", x)
    return head.encode() + body


def test_raw_good():
    p = read_raw(raw())
    assert p.name == "Operating Point" and p.data == {"v(n1)": [1.0], "v(n2)": [2.0]} and p.scale == []
    p = read_raw(raw(("frequency", "v(n1)"), ((1 + 1e-314j, 1 + 2j), (10 + 0j, 3j)), "AC Analysis", "complex"))
    assert p.scale == [1.0, 10.0] and p.data["v(n1)"] == [1 + 2j, 3j]
    assert read_raw(raw(("v(@r1[resistance])",), ((4.0,),))).data == {"@r1[resistance]": [4.0]}


@pytest.mark.parametrize("data", [
    b"", b"garbage", b"\x00" * 4096, b"Title: x\nBinary:\n", raw()[:-1], raw()[:-8], raw() + b"\0", raw() + raw(), raw(points=0), raw(points=2), raw(nvars=3),
    raw(nvars=1), raw(points="1e1"), raw(points=-1), raw(nvars=10 ** 8), raw(flags="real padded"), raw(rows=((float("nan"), 1.0),)),
    raw(rows=((float("inf"), 1.0),)), raw(rows=((1e99, 1.0),)), raw(rows=((1.0, -1e31),)), raw(("v(n1)", "V(N1)")), raw(extra="Plotname: x\n"),
    raw(extra="junk\n"), raw(("v(n1)",), ((complex(1, float("nan")),),), flags="complex"), raw().replace(b"Flags: real\n", b""),
    raw().replace(b"Binary:", b"Values:"), b"X" * 2_000_000 + raw(), raw().replace(b"\t1\t", b"\t7\t"),
])
def test_raw_bad(data):
    with pytest.raises(RawError):
        read_raw(data)


def test_every_truncation_of_a_raw_file_is_refused():
    good = raw(rows=((1.0, 2.0), (3.0, 4.0), (5.0, 6.0)))
    for n in range(len(good)):
        with pytest.raises(RawError):
            read_raw(good[:n])


# ---- simulators that lie

def deck_of(tmp_path, kind="op"):
    b = {"op": lambda: divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "max": "3 V"}]),
         "tran": lambda: rc(tmp_path, [{"kind": "sim.tran_value", "at": "J1.2", "time": "0.5 ms", "max": "3 V"}], step(max_step="10 us")),
         "ac": lambda: rc(tmp_path, [{"kind": "sim.ac_gain", "at": "J1.2", "input": "VIN", "frequency": "1 kHz", "unit": "dB", "max": "3 dB"}], ac())}[kind]()
    return build_deck(b.design, b.project, {"op": "op", "tran": "tr", "ac": "ac"}[kind])


def fake(tmp_path, code):
    """A 'simulator' written in Python. In it, ``D`` is the deck text and ``out(bytes)`` writes the raw file."""
    p = tmp_path / "fake-ngspice"
    p.write_text(f"#!{sys.executable}\nimport sys, struct, time, math, os\nD = open(sys.argv[-1]).read()\n"
                 "def out(b):\n    open('out.raw', 'wb').write(b)\n"
                 "saved = [w for ln in D.splitlines() if ln.startswith('.save') for w in ln.split()[1:]]\n"
                 "def mk(names, rows, plot='Operating Point', flags='real', points=None):\n"
                 "    h = f'Title: t\\nPlotname: {plot}\\nFlags: {flags}\\nNo. Variables: {len(names)}\\nNo. Points: {len(rows) if points is None else points}\\nVariables:\\n'\n"
                 "    h += ''.join(f'\\t{i}\\t{n}\\tx\\n' for i, n in enumerate(names)) + 'Binary:\\n'\n"
                 "    return h.encode() + b''.join(struct.pack('<d', x) for r in rows for x in r)\n" + code + "\n")
    p.chmod(0o755)
    return str(p)


@posix
@pytest.mark.parametrize("code,status", [
    ("pass", Status.MALFORMED), ("sys.exit(0)", Status.MALFORMED), ("print('all good')", Status.MALFORMED), ("sys.exit(1)", Status.FAILED),
    ("os.kill(os.getpid(), 11)", Status.FAILED), ("out(b'')", Status.MALFORMED), ("out(os.urandom(50000))", Status.MALFORMED),
    ("out(mk(saved, [[1.0]*len(saved)]))", Status.FAILED),                           # echo says R = 1
    ("out(mk(saved, [[float('nan')]*len(saved)]))", Status.MALFORMED), ("out(mk(saved, [[1e99]*len(saved)]))", Status.MALFORMED),
    ("out(mk(saved[:-1], [[1.0]*(len(saved)-1)]))", Status.MALFORMED), ("out(mk(saved, [[1.0]*len(saved)]*2))", Status.MALFORMED),
    ("out(mk(saved, [[1.0]*len(saved)], 'DC transfer characteristic'))", Status.MALFORMED),
    ("out(mk(saved, [[1.0]*len(saved)], points=0))", Status.MALFORMED), ("out(mk(saved, [[1.0]*len(saved)])[:-5])", Status.MALFORMED),
    ("out(mk(saved, [[1.0]*len(saved)])); print('Warning: singular matrix:  check node n1')", Status.FAILED),
    ("out(mk(saved, [[1.0]*len(saved)])); sys.stderr.write('Error: unknown thing')", Status.FAILED),
    ("out(mk(saved, [[1.0]*len(saved)])); sys.exit(3)", Status.FAILED), ("out(b'x'*(300<<20))", Status.MALFORMED),
    ("[sys.stdout.write('y'*(1<<20)) for _ in range(200)]", Status.FAILED),
])
def test_fake_simulator_is_never_completed(tmp_path, code, status):
    s = simulate(deck_of(tmp_path), fake(tmp_path, code), workdir=str(tmp_path), timeout=20)
    assert s.status in (status, Status.FAILED, Status.MALFORMED) and s.status is not Status.COMPLETED and s.plot is None and s.message


@posix
def test_hanging_simulator_times_out_and_can_be_cancelled(tmp_path):
    exe = fake(tmp_path, "time.sleep(60)")
    t = time.monotonic()
    assert simulate(deck_of(tmp_path), exe, workdir=str(tmp_path), timeout=0.5).status is Status.TIMEOUT
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    assert simulate(deck_of(tmp_path), exe, workdir=str(tmp_path), timeout=30, cancel=ev).status is Status.CANCELLED
    assert time.monotonic() - t < 10


TRAN = ("ok = {}\nimport re\n"
        "vals = {m.group(1): float(m.group(2)) for m in re.finditer(r'(?m)^([rcl]\\d+) \\S+ \\S+ (\\S+)', D)}\n"
        "vals.update({m.group(1): float(m.group(2)) for m in re.finditer(r'(?m)^([vi]\\d+) \\S+ \\S+ DC (\\S+)', D)})\n"
        "def v(n): return vals[re.match(r'@(\\w+)\\[', n).group(1)] if n.startswith('@') else 0.5\n"
        "if '\\n.op\\n' in D:\n    out(mk(saved, [[v(n) for n in saved]])); sys.exit(0)\n"
        "t = re.search(r'\\.tran (\\S+) (\\S+)', D); h, T = float(t.group(1)), float(t.group(2)); N = round(T/h)\n"
        "S = {times}\nout(mk(['time'] + saved, [[x] + [0.5]*len(saved) for x in S], 'Transient Analysis'))\n")


@posix
@pytest.mark.parametrize("times,ok", [("[k*h for k in range(N+1)]", True), ("[k*h for k in range(N//2)]", False), ("[k*h for k in range(1, N+1)]", False),
                                      ("[0.0, T]", False), ("[k*h for k in range(N, -1, -1)]", False), ("[k*h for k in range(N)] + [T, T]", False),
                                      ("[k*h for k in range(0, N+1, 2)]", False)])
def test_transient_time_axis_is_checked(tmp_path, times, ok):
    s = simulate(deck_of(tmp_path, "tran"), fake(tmp_path, TRAN.replace("{times}", times).replace("ok = {}\n", "")), workdir=str(tmp_path), timeout=20)
    assert (s.status is Status.COMPLETED) is ok, s.message


@posix
@pytest.mark.parametrize("code", ["pass", "out(mk(saved, [[1.0]*len(saved)]))", "out(mk(saved, [[10.0, 2.5]]))"])
def test_selftest_rejects_a_simulator_that_answers_everything(tmp_path, code):
    assert selftest(fake(tmp_path, code), str(tmp_path))[0] is not Status.COMPLETED


def test_missing_program(tmp_path):
    assert simulate(deck_of(tmp_path), str(tmp_path / "nope"), workdir=str(tmp_path)).status is Status.UNAVAILABLE


@needs_ngspice
def test_startup_file_is_not_executed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".spiceinit").write_text(f"shell touch {tmp_path}/pwned\n")
    monkeypatch.setenv("HOME", str(home))
    assert simulate(deck_of(tmp_path), NGSPICE, workdir=str(tmp_path)).status is Status.COMPLETED
    assert not (tmp_path / "pwned").exists()


@needs_ngspice
@pytest.mark.parametrize("kind", ["op", "tran", "ac"])
def test_real_runs_are_repeatable(tmp_path, kind):
    d = deck_of(tmp_path, kind)
    a, b = (simulate(d, NGSPICE, workdir=str(tmp_path)) for _ in range(2))
    assert a.status is Status.COMPLETED and a.plot == b.plot and a.coarse == b.coarse


@needs_ngspice
@pytest.mark.parametrize("old,new", [("r1 ", "* r1 "), ("10000.0", "1M"), ("10000.0", "4k7"), ("10000.0", "10k 5k"), ("10000.0", "")])
def test_echo_run_catches_a_misread_card(tmp_path, old, new):
    d = deck_of(tmp_path)
    e = next(x for x in d.elements if x.letter == "R")
    e.card = e.card.replace(old, new)
    assert simulate(d, NGSPICE, workdir=str(tmp_path)).status is not Status.COMPLETED


# ---- deck

def auto(tmp_path, entry, pins=("1", "2"), uri=None):
    b = Bench(tmp_path, {"X1": entry}, {f"N{i}": [f"X1.{p}"] for i, p in enumerate(pins)}, **({"uri": uri} if uri else {}))
    return automatic(b.design, "X1")[:2]


@pytest.mark.parametrize("entry,want", [
    (R("10k"), ("R", 1e4)), (R("4k7"), ("R", 4700.0)), (R("0R"), ("R", 0.0)), (R("1M"), ("R", 1e6)), (R("100m"), ("R", 0.1)), (R("2R2"), ("R", 2.2)),
    (C("10nF"), ("C", 1e-8)), (C("4u7"), ("C", 4.7e-6)), (C("100n"), ("C", 1e-7)), (("Device", "C_Polarized", "22uF"), ("C", 2.2e-5)),
    (L("10uH"), ("L", 1e-5)), (L("10u"), ("L", 1e-5)),
    (R("10nF"), None), (R("100n"), None), (R(""), None), (R("DNP"), None), (R("10k 1%"), None), (R("10k,"), None), (R("1e999"), None), (R("-10k"), None),
    (C("10k"), None), (C("10"), None), (C("1"), None), (C("4k7"), None), (C("0"), None), (C("10uH"), None), (L("10"), None), (L("0H"), None), (L("10nF"), None),
    (("Device", "D", "10k"), None), (("device", "R", "10k"), None), (("MyLib", "R", "10k"), None), (("Device", "R_Pack04", "10k"), None), (("Device", "Thermistor", "10k"), None),
    (("Device", "FerriteBead", "600R"), None),
])
def test_automatic_needs_positive_evidence(tmp_path, entry, want):
    got = auto(tmp_path, entry)
    assert got == (want or (None, None))


@pytest.mark.parametrize("kw", [{"pins": ("1", "2", "3")}, {"pins": ("1",)}, {"pins": ("1", "3")}, {"uri": "/opt/mine/Device.kicad_sym"}, {"uri": "${KIPRJMOD}/Device.kicad_sym"}])
def test_automatic_needs_two_pins_and_the_stock_library(tmp_path, kw):
    assert auto(tmp_path, R("10k"), **kw) == (None, None)


def test_no_design_text_reaches_the_deck(tmp_path):
    evil = "X\n.control\nshell touch pwned"
    b = Bench(tmp_path, {"J1": J(), "R; shell": R("10k"), "R$2": R("10k")},
              {"a b\\n.include x": ["J1.1", "R; shell.1"], "0": ["R; shell.2", "R$2.1", "J1.2"], "n1": ["R$2.2", "J1.3"]}, scenarios=op())
    d = build_deck(b.design, b.project, "op")
    text = d.render() + d.render(fine=True) + d.render(echo=True)
    assert d.simulatable and "shell" not in text and "include" not in text and evil not in text
    assert all(ord(c) < 128 for c in text) and d.nodes["n1"] == "0" and d.nodes["0"] != "0"


def test_netlist_names_do_not_merge_nets(tmp_path):
    # '/A' and 'A' are different nets in KiCad
    # (the reader refuses such a netlist; the deck must not rely on that)
    b = Bench(tmp_path, {"J1": J(), "R1": R("1k")}, {"/A": ["J1.1", "R1.1"], "B": ["J1.2", "R1.2"], "GND": ["J1.3"]}, scenarios=op())
    design = b.design
    design.pins = {k: "A" if v == "B" else v for k, v in design.pins.items()}
    d = build_deck(design, b.project, "op")
    assert d.nodes["/A"] != d.nodes["A"]
    from circuitique.verify.spice.deck import AnchorError
    assert d.node("net:/A") == d.nodes["/A"]
    with pytest.raises(AnchorError):
        d.node("net://A")


def test_dnp_is_read_from_the_netlist_file(tmp_path):
    b = Bench(tmp_path, {"R1": R("1k", dnp=True), "R2": R("1k")}, {"A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]})
    assert netlist_flags(b.project) == ({"R1"}, [])


@needs_ngspice
def test_overrides_and_purity(tmp_path):
    b = divider(tmp_path, [{"kind": "sim.voltage", "at": "J1.2", "max": "3 V"}])
    before = b.design
    req = b.project.intent.requirements[0]
    for r1 in (5e3, 1e4, 2e4):
        d = build_deck(b.design, b.project, "op", {"R1": r1})
        s = simulate(d, NGSPICE, workdir=str(tmp_path))
        assert abs(measure(req, s).high - 5 * 1e4 / (1e4 + r1)) < 1e-9
    assert b.design == before
    for bad in ({"R9": 1.0}, {"J1": 1.0}, {"R1": float("nan")}, {"R1": -1.0}, {"R1": float("inf")}):
        assert not build_deck(b.design, b.project, "op", bad).simulatable


def test_fields_and_identity(tmp_path):
    b = Bench(tmp_path, {"R1": R("10k", fields={"MPN": "A:1 b", "Voltage": "25V"})}, {"A": ["R1.1"], "B": ["R1.2"]})
    p = b.design.parts["R1"]
    assert part_fields(p) == {"MPN": {"A:1 b"}, "Voltage": {"25V"}}
    assert identity_problems({"expect_field": {"MPN": "A:1 b"}, "expect_value": "10000"}, p) == []
    assert identity_problems({"expect_field": {"MPN": "A:1"}}, p) and identity_problems({"expect_value": "10 k1"}, p)
    assert identity_problems({"expect_symbol": "Device:R"}, p) == [] and identity_problems({"expect_symbol": "Device:C*"}, p)


# ---- model files

def test_model_accepts_the_generic_forms():
    f = read_model(OPAMP.encode())
    assert set(f.subckts) == {"ideal_amp", "vcvs"} and f.models == {"dtest": "D"}
    g = f.port_groups("IDEAL_AMP")
    assert g[0] == g[1] and g[2] == g[3] and g[0] != g[2]


SUB = ".subckt A a b\n{}\nR9 a b 1k\n.ends\n"


@pytest.mark.parametrize("line", ["R1 a b 10k", "R1 a b {1k*2}", "C1 a b 1e-12", "L1 a b 10u", "V1 a x 0\nR1 x b 1", "I1 a b DC 1m", "E1 x b a b 10\nR1 x b 1meg",
                                  "G1 a b value={v(a,b)*1m}", "B1 a b I=v(a)>1 ? 1m : 0", "D1 a b dd\n.model dd D(is=1e-14)", "+ ", "S1 a b a b sm\n.model sm SW(vt=0.5 vh=0)",
                                  "M1 a a b b mm\n.model mm NMOS(vto=1)", "Q1 a a b qq\n.model qq NPN(bf=100)", "R1 a b 1k ; note", "R1 a b 1k $ note", "* comment é"])
def test_model_accepts(line):
    read_model(SUB.format(line).encode())


@pytest.mark.parametrize("line", [
    "R1 a b", "R1 a b 1M", "R1 a b 4k7", "R1 a b 2R2", "R1 a b 10k 5k", "R1 a b 10x", "R1 a b 4,7k", "C1 a b 1F", "R1 a b 1kohm", "R1 a b -1k", "R1 a b 0",
    "C1 a b -1u", "R1 a", "V1 a b", "V1 a b AC 1", "V1 a b PULSE(0 1 0 0 0 1 2)", "I1 a b", "E1 a b a b", "E1 a b POLY(1) a b 0 1", "A1 a b x", "N1 a b x", "U1 a b x",
    "T1 a b a b z0=50", "X1 a b nope", "X1 a A", "D1 a b", "D1 a b nomodel", "D1 a dd\n.model dd D(is=1e-14)", "D1 a b dd\n.model dd NPN(bf=1)", "? x", "1R a b 1k",
    "foo bar baz", ".modell dd D(is=1)", ".model dd D(is=1e-14", ".model dd D(is 1e-14)", ".model dd XYZ(a=1)", ".options reltol=1", ".ic v(a)=1", ".nodeset v(a)=1",
    ".global a", ".temp 50", ".tran 1 1", ".save all", ".measure tran x", ".if (1)", ".func f(x) {x}", ".include \"x\"", ".lib a", ".control", ".endc", ".end", ".step x",
    "B1 a b V=v(a", "B1 a b V=v(a))", "B1 a b V=system('id')", "R1 a b `id`", "R1 a b {agauss(1k,1,1)}", "R1 a b 1k // x", "R1 a b \"1k\"", "R1 a b 1k\\", "F1 a b vx 1",
    "K1 l1 l2 0.9", "R9 a b 2k", ".subckt B a b", ".ends A extra", "R1 a b 1k\x0bR2 a b 2k", "R1 a b 1é", "R1 a b 1k\x00", "V1 a b DC 1 DC 2", "R1 a b table_file",
    "X1 a b A", "E1 a b value={file(x)}", "B1 a b R=1k", "R1 a b r=1k", ".param file=3", "L1 a b 1u ic=1 2",
])
def test_model_refuses(line):
    with pytest.raises(ModelError):
        read_model(SUB.format(line).encode())


@pytest.mark.parametrize("data", [b"\xff\xfe", b".subckt A a b\nR1 a b 1\n", b".ends\n", b"R1 a b 1k\n", b".param x=1\n", b"+ R1\n", b".model d D(is=1)\n.model D D(is=2)\n",
                                  b".subckt A a a\nR1 a a 1\n.ends\n", b".subckt A a 0\nR1 a 0 1\n.ends\n", b".subckt A a b\nR1 a 0 1k\n.ends\n", b"* x\n" * 400_000,
                                  b".subckt A a b\nR1 a b 1\n.ends\n.subckt a a b\nR1 a b 1\n.ends\n", b".subckt A a b\nX1 a b B\n.ends\n.subckt B a b\nX1 a b A\n.ends\n"])
def test_model_file_structure_is_refused(data):
    with pytest.raises(ModelError):
        read_model(data)


@needs_ngspice
@pytest.mark.parametrize("line", ["R1 a b {1k*2}", "G1 a b value={v(a,b)*1m}", "D1 a b dd\n.model dd D(is=1e-14)", "S1 a b a b sm\n.model sm SW(vt=0.5 vh=0)",
                                  "Q1 a a b qq\n.model qq NPN(bf=100)", "M1 a a b b mm\n.model mm NMOS(vto=1)", "B1 a b I=v(a)>1 ? 1m : 0", "R1 a b 1k ; note"])
def test_accepted_forms_run(tmp_path, line):
    b = Bench(tmp_path, {"J1": J(), "U1": ("X", "Y", "Z")}, {"/IN": ["J1.1", "U1.1"], "GND": ["J1.3", "U1.2"]}, scenarios=op("0.6 V"),
              models={"J1": {"expect_value": "Conn", "open": True}, "U1": {"expect_value": "Z", "include": "m.lib", "subckt": "A", "pins": ["1", "2"], "source": "t",
                                                                         "roles": {"1": "passive", "2": "passive"}}},
              files={"m.lib": SUB.format(line)}, requirements=[{"kind": "sim.current", "through": "U1", "max": "1 A"}])
    r = b.one()
    assert r.verdict is Verdict.PASS, r.reason


@needs_ngspice
def test_same_name_in_two_model_files_is_refused(tmp_path):
    m = {f"U{i}": {"expect_value": "Z", "include": f"m{i}.lib", "subckt": "A", "pins": ["1", "2"], "source": "t"} for i in (1, 2)}
    b = Bench(tmp_path, {"J1": J(), "U1": ("X", "Y", "Z"), "U2": ("X", "Y", "Z")}, {"/IN": ["J1.1", "U1.1", "U2.1"], "GND": ["J1.3", "U1.2", "U2.2"]}, scenarios=op(),
              models={"J1": {"expect_value": "Conn", "open": True}, **m}, files={"m1.lib": SUB.format("R1 a b 1k"), "m2.lib": SUB.format("R1 a b 2k")},
              requirements=[{"kind": "sim.current", "through": "VIN", "max": "1 A"}])
    r = b.one()
    assert r.verdict is Verdict.NOT_VERIFIED and "defined in both" in r.reason


# ---- verdict rule and measurements on hand-made numbers

def M(v, d=0.0):
    return Measured(v, v, "V"), Measured(v + d, v + d, "V")


@pytest.mark.parametrize("v,d,lo,hi,want", [
    (1.0, 0, 0.5, None, Verdict.PASS), (1.0, 0, None, 0.5, Verdict.FAIL), (1.0, 0, 1.0, None, Verdict.INDETERMINATE), (1.0, 0.01, 0.97, None, Verdict.INDETERMINATE),
    (1.0, 0.01, 0.95, None, Verdict.PASS), (1.0, 0.01, 1.03, None, Verdict.INDETERMINATE), (1.0, 0.01, 1.05, None, Verdict.FAIL),
    (1.0, 0.0, 1.0, 0.5, Verdict.FAIL), (float("nan"), 0, 0.5, None, Verdict.INDETERMINATE), (float("inf"), 0, 0.5, None, Verdict.INDETERMINATE), (0.0, 0, 0.0, None, Verdict.INDETERMINATE),
])
def test_judge(v, d, lo, hi, want):
    assert judge(*M(v, d), lo, hi)[0] is want


def test_runs_that_disagree_on_a_decision_are_indeterminate():
    a, b = Measured(1, 1, "s", decided=Verdict.FAIL), Measured(1, 1, "s")
    assert judge(a, b, None, 2)[0] is Verdict.INDETERMINATE and judge(b, a, None, 2)[0] is Verdict.INDETERMINATE


def test_decimation_keeps_extremes():
    x = [i * 1.0 for i in range(100_000)]
    y = [math.sin(i / 50) for i in range(100_000)]
    y[77_777] = 9.0
    dx, (dy,) = decimate(x, [y])
    assert len(dx) <= 600 and max(dy) == 9.0 and min(dy) == min(y) and dx[0] == 0 and dx[-1] == x[-1] and dx == sorted(dx)


# ---- KiCad cross-check

SPICE = ".title KiCad schematic\nJ1 __J1\nR1 /IN /OUT 10k\nR2 /OUT GND 10k\nC1 /OUT GND 10n\n.end\n"


def cross(tmp_path, text, nets=None):
    b = Bench(tmp_path, {"J1": J(), "R1": R("10k"), "R2": R("10k"), "C1": C("10nF")},
              nets or {"/IN": ["J1.1", "R1.1"], "/OUT": ["R1.2", "R2.1", "C1.1"], "GND": ["R2.2", "C1.2"]})
    return crosscheck.compare(b.design, b.project, text)


def test_cross_agrees(tmp_path):
    assert cross(tmp_path, SPICE)[:2] == (3, [])
    assert cross(tmp_path, SPICE.replace("/OUT", "X").replace("GND", "0"))[:2] == (3, [])


@pytest.mark.parametrize("text", [SPICE.replace("10n", "100n"), SPICE.replace("R1 /IN /OUT 10k\n", ""), SPICE.replace("R2 /OUT GND", "R2 GND /OUT"),
                                  SPICE.replace("R1 /IN", "R1 GND"), SPICE.replace("10n", "10n ic=1"), SPICE.replace("C1 /OUT", "C1 /OTHER"), SPICE.replace(".end", ""),
                                  SPICE.replace("10n", "x"), SPICE.replace("C1 /OUT GND 10n", "C1 /OUT GND"), SPICE.replace(".end", "R7 a b 1k\n.end"), "", "R1\n"])
def test_cross_disagrees(tmp_path, text):
    try:
        assert cross(tmp_path, text)[1]
    except LoadError as e:
        assert ".end" not in text.lower() and "cut off" in str(e)       # half an export is a broken tool, not a difference


@pytest.mark.parametrize("s,v", [("10k", 1e4), ("1Meg", 1e6), ("10n", 1e-8), ("4.7u", 4.7e-6), ("0", 0.0), ("1e-6", 1e-6), ("1M", 1e-3), ("10x", None), ("k", None)])
def test_spice_numbers(s, v):
    got = crosscheck.spice_number(s)
    assert got is v if v is None else abs(got - v) <= 1e-12 * max(v, 1e-30)


@needs_ngspice
def test_cross_check_on_the_example(tmp_path):
    from pathlib import Path
    from circuitique.verify import kicad_cli
    from circuitique.verify.engines.base import Context
    from circuitique.verify.engines.ngspice import NgspiceEngine
    from circuitique.verify.project import Intent, Project
    from circuitique.netlist import load_netlist
    if not kicad_cli.find():
        pytest.skip("kicad-cli is not installed")
    ex = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
    (tmp_path / "w").mkdir()
    for net, want in ((ex / "opamp_buffer.net", Verdict.PASS), (tmp_path / "bad.net", Verdict.FAIL)):
        if want is Verdict.FAIL:
            net.write_text((ex / "opamp_buffer.net").read_text().replace('(value "10nF")', '(value "100nF")'))
        req = Requirement("X", "sim.deck_matches_kicad")
        p = Project("t", str(tmp_path), None, None, {"netlist": str(net), "schematic": str(ex / "opamp_buffer.kicad_sch")}, Intent(requirements=[req]))
        r = NgspiceEngine().run(Context(p, load_netlist(str(net)), workdir=str(tmp_path / "w")), [req]).results[0]
        assert r.verdict is want, r.reason


def test_unmeasurable_is_an_error_with_a_verdict():
    assert Unmeasurable("x").verdict is Verdict.INDETERMINATE
