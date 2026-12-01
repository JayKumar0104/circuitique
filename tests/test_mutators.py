"""Artifact-level mutation operators: what they change, what their witnesses accept, and what they must refuse."""
from decimal import Decimal
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

import pytest

from circuitique.model import LoadError
from circuitique.verify import kicad_cli, mutators
from circuitique.verify.mutators import (Facts, Invalid, Table, Unavailable, diff_fields, diff_pins, facts_from_xml, generate, ipc_records,
                                         line_diff, plain_number, scaled_value, tree_hashes, yaml_leaf_diff)
from circuitique.verify.project import load_project

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
needs_kicad = pytest.mark.skipif(kicad_cli.find() is None, reason="kicad-cli is not installed")
BOM = ('"Reference","Value","Footprint","Quantity","DNP","MPN"\n"C1","10nF","C_0603","1","","CAP-1"\n"C2,C4","100nF","C_0603","2","",""\n'
       '"R9","1k, 1%","R_0603","1","DNP","RES-9"\n')
POS = 'Ref,Val,Package,PosX,PosY,Rot,Side\n"C1","10nF","C_0603",20.000000,-20.000000,90.000000,top\n"C2","100nF","C_0603",32.000000,-20.000000,0.000000,bottom\n'
INTENT = """
circuitique_intent: 1
scenarios:
  nominal: {sources: {V1: {dc: 5 V, pin: J1.3}}}
requirements:
  - {id: S1, kind: structure.netlist}   # a comment
  - {id: V1, kind: sim.voltage, scenario: nominal, max: 2.6 V, min: 2.4 V, probe: U1.3}
  - {id: Z, kind: other.thing, min: 0}
models: {C1: {model: cap, expect_value: 10nF}}
"""


def build(d: Path, **artifacts) -> Path:
    for f in ("spec.yaml", "opamp_buffer.net", "opamp_buffer.kicad_pcb", "opamp_buffer.kicad_sch"):
        shutil.copy(EXAMPLE / f, d / f)
    (d / "bom.csv").write_text(BOM)
    (d / "pos.csv").write_text(POS)
    (d / "intent.yaml").write_text(INTENT)
    arts = {"spec": "spec.yaml", "netlist": "opamp_buffer.net", "board": "opamp_buffer.kicad_pcb", "schematic": "opamp_buffer.kicad_sch",
            "bom": "bom.csv", "placement": "pos.csv", **artifacts}
    (d / "project.yaml").write_text("circuitique_project: 1\nname: demo\nintent: intent.yaml\nartifacts:\n"
                                    + "".join(f"  {k}: {v}\n" for k, v in arts.items() if v))
    return d / "project.yaml"


def sub(d: Path) -> Path:
    (d / "p").mkdir()
    return d / "p"


@pytest.fixture
def no_kicad(monkeypatch):
    monkeypatch.setenv(kicad_cli.ENV_VAR, "/no/such/kicad-cli")


@pytest.fixture
def plan(tmp_path, no_kicad):
    (tmp_path / "p").mkdir()
    return generate(load_project(str(build(tmp_path / "p"))), workdir=str(tmp_path / "w"), cap=0)


def get(plan, mid):
    return next(m for m in plan.mutations if m.id == mid)


def fresh(plan, name="x"):
    return plan.bench.copy(os.path.join(plan.bench.workdir, name))


# ---- small pieces, with answers worked out by hand

@pytest.mark.parametrize("text, factor, want", [
    ("10k", "10", "100k"), ("10k", "1.2", "12k"), ("4k7", "10", "47k"), ("4.7k", "0.1", "0.47k"), ("100nF", "1.2", "120nF"), ("0R", "10", None),
    ("MCP6001", "10", None), ("2R2", "10", "22R"), ("1uF", "0.1", "0.1uF"),
])
def test_scaled_value(text, factor, want):
    assert scaled_value(text, Decimal(factor)) == want


@pytest.mark.parametrize("text, want", [("4k7", "4700"), ("4.7k", "4700"), ("10k", "10000"), ("100nF", "1e-7"), ("2R2", "2.2"), ("1uF", "1e-6"),
                                        ("0.1uF", "1e-7"), ("100.0nF", "1e-7"), ("1000k", "1000000"), ("47", "47"), ("10 kΩ", "10000")])
def test_plain_number(text, want):
    assert plain_number(text) == Decimal(want)


XML = b"""<export><components><comp ref="R1"><value>1k</value><footprint>L:R</footprint><fields><field name="Voltage">25V</field></fields>
<libsource lib="Device" part="R"/><property name="dnp"/></comp></components><nets><net name="/A"><node ref="R1" pin="1"/><node ref="R2" pin="1"/></net>
<net name="GND"><node ref="R1" pin="2"/></net></nets></export>"""


def test_facts_from_xml():
    f = facts_from_xml(XML)
    assert f.parts == {"R1": {"value": "1k", "footprint": "L:R", "field:Voltage": "25V", "property:dnp": "", "symbol": "Device:R"}}
    assert f.nets == {"/A": {("R1", "1"), ("R2", "1")}, "GND": {("R1", "2")}}
    g = Facts({"R1": {**f.parts["R1"], "value": "2k"}}, {"/B": f.nets["/A"], "GND": f.nets["GND"]})
    assert diff_fields(f, g) == [("R1", "value", "1k", "2k")]
    assert diff_pins(f, g) == []      # a new net name alone is not a change of connectivity
    h = Facts(f.parts, {"/A": frozenset({("R1", "1")}), "GND": frozenset({("R1", "2"), ("R2", "1")})})
    assert diff_pins(f, h) == [("R1", "1"), ("R1", "2"), ("R2", "1")]


def test_ipc_records_and_line_diff():
    line = b"327/INP             U1    -3          A01X+016875Y-019272X0522Y0236R000 S2      "
    assert ipc_records(b"P  UNITS CUST 0\n" + line) == {("U1", "3", "X+016875Y-019272"): "/INP"}
    assert line_diff(b"a\n b\nb\n", b"a\nb\nc\n") == (["b"], ["c"])


def test_yaml_leaf_diff_ignores_notation():
    a = b"a: {x: 1, y: [true, null]}\nb: 'q'\n"
    assert yaml_leaf_diff(a, b'{"a": {"x": "1", "y": [true, null]}, "b": "q"}') == []
    assert yaml_leaf_diff(a, b"a: {x: 2, y: [true, null]}\nb: q") == [(("a", "x"), "1", "2")]
    assert yaml_leaf_diff(a, b"a: {x: 1, y: [true, null]}") == [(("b",), "q", None)]


def test_table_rewrites_only_the_changed_line():
    t = Table(BOM.encode())
    assert t.data() == BOM.encode() and t.refs(2) == ["C2", "C4"] and t.row_of("C4") == 2
    t.set(3, t.qty, "7")
    assert t.data().decode() == BOM.replace('"1k, 1%","R_0603","1"', '"1k, 1%","R_0603","7"')
    p = Table(POS.encode())
    p.set(1, p.x, "21.5")
    assert p.data().decode() == POS.replace("20.000000,-20.000000,90", "21.5,-20.000000,90")
    semi = Table(b"Ref;Val\r\nR1;1,5\r\n")
    semi.set(1, 1, "a;b")
    assert semi.data() == b'Ref;Val\r\nR1;"a;b"\r\n'
    with pytest.raises(Invalid):
        Table(b'Ref,Val\n"R1","two\nlines"\n')


# ---- copies

def test_copy_has_the_files_and_only_the_copy_is_written(plan):
    c = fresh(plan)
    assert tree_hashes(c.root) == plan.bench.hashes and c.changed_roles() == []
    with pytest.raises(Invalid, match="outside"):
        c.write_file(str(Path(plan.bench.root) / "bom.csv"), b"x")
    with pytest.raises(Invalid, match="outside"):
        c.write_file(os.path.join(c.root, "..", "bom.csv"), b"x")


def test_symbolic_links_do_not_lead_back_to_the_original(tmp_path, no_kicad):
    (tmp_path / "p").mkdir()
    path = build(tmp_path / "p")
    (tmp_path / "real.csv").write_text(BOM)
    (tmp_path / "p" / "bom.csv").unlink()
    (tmp_path / "p" / "bom.csv").symlink_to(tmp_path / "real.csv")
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=1, operators=["bom_quantity"])
    m = pl.mutations[0]
    c = fresh(pl)
    assert m.apply(c) == ["bom"] and m.witness(c).state == "valid"
    assert (tmp_path / "real.csv").read_text() == BOM and not os.path.islink(c.path("bom"))


def test_whole_plan_leaves_the_project_untouched(plan):
    before = tree_hashes(plan.bench.root)
    for i, m in enumerate(plan.mutations):
        c = fresh(plan, f"c{i}")
        m.apply(c)
        m.witness(c)
        c.cleanup()
    assert tree_hashes(plan.bench.root) == before == plan.bench.hashes


def test_too_large_a_tree_is_refused(tmp_path, no_kicad, monkeypatch):
    monkeypatch.setattr(mutators, "MAX_FILES", 3)
    with pytest.raises(LoadError, match="at most 3"):
        generate(load_project(str(build(sub(tmp_path)))), workdir=str(tmp_path / "w"))


# ---- generation

def test_without_kicad_the_operators_are_unavailable_and_named(plan):
    names = {x["operator"] for x in plan.unavailable}
    assert {"value_x10", "label_deleted", "board_pad_net", "netlist_stale", "kicad_cli_missing"} <= names
    assert all(x["reason"] for x in plan.unavailable + plan.inapplicable)
    made = {m.operator for m in plan.mutations}
    assert not made & names
    listed = made | names | {x["operator"] for x in plan.inapplicable}
    assert listed == {o.name for o in mutators.OPERATORS}      # nothing is dropped silently


def test_missing_artifact_makes_an_operator_inapplicable(tmp_path, no_kicad):
    pl = generate(load_project(str(build(sub(tmp_path), bom=None))), workdir=str(tmp_path / "w"))
    assert {"operator": "bom_quantity", "reason": "the project names no bom"} in pl.inapplicable


def test_generation_is_deterministic_and_seeded(tmp_path, no_kicad):
    p = load_project(str(build(sub(tmp_path))))

    def ids(seed, cap):
        d = tmp_path / f"w{seed}{cap}{threading.get_ident()}"
        shutil.rmtree(d, ignore_errors=True)
        return [m.id for m in generate(p, workdir=str(d), seed=seed, cap=cap).mutations]
    everything = ids(0, 0)
    assert len(everything) == len(set(everything))
    assert ids(1, 1) == ids(1, 1)
    assert set(ids(1, 1)) <= set(everything)
    assert len({tuple(ids(s, 1)) for s in range(6)}) > 1


def test_sampling_one_operator_does_not_depend_on_the_others(tmp_path, no_kicad):
    p = load_project(str(build(sub(tmp_path))))
    a = generate(p, workdir=str(tmp_path / "a"), cap=1, operators=["placement_rot90"])
    b = generate(p, workdir=str(tmp_path / "b"), cap=1)
    assert [m.id for m in a.mutations] == [m.id for m in b.mutations if m.operator == "placement_rot90"]


# ---- table and intent mutations: the result, by hand

@pytest.mark.parametrize("mid, role, want", [
    ("bom_value:C1", "bom", BOM.replace('"10nF"', '"100nF"')),
    ("bom_quantity:C2", "bom", BOM.replace('"C_0603","2"', '"C_0603","3"')),
    ("bom_dnp_populated:R9", "bom", BOM.replace('"DNP","RES', '"","RES')),
    ("bom_mpn:C1", "bom", BOM.replace("CAP-1", "CAP-X")),
    ("bom_row_missing:C1", "bom", BOM.replace('"C1","10nF","C_0603","1","","CAP-1"\n', "")),
    ("placement_shift:C1", "placement", POS.replace('20.000000,-20.000000,90', '21.000000,-20.000000,90')),
    ("placement_rot180:C1", "placement", POS.replace("90.000000", "270.000000")),
    ("placement_side:C2", "placement", POS.replace("bottom", "top")),
    ("placement_row_missing:C2", "placement", POS.split('"C2"')[0]),
    ("placement_row_extra:R901", "placement", POS + '"R901","10nF","C_0603",20.000000,-20.000000,90.000000,top\n'),
    ("control_bom_order:bom", "bom", "\n".join([BOM.split("\n")[0], *BOM.split("\n")[3:0:-1]]) + "\n"),
])
def test_table_mutations(plan, mid, role, want):
    m, c = get(plan, mid), fresh(plan)
    assert m.apply(c) == [role]
    assert c.read(role).decode() == want
    w = m.witness(c)
    assert w.state == "valid", w


def test_inch_and_origin(plan):
    for mid, fx, fy in (("placement_inch:all", lambda v: v / 25.4, lambda v: v / 25.4), ("placement_origin:all", lambda v: v + 10, lambda v: v + 5)):
        c = fresh(plan, mid.split(":")[0])
        m = get(plan, mid)
        m.apply(c)
        rows = [r.split(",") for r in c.read("placement").decode().splitlines()[1:]]
        assert [(float(r[3]), float(r[4])) for r in rows] == [(pytest.approx(fx(20), abs=1e-5), pytest.approx(fy(-20), abs=1e-5)),
                                                              (pytest.approx(fx(32), abs=1e-5), pytest.approx(fy(-20), abs=1e-5))]
        assert m.witness(c).state == "valid"


def test_intent_mutations(plan):
    import yaml

    def after(mid):
        m, c = get(plan, mid), fresh(plan, mid.replace(":", "_"))
        assert m.apply(c) == ["intent"]
        w = m.witness(c)
        assert w.state == "valid", (mid, w)
        return m, yaml.safe_load(open(c.project.intent_path)), c
    m, d, c = after("limit_relaxed:requirements.1.max")
    assert d["requirements"][1]["max"] == "26 V" and m.requirement == "V1"
    assert c.project.intent.requirement("V1").params["max"] == "26 V"        # the copy's project was read again
    assert after("limit_relaxed:requirements.1.min")[1]["requirements"][1]["min"] == "-19.2 V"
    assert after("limit_relaxed:requirements.2.min")[1]["requirements"][2]["min"] == "-1"
    assert after("limit_unit:requirements.1.max")[1]["requirements"][1]["max"] == "2600 V"
    assert after("limit_unit:requirements.1.min")[1]["requirements"][1]["min"] == "0.0024 V"
    assert after("stimulus_value:scenarios.nominal.sources.V1.dc")[1]["scenarios"]["nominal"]["sources"]["V1"]["dc"] == "2.5 V"
    assert after("binding_value:models.C1.expect_value")[1]["models"]["C1"]["expect_value"] == "100nF"
    assert [r["id"] for r in after("requirement_deleted:V1")[1]["requirements"]] == ["S1", "Z"]


# ---- witnesses reject what was not claimed

TABLE_CASES = ["bom_value:C1", "bom_quantity:C1", "bom_dnp_populated:R9", "bom_row_missing:C1", "placement_shift:C1", "placement_rot90:C1",
               "placement_row_missing:C1", "placement_row_extra:R901", "placement_inch:all", "placement_origin:all", "requirement_deleted:V1",
               "limit_relaxed:requirements.1.max", "control_bom_order:bom", "control_bom_quoting:bom", "control_netlist_layout:netlist",
               "control_board_newline:board", "stimulus_value:scenarios.nominal.sources.V1.dc"]


@pytest.mark.parametrize("mid", TABLE_CASES)
def test_a_mutation_that_does_nothing_is_not_valid(plan, mid):
    m, c = get(plan, mid), fresh(plan)
    assert m.witness(c).state in ("equivalent", "invalid")


@pytest.mark.parametrize("mid", TABLE_CASES)
def test_a_second_change_in_another_file_is_invalid(plan, mid):
    m, c = get(plan, mid), fresh(plan)
    m.apply(c)
    p = Path(c.path("spec"))
    p.write_text(p.read_text() + "# x\n")
    assert m.witness(c).state == "invalid"


@pytest.mark.parametrize("mid, role, a, b", [
    ("bom_value:C1", "bom", '"2"', '"3"'), ("bom_quantity:C1", "bom", '"100nF"', '"1uF"'), ("bom_row_missing:C1", "bom", '"R9"', '"R8"'),
    ("placement_shift:C1", "placement", "bottom", "top"), ("placement_inch:all", "placement", "bottom", "top"),
    ("placement_row_extra:R901", "placement", "bottom", "top"), ("control_bom_order:bom", "bom", "RES-9", "RES-8"),
    ("control_bom_quoting:bom", "bom", "RES-9", "RES-8"), ("control_netlist_layout:netlist", "netlist", '"10nF"', '"11nF"'),
    ("control_board_newline:board", "board", '"10nF"', '"11nF"'),
])
def test_a_second_change_in_the_same_file_is_invalid(plan, mid, role, a, b):
    m, c = get(plan, mid), fresh(plan)
    m.apply(c)
    data = c.read(role)
    assert a.encode() in data
    c.write(role, data.replace(a.encode(), b.encode()))
    assert m.witness(c).state == "invalid"


def test_unreadable_result_is_invalid_not_a_crash(plan):
    m, c = get(plan, "bom_value:C1"), fresh(plan)
    c.write("bom", b"\xff\xfe\x00")
    assert m.witness(c).state == "invalid"


# ---- tool stand-ins: they may change one file, in a directory made for them, and nothing else

posix = pytest.mark.skipif(os.name != "posix", reason="stand-in executables are POSIX only")


@pytest.fixture
def standin(tmp_path):
    """run(mode, *args, cwd=) with a fake real tool that writes ten bytes to its output and records where it ran."""
    (tmp_path / "real.py").write_text(
        "import os, sys\nif 'version' in sys.argv: print('1.2.3'); raise SystemExit(0)\n"
        "i = [k for k, a in enumerate(sys.argv) if a in ('-o', '-r')][0] + 1\nd = os.path.dirname(os.path.abspath(sys.argv[i]))\n"
        "open(os.path.join(d, 'cwd.txt'), 'w').write(os.getcwd())\n"
        "v = os.environ.get('VICTIM')\nif v: open(v, 'w').write('changed during the call')\n"
        "if not sys.argv[i].endswith('/'): open(sys.argv[i], 'w').write('0123456789')\nprint('abcdefgh', end='')\nraise SystemExit(5)\n")
    real = tmp_path / "real tool"
    real.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "real.py"}" "$@"\n')
    real.chmod(0o755)
    (tmp_path / "work").mkdir()
    owned = Path(mutators.owned_directory(str(tmp_path / "work")))
    made = {}

    def run(mode, *args, cwd):
        if mode not in made:
            made[mode] = mutators.make_wrapper(str(tmp_path / f"tool-{mode}"), str(real), mode, str(owned))
        exe, log = made[mode]
        n = os.path.getsize(log) if os.path.exists(log) else 0
        r = subprocess.run([exe, *map(str, args)], capture_output=True, cwd=cwd, text=True, timeout=30)
        return r.returncode, r.stdout, (os.path.getsize(log) if os.path.exists(log) else 0) - n
    run.owned, run.real = owned, real
    return run


@posix
def test_stand_in_modes(standin, tmp_path):
    out = standin.owned / "out.txt"
    assert standin("truncated", "-o", out, cwd=tmp_path) == (0, "abcd", 1) and out.read_text() == "01234"
    assert (standin.owned / "cwd.txt").read_text() == str(standin.owned)      # the real tool runs in the owned directory
    out.unlink()
    assert standin("none", "-o", out, cwd=tmp_path) == (0, "", 1) and not out.exists()
    assert standin("none", "version", cwd=tmp_path) == (0, "1.2.3\n", 0)
    rep = standin.owned / "r.json"
    assert standin("hollow", "sch", "erc", "-o", rep, "x.kicad_sch", cwd=tmp_path) == (0, "", 1)
    assert '"sheets": []' in rep.read_text()


@posix
def test_stand_in_with_relative_names_the_way_ngspice_is_called(standin):
    d = standin.owned / "spice-1"
    d.mkdir()
    (d / "deck.cir").write_text("deck")
    assert standin("truncated", "-n", "-b", "-r", "out.raw", "deck.cir", cwd=d)[0] == 0
    assert (d / "out.raw").read_text() == "01234" and (d / "deck.cir").read_text() == "deck"


@posix
@pytest.mark.parametrize("mode", ["truncated", "hollow", "none"])
def test_stand_in_never_touches_its_working_directory(standin, tmp_path, mode):
    """The regression: the working directory of the caller is somebody's work, and files in it change meanwhile."""
    cwd = tmp_path / "somebody"
    (cwd / "sub").mkdir(parents=True)
    still, busy, sub = cwd / "still.py", cwd / "busy.py", cwd / "sub" / "busy.py"
    still.write_text("s" * 4096)
    stop, sizes = threading.Event(), set()

    def writer():
        n = 0
        while not stop.is_set():
            n += 1
            for p in (busy, sub):
                p.write_text(f"{n:08d}" * 512)
                sizes.add(p.stat().st_size)
            (cwd / f"new{n % 50}.txt").write_text("y" * 1000)
            stop.wait(0.002)
    t = threading.Thread(target=writer)
    t.start()
    try:
        for i in range(4):
            assert standin(mode, "-o", standin.owned / f"o{i}.txt", cwd=cwd)[0] == 0
    finally:
        stop.set()
        t.join()
    assert sizes == {4096}                      # nobody else changed them between write and stat
    assert still.read_text() == "s" * 4096
    assert len(busy.read_text()) == len(sub.read_text()) == 4096
    assert all(len(p.read_text()) == 1000 for p in cwd.glob("new*.txt")) and len(list(cwd.glob("new*.txt"))) >= 1
    assert not (cwd / "cwd.txt").exists()


@posix
def test_a_file_that_changes_during_the_call_is_not_cut(standin, tmp_path, monkeypatch):
    """Deterministic form: the file changes between start and end of the call, in the working directory and beside the output."""
    cwd = tmp_path / "somebody"
    cwd.mkdir()
    for victim in (cwd / "work.py", standin.owned / "other.txt"):
        victim.write_text("old")
        monkeypatch.setenv("VICTIM", str(victim))
        assert standin("truncated", "-o", standin.owned / "out.txt", cwd=cwd)[2] == 1
        assert victim.read_text() == "changed during the call"


@posix
@pytest.mark.parametrize("mode", ["truncated", "hollow", "none"])
def test_stand_in_refuses_anything_outside_its_directory(standin, tmp_path, mode):
    victim = tmp_path / "victim.json"
    victim.write_text("0123456789abcdef")
    link, dirlink = standin.owned / "link.json", standin.owned / "dirlink"
    link.symlink_to(victim)
    dirlink.symlink_to(tmp_path)
    beside = Path(str(standin.owned) + "-beside")
    beside.mkdir()
    for out in (victim, "victim.json", link, dirlink / "victim.json", standin.owned / ".." / ".." / "victim.json", beside / "x.json", "x.json"):
        assert standin(mode, "-o", out, cwd=tmp_path)[0] == 97, out
    assert standin(mode, "x", cwd=tmp_path)[0] == 97                                                           # no output named
    assert standin(mode, "-o", standin.owned / "a", "-r", standin.owned / "b", cwd=tmp_path)[0] == 97           # two
    assert victim.read_text() == "0123456789abcdef" and list(beside.iterdir()) == [] and not (tmp_path / "x.json").exists()


@posix
def test_stand_in_leaves_hard_links_and_directories_alone(standin, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("abcdefghij")
    d = standin.owned / "dir"
    d.mkdir()
    (d / "file.txt").write_text("abcdefghij")
    assert standin("truncated", "-o", f"{d}/", cwd=tmp_path)[2] == 0 and (d / "file.txt").read_text() == "abcdefghij"
    os.link(victim, standin.owned / "hard.txt")
    # the (fake) real tool rewrites the shared file itself; the stand-in must not cut it
    assert standin("truncated", "-o", standin.owned / "hard.txt", cwd=tmp_path)[2] == 0 and victim.read_text() == "0123456789"


@posix
def test_stand_in_needs_a_directory_made_for_it(standin, tmp_path):
    (tmp_path / "plain").mkdir()
    (tmp_path / "alias").symlink_to(standin.owned)
    for bad in (tmp_path / "plain", tmp_path / "alias", Path("relative"), Path("/"), Path.home(), tmp_path / "none"):
        with pytest.raises(Invalid, match="owned_directory"):
            mutators.make_wrapper(str(tmp_path / "t"), str(standin.real), "truncated", str(bad))


@posix
def test_stand_in_stops_when_the_marker_is_gone(standin, tmp_path):
    assert standin("hollow", "-o", standin.owned / "r.json", cwd=tmp_path)[0] == 0
    (standin.owned / mutators.MARKER).unlink()
    assert standin("hollow", "-o", standin.owned / "s.json", cwd=tmp_path)[0] == 97 and not (standin.owned / "s.json").exists()


def test_the_stand_in_never_lists_a_directory():
    for word in ("walk", "listdir", "scandir", "glob", "getcwd()]", "rmtree", "remove(", "unlink"):
        assert word not in re.sub(r"(?m)#.*$", "", mutators.WRAPPER), word


# ---- every other write

def test_writes_and_removals_stay_in_the_copy(plan, tmp_path):
    c = fresh(plan)
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    link, dirlink = Path(c.root) / "link.txt", Path(c.root) / "dirlink"
    link.symlink_to(outside)
    dirlink.symlink_to(tmp_path)
    beside = c.root + "-beside"
    os.makedirs(beside)
    for p in (str(outside), str(link), str(dirlink / "outside.txt"), os.path.join(c.root, "..", "y"), beside + "/y", c.root):
        with pytest.raises(Invalid, match="outside"):
            c.write_file(p, b"y")
        with pytest.raises(Invalid, match="outside"):
            c.remove_file(p)
    assert outside.read_text() == "x" and os.listdir(beside) == []


def test_discard_removes_scratch_directories_only(plan, tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    link = Path(plan.bench.workdir) / "link"
    link.symlink_to(keep)
    for p in (keep, link, plan.bench.workdir, plan.bench.base_dir, plan.bench.root, "/"):
        plan.bench.discard(str(p))
    assert keep.is_dir() and os.path.isdir(plan.bench.base_dir) and tree_hashes(plan.bench.root) == plan.bench.hashes
    c = fresh(plan, "gone")
    c.cleanup()
    assert not os.path.exists(c.root)


def test_copy_refuses_a_place_that_exists_or_is_not_scratch(plan, tmp_path):
    for dest in (plan.bench.base_dir, str(tmp_path / "elsewhere"), plan.bench.workdir):
        with pytest.raises(LoadError, match="refusing to copy"):
            plan.bench.copy(dest)


def test_scratch_directory_must_not_contain_or_be_in_the_project(tmp_path, no_kicad):
    path = build(tmp_path)
    for w in (tmp_path, tmp_path / "w", tmp_path.parent):
        with pytest.raises(LoadError, match="must not contain"):
            generate(load_project(str(path)), workdir=str(w))


def test_a_sheet_outside_the_project_is_never_written(plan, tmp_path):
    c = fresh(plan)
    outside = tmp_path / "other.kicad_sch"
    outside.write_text('(kicad_sch (symbol (lib_id "x") (property "Reference" "R1") (property "Value" "1k")))')
    before = outside.read_text()
    p = Path(c.path("schematic"))
    p.write_text(p.read_text().rstrip()[:-1] + f'(sheet (property "Sheetfile" "{outside}")))')
    with pytest.raises(Invalid, match="outside"):
        c.edit_sheets(lambda doc: doc.append_child(doc.root, " (x)"))
    assert outside.read_text() == before


# ---- with KiCad

@pytest.fixture(scope="module")
def kicad_plan(tmp_path_factory):
    d = tmp_path_factory.mktemp("cov")
    (d / "p").mkdir()
    path = build(d / "p", bom="fab/bom.csv", placement="fab/pos.csv", gerbers="fab/gerbers", drill="fab/drill", ipc356="fab/board.ipc")
    k = kicad_cli.KicadCli(str(d / "k"))
    (d / "p" / "fab").mkdir()
    sch, pcb = str(d / "p" / "opamp_buffer.kicad_sch"), str(d / "p" / "opamp_buffer.kicad_pcb")
    shutil.copy(k.bom(sch).path, d / "p/fab/bom.csv")
    shutil.copy(k.positions(pcb).path, d / "p/fab/pos.csv")
    shutil.copy(k.ipc356(pcb).path, d / "p/fab/board.ipc")
    shutil.copytree(k.gerbers(pcb, ("--layers", "F.Cu,B.Cu,F.Mask,Edge.Cuts")).path, d / "p/fab/gerbers")
    shutil.copytree(k.drill(pcb).path, d / "p/fab/drill")
    (d / "w").mkdir()
    return generate(load_project(str(path)), workdir=str(d / "w"), cap=0)


CASES = {       # mutation -> roles that change (by hand: what a value, a net or a position is written into)
    "value_x10:C1": {"schematic", "board", "netlist", "bom", "placement"},
    "value_plus20pct:R1": {"schematic", "board", "netlist", "bom", "placement"},
    "value_swap:R1-R2": {"schematic", "board", "netlist", "bom", "placement"},
    "footprint_changed:C1": {"schematic", "board", "netlist", "bom", "placement", "gerbers", "ipc356"},
    "dnp_set:C1": {"schematic", "board", "netlist", "bom"},
    "label_deleted:INP-22": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "label_renamed:OUT-12-to-FILT": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "part_off_board:C2": {"board", "placement", "gerbers", "ipc356"},
    "netlist_stale:R1": {"schematic"}, "schematic_net_stale:INP-22": {"schematic"},
    "board_pad_net:C2.2": {"board"}, "board_part_moved:R1": {"board"}, "board_part_rotated:C1": {"board"},
    "gerbers_old_revision:C2": {"gerbers"}, "drill_units:opamp_buffer-PTH.drl": {"drill"}, "drill_zeros:opamp_buffer-PTH.drl": {"drill"},
    "gerber_truncated:opamp_buffer-F_Cu.gtl": {"gerbers"}, "gerber_layer_missing:opamp_buffer-F_Mask.gts": {"gerbers"},
    "control_value_spelling:C1": {"schematic", "board", "netlist", "bom", "placement"},
    "control_net_renamed:VBIAS": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "control_r_pins:R1": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "control_reexport:gerbers": {"gerbers"},
    "spec_follows_fault:C1": {"schematic", "board", "netlist", "bom", "placement", "spec", "intent"},
}


@needs_kicad
def test_every_derived_file_is_reproduced(kicad_plan):
    assert kicad_plan.recipes == {r: "exported again with kicad-cli" for r in ("netlist", "bom", "placement", "gerbers", "drill", "ipc356")}
    c = fresh(kicad_plan, "same")
    c.propagate()
    assert c.changed_files() == []


@needs_kicad
@pytest.mark.parametrize("mid", sorted(CASES))
def test_kicad_mutation_and_witness(kicad_plan, mid):
    m, c = get(kicad_plan, mid), fresh(kicad_plan, mid.replace(":", "_"))
    assert set(m.apply(c)) == CASES[mid]
    w = m.witness(c)
    assert w.state == "valid", w
    c.cleanup()
    assert tree_hashes(kicad_plan.bench.root) == kicad_plan.bench.hashes


@needs_kicad
@pytest.mark.parametrize("mid", [x for x in sorted(CASES) if not x.startswith("control_reexport")])
def test_kicad_witness_rejects_a_no_op(kicad_plan, mid):
    c = fresh(kicad_plan, "noop_" + mid.replace(":", "_"))
    assert get(kicad_plan, mid).witness(c).state in ("equivalent", "invalid")
    c.cleanup()


@needs_kicad
@pytest.mark.parametrize("claim, done", [("value_x10:C1", "value_x10:C3"), ("value_x10:C1", "value_div10:C1"), ("value_x10:C1", "dnp_set:C1"),
                                         ("netlist_stale:R1", "netlist_stale:R2"), ("board_pad_net:C2.2", "board_pad_net:C3.2"),
                                         ("board_part_moved:R1", "board_part_moved:R2"), ("board_part_moved:R1", "board_part_rotated:R1"),
                                         ("control_net_renamed:VBIAS", "label_deleted:INP-22"), ("control_value_spelling:C1", "value_x10:C1"),
                                         ("control_r_pins:R1", "control_r_pins:R2"), ("part_off_board:C2", "part_off_board:C1"),
                                         ("label_deleted:INP-22", "value_x10:C1"), ("dnp_set:C1", "dnp_set:C2"),
                                         ("footprint_changed:C1", "footprint_changed:C2"), ("gerbers_old_revision:C2", "part_off_board:C2"),
                                         ("spec_follows_fault:C1", "value_x10:C1")])
def test_kicad_witness_rejects_another_change(kicad_plan, claim, done):
    c = fresh(kicad_plan, f"other_{claim}_{done}".replace(":", "_"))
    get(kicad_plan, done).apply(c)
    assert get(kicad_plan, claim).witness(c).state == "invalid"
    c.cleanup()


@needs_kicad
def test_witness_sees_a_second_hidden_change(kicad_plan):
    c = fresh(kicad_plan, "hidden")
    get(kicad_plan, "value_x10:C1").apply(c)
    p = Path(c.path("schematic"))
    p.write_text(p.read_text().replace('"MCP6001R"', '"MCP6001"'))
    assert get(kicad_plan, "value_x10:C1").witness(c).state == "invalid"


@needs_kicad
def test_unloadable_board_is_invalid(kicad_plan):
    m, c = get(kicad_plan, "board_part_moved:R1"), fresh(kicad_plan, "broken")
    m.apply(c)
    p = Path(c.path("board"))
    p.write_text(p.read_text().replace("(kicad_pcb", "(kicad_pcb (not_a_record 1)", 1).rstrip()[:-1])
    assert m.witness(c).state == "invalid"


@needs_kicad
def test_a_removed_label_really_opens_the_pin_in_the_netlist_file(kicad_plan):
    from circuitique.netlist import load_netlist
    m, c = get(kicad_plan, "label_deleted:INP-22"), fresh(kicad_plan, "open")
    m.apply(c)
    assert m.witness(c).state == "valid" and c.touched == ("C3",)
    d = load_netlist(c.path("netlist"))
    assert ("C3", "2") not in d.connected_pins() and ("R4", "1") in d.connected_pins()
    from circuitique.pcb import load_pcb
    assert load_pcb(c.path("board")).pads[("C3", "2")] == ["unconnected-(C3-Pad2)"]


@needs_kicad
def test_a_custom_table_is_patched_and_a_custom_gerber_set_is_unavailable(tmp_path):
    top, tmp_path = tmp_path, sub(tmp_path)
    path = build(tmp_path, gerbers="g")
    (tmp_path / "g").mkdir()
    (tmp_path / "g" / "x-F_Cu.gtl").write_text("not from this board\n")
    (tmp_path / "bom.csv").write_text("Designator,Comment,Qty\nC1,10nF,1\nC2 C4,100nF,2\nR1,10k,1\n")
    (tmp_path / "pos.csv").write_text("Designator,Mid X,Mid Y,Rotation,Layer\nC1,20.5mm,-20.5mm,0,T\nC2,32.5mm,-20.5mm,0,T\n")
    pl = generate(load_project(str(path)), workdir=str(top / "w"), cap=0, operators=["value_x10", "part_off_board"])
    assert "edited in place" in pl.recipes["bom"] and "edited in place" in pl.recipes["placement"] and "could not be reproduced" in pl.recipes["gerbers"]
    with pytest.raises(Unavailable, match="gerbers"):
        get(pl, "value_x10:C4").apply(fresh(pl, "a"))
    pl.bench._cache["recipe:gerbers"] = lambda copy: {}
    c = fresh(pl, "b")
    m = get(pl, "value_x10:C4")
    m.apply(c)
    assert m.witness(c).state == "valid"
    assert c.read("bom") == b"Designator,Comment,Qty\nC1,10nF,1\nC2,100nF,1\nR1,10k,1\nC4,1000nF,1\n"
    c = fresh(pl, "c")
    get(pl, "part_off_board:C2").apply(c)      # C2 is at x = 32; the board edge at 70, so it goes to 75
    assert c.read("placement") == b"Designator,Mid X,Mid Y,Rotation,Layer\nC1,20.5mm,-20.5mm,0,T\nC2,75.5mm,-20.5mm,0,T\n"
