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


def safe(mid):
    return re.sub(r"[^A-Za-z0-9]", "_", mid)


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


@pytest.mark.parametrize("text, want", [("R1-R3", ["R1", "R2", "R3"]), ("R1-3", ["R1", "R2", "R3"]), ("R1, R3 - R4; C2", ["R1", "R3", "R4", "C2"]),
                                        ("R9", ["R9"]), ("R3-R1", ["R3-R1"]), ("R1-C3", ["R1-C3"]), ("", []), ("R1-R999999", ["R1-R999999"])])
def test_reference_ranges(text, want):
    assert mutators.split_refs(text) == want


def test_a_range_is_found_as_a_row():
    t = Table(b"Ref,Val\nR1-R3,10k\nR5,1k\n")
    assert t.row_of("R2") == 1 and t.refs(1) == ["R1", "R2", "R3"] and t.row_of("R4") is None


def test_parts_with_the_same_value_in_another_spelling_are_not_exchanged(monkeypatch):
    values = {"C1": "0.1uF", "C2": "100nF", "C3": "10nF", "R1": "4k7", "R2": "4.7k", "R3": "100nF"}
    monkeypatch.setattr(mutators, "rlc", lambda b: sorted(values))
    bench = type("B", (), {"facts": Facts({r: {"value": v} for r, v in values.items()}, {})})
    # by hand: C1 and C2 are equal, R1 and R2 are equal, R3 is (wrongly) a capacitance; only the same letter is exchanged
    assert mutators._swap_targets(bench) == [("C1", "C3"), ("C2", "C3"), ("R1", "R3"), ("R2", "R3")]


BOARD = b"""(kicad_pcb (net 0 "") (net 1 "/A") (net 2 "/B")
 (footprint "L:R" (at 1 2) (property "Reference" "R1" (at 0 0)) (property "Value" "10k" (at 0 1)) (attr smd)
  (pad "1" smd rect (at -1 0) (net 1 "/A")) (pad "2" smd rect (at 1 0) (net 2 "/B")))
 (segment (start 0 0) (end 1 1) (net 1)) (via (at 1 1) (net 1)) (zone (net 2) (net_name "/B")) (zone (net 0) (net_name "") (keepout)))"""


def test_copper_and_board_facts():
    from circuitique.verify.sexp_edit import Doc
    assert mutators.copper_nets(Doc(BOARD)) == {"/A": 2, "/B": 1}
    assert mutators.copper_nets(Doc(b'(kicad_pcb (segment (start 0 0) (end 1 1) (net "/A")))')) == {"/A": 1}
    a, b = mutators.board_facts(BOARD), mutators.board_facts(BOARD.replace(b'"10k"', b'"1k"'))
    assert list((a - b).elements()) == ['/footprint[R1]/property[Value] "Value" "10k"'] and list((b - a).elements()) == [
        '/footprint[R1]/property[Value] "Value" "1k"']
    c = mutators.board_facts(BOARD.replace(b'(at 1 0) (net 2 "/B")', b'(at 1 0) (net 1 "/A")'))
    assert list((c - a).elements()) == ['/footprint[R1]/pad[2]/net 1 "/A"']
    assert mutators.board_facts(BOARD.replace(b"(via", b"(via (free yes)")) != a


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


def test_mutants_are_made_from_the_snapshot_not_from_the_live_project(plan):
    live = Path(plan.bench.project.artifact("bom"))
    live.write_text(BOM.replace("10nF", "12nF"))
    c = fresh(plan)
    assert c.read("bom").decode() == BOM and c.changed_files() == []


def test_the_files_of_the_campaign_are_no_part_of_the_project(tmp_path, no_kicad):
    path = build(sub(tmp_path))
    ck = tmp_path / "p" / "ck.jsonl"
    ck.write_text("x")
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=1, skip=[str(ck)])
    assert "ck.jsonl" not in pl.bench.hashes and "bom.csv" in pl.bench.hashes and not os.path.exists(os.path.join(pl.bench.base_dir, "ck.jsonl"))


def test_a_huge_common_directory_is_not_walked_to_its_end(tmp_path, monkeypatch):
    for i in range(30):
        (tmp_path / f"d{i}").mkdir()
        (tmp_path / f"d{i}" / "f").write_text("")
    n, real = [], os.walk

    def walk(top):
        for x in real(top):
            n.append(1)
            yield x
    monkeypatch.setattr(mutators.os, "walk", walk)
    assert len(mutators._tree(str(tmp_path), 5)) == 6 and len(n) <= 8


# ---- generation

def test_two_sheets_give_different_ids(tmp_path, no_kicad):
    """The same sheet content under two names: every label exists twice, and every mutation has an id of its own."""
    d = sub(tmp_path)
    path = build(d)
    body = (d / "opamp_buffer.kicad_sch").read_text()
    (d / "sheets").mkdir()
    (d / "a.kicad_sch").write_text(body)
    (d / "sheets" / "b.kicad_sch").write_text(body)
    (d / "opamp_buffer.kicad_sch").write_text('(kicad_sch (sheet (property "Sheetfile" "a.kicad_sch")) (sheet (property "Sheetfile" "sheets/b.kicad_sch")))')
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=1)
    one = len(re.findall(r"(?m)^\t\((?:global_|hierarchical_)?label ", body))
    for op in mutators.OPERATORS:
        if op.name in ("label_deleted", "schematic_net_stale"):
            ids = [op.build(pl.bench, t).id for t in op.targets(pl.bench)]
            assert len(ids) == len(set(ids)) == 2 * one > 0, op.name
            assert sum(":sheets/b.kicad_sch:" in i for i in ids) == one


def test_the_same_target_twice_is_reported_not_a_crash(tmp_path, no_kicad):
    path = build(sub(tmp_path))
    (tmp_path / "p" / "bom.csv").write_text(BOM + '"C1","10nF","C_0603","1","","CAP-1"\n')
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["bom_quantity"])
    assert [m.id for m in pl.mutations] == ["bom_quantity:C1", "bom_quantity:C2", "bom_quantity:R9"]
    assert "the same change as another target" in pl.inapplicable[0]["reason"]


def test_without_kicad_the_operators_are_unavailable_and_named(plan):
    names = {x["operator"] for x in plan.unavailable}
    assert {"value_x10", "label_deleted", "board_pad_net", "netlist_stale", "kicad_cli_missing"} <= names
    assert all(x["reason"] for x in plan.unavailable + plan.inapplicable)
    made = {m.operator for m in plan.mutations}
    assert not made & names
    listed = made | names | {x["operator"] for x in plan.inapplicable}
    # nothing is dropped silently; an operator made only for a selection is no part of an untargeted campaign at all
    assert listed == {o.name for o in mutators.OPERATORS if not o.targeted} and [o.name for o in mutators.OPERATORS if o.targeted] == ["pin_disconnected"]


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
        m, c = get(plan, mid), fresh(plan, safe(mid))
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
    # a file shared with another name is refused before the real tool could write into it
    assert standin("truncated", "-o", standin.owned / "hard.txt", cwd=tmp_path)[0] == 97 and victim.read_text() == "abcdefghij"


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
    "footprint_changed:C1": {"schematic", "netlist", "bom"},      # the board is left out
    "dnp_set:C1": {"schematic", "board", "netlist", "bom"},
    "label_deleted:opamp_buffer.kicad_sch:INP-22": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "label_renamed:opamp_buffer.kicad_sch:OUT-12-to-FILT": {"schematic", "board", "netlist", "gerbers", "ipc356"},
    "part_off_board:C2": {"board", "placement", "gerbers", "ipc356"},
    "netlist_stale:R1": {"schematic"}, "schematic_net_stale:opamp_buffer.kicad_sch:INP-22": {"schematic"},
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
    m, c = get(kicad_plan, mid), fresh(kicad_plan, safe(mid))
    assert set(m.apply(c)) == CASES[mid]
    w = m.witness(c)
    assert w.state == "valid", w
    c.cleanup()
    assert tree_hashes(kicad_plan.bench.root) == kicad_plan.bench.hashes


@needs_kicad
@pytest.mark.parametrize("mid", [x for x in sorted(CASES) if not x.startswith("control_reexport")])
def test_kicad_witness_rejects_a_no_op(kicad_plan, mid):
    c = fresh(kicad_plan, "noop_" + safe(mid))
    assert get(kicad_plan, mid).witness(c).state in ("equivalent", "invalid")
    c.cleanup()


@needs_kicad
@pytest.mark.parametrize("claim, done", [("value_x10:C1", "value_x10:C3"), ("value_x10:C1", "value_div10:C1"), ("value_x10:C1", "dnp_set:C1"),
                                         ("netlist_stale:R1", "netlist_stale:R2"), ("board_pad_net:C2.2", "board_pad_net:C3.2"),
                                         ("board_part_moved:R1", "board_part_moved:R2"), ("board_part_moved:R1", "board_part_rotated:R1"),
                                         ("control_net_renamed:VBIAS", "label_deleted:opamp_buffer.kicad_sch:INP-22"), ("control_value_spelling:C1", "value_x10:C1"),
                                         ("control_r_pins:R1", "control_r_pins:R2"), ("part_off_board:C2", "part_off_board:C1"),
                                         ("label_deleted:opamp_buffer.kicad_sch:INP-22", "value_x10:C1"), ("dnp_set:C1", "dnp_set:C2"),
                                         ("footprint_changed:C1", "footprint_changed:C2"), ("gerbers_old_revision:C2", "part_off_board:C2"),
                                         ("spec_follows_fault:C1", "value_x10:C1")])
def test_kicad_witness_rejects_another_change(kicad_plan, claim, done):
    c = fresh(kicad_plan, safe(f"other_{claim}_{done}"))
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
    m, c = get(kicad_plan, "label_deleted:opamp_buffer.kicad_sch:INP-22"), fresh(kicad_plan, "open")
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


# ---- propagation: a design mutant with a file that was forgotten, or with something more, is not valid

def skip(*roles):
    """Propagation that leaves these roles as they were."""
    real = mutators.Copy.propagate

    def propagate(self, only=mutators.DERIVED):
        real(self, tuple(r for r in only if r not in roles))
    return propagate


LABEL = "label_deleted:opamp_buffer.kicad_sch:INP-22"
SABOTAGE = [(mid, role) for mid, roles in CASES.items() for role in sorted(roles & set(mutators.DERIVED)) if mid.split(":")[0] in (
    "value_x10", "value_swap", "footprint_changed", "dnp_set", "label_deleted", "label_renamed", "part_off_board", "control_value_spelling",
    "control_net_renamed", "control_r_pins", "spec_follows_fault")]


@needs_kicad
@pytest.mark.parametrize("mid, role", SABOTAGE, ids=lambda x: safe(x))
def test_a_derived_file_that_was_not_exported_again_is_noticed(kicad_plan, monkeypatch, mid, role):
    monkeypatch.setattr(mutators.Copy, "propagate", skip(role))
    c = fresh(kicad_plan, safe(f"skip_{mid}_{role}"))
    m = get(kicad_plan, mid)
    m.apply(c)
    assert m.witness(c).state == "invalid"
    c.cleanup()


@needs_kicad
@pytest.mark.parametrize("mid", ["value_x10:C1", "dnp_set:C1", LABEL, "control_net_renamed:VBIAS", "control_r_pins:R1", "control_value_spelling:C1"])
def test_a_board_that_was_not_updated_is_noticed(kicad_plan, monkeypatch, mid):
    monkeypatch.setattr(mutators, "sync_board_nets", lambda c: None)
    monkeypatch.setattr(mutators, "edit_footprint", lambda c, r, f: None)
    c = fresh(kicad_plan, safe("noboard_" + mid))
    m = get(kicad_plan, mid)
    m.apply(c)
    assert m.witness(c).state == "invalid"
    c.cleanup()


def spoil_board(a, b):
    def fn(c):
        d = c.read("board").decode()
        assert a in d, a
        c.write("board", d.replace(a, b, 1).encode())
    return fn


COLLATERAL = {      # a second change that nobody claimed, with everything exported again afterwards
    "another part's value": spoil_board('"Value" "1uF"', '"Value" "2uF"'),
    "a pad somewhere else": spoil_board('(net "/SIG_IN")', '(net "GND")'),
    "a text": lambda c: c.edit_board(lambda d: d.append_child(d.root, ' (gr_text "x" (at 1 1 0) (layer "F.SilkS") (uuid "00000000-0000-4000-8000-000000000001") (effects (font (size 1 1) (thickness 0.15))))')),
    "a track": lambda c: c.edit_board(lambda d: d.append_child(d.root, ' (segment (start 1 1) (end 2 2) (width 0.2) (layer "F.Cu") (net "GND") (uuid "00000000-0000-4000-8000-000000000002"))')),
}


@needs_kicad
@pytest.mark.parametrize("what", sorted(COLLATERAL))
@pytest.mark.parametrize("mid", ["value_x10:C1", "dnp_set:C1", LABEL, "part_off_board:C2", "control_net_renamed:VBIAS"])
def test_a_collateral_change_of_the_board_is_noticed(kicad_plan, mid, what):
    c = fresh(kicad_plan, safe(f"more_{mid}_{what}"))
    m = get(kicad_plan, mid)
    m.apply(c)
    COLLATERAL[what](c)
    c.propagate()
    assert m.witness(c).state == "invalid"
    c.cleanup()


@needs_kicad
def test_every_design_mutant_claims_current_files_and_no_single_artifact_mutant_does(kicad_plan):
    assert {m.operator for m in kicad_plan.mutations if m.current and m.category != "design"} == {"spec_follows_fault"}
    assert all(m.current for m in kicad_plan.mutations if m.category == "design")


# ---- a board with copper

@pytest.fixture(scope="module")
def routed(tmp_path_factory):
    """The example with one track on /INP: the nets of pins on /INP cannot be changed without laying out again."""
    d = tmp_path_factory.mktemp("routed")
    (d / "p").mkdir()
    path = build(d / "p", bom=None, placement=None, ipc356="board.ipc")
    pcb = d / "p" / "opamp_buffer.kicad_pcb"
    pcb.write_text(pcb.read_text().rstrip()[:-1] + '\t(segment (start 40 20) (end 41 20) (width 0.2) (layer "F.Cu") (net "/INP") '
                   '(uuid "00000000-0000-4000-8000-000000000003"))\n)\n')
    shutil.copy(kicad_cli.KicadCli(str(d / "k")).ipc356(str(pcb)).path, d / "p" / "board.ipc")
    return generate(load_project(str(path)), workdir=str(d / "w"), cap=0)


@needs_kicad
def test_a_connectivity_defect_on_a_routed_net_leaves_the_board_out(routed):
    m, c = get(routed, LABEL), fresh(routed, "left")
    assert m.apply(c) == ["netlist", "schematic"] and "copper on /INP" in c.left_out
    assert m.witness(c).state == "valid" and m.current
    board = Path(c.path("board"))
    board.write_text(board.read_text().replace('"1uF"', '"2uF"', 1))      # what is left out must not have changed
    assert m.witness(c).state == "invalid"
    c = fresh(routed, "pretend")                                          # the board is not left out although it has to be
    m.apply(c)
    c.left_out = ""
    assert m.witness(c).state == "invalid"


@needs_kicad
def test_a_connectivity_defect_on_an_unrouted_net_is_carried_into_the_board(routed):
    m = next(m for m in routed.mutations if m.operator == "label_deleted" and ":VBIAS-" in m.id)
    c = fresh(routed, "carried")
    assert m.apply(c) == ["board", "ipc356", "netlist", "schematic"] and c.left_out == "" and m.witness(c).state == "valid"


@needs_kicad
def test_copper_not_updated_is_an_inconsistency_of_its_own(routed, kicad_plan, monkeypatch):
    m = get(routed, "copper_not_updated:opamp_buffer.kicad_sch:INP-22")
    assert m.category == "inconsistency" and m.aspects == ("layout",) and m.where == "board" and m.current
    c = fresh(routed, "eco")
    assert m.apply(c) == ["board", "ipc356", "netlist", "schematic"] and c.left_out == "" and m.witness(c).state == "valid"
    from circuitique.pcb import load_pcb
    assert load_pcb(c.path("board")).pads[("C3", "2")] == ["unconnected-(C3-Pad2)"] and '(net "/INP")' in c.read("board").decode()
    assert m.witness(fresh(routed, "eco_noop")).state == "equivalent"
    monkeypatch.setattr(mutators, "sync_board_nets", lambda c: None)      # the pads were not updated either
    c = fresh(routed, "eco_half")
    m.apply(c)
    assert m.witness(c).state == "invalid"
    unrouted = next(m for m in routed.mutations if m.operator == "copper_not_updated" and ":VBIAS-" in m.id and "-to-" not in m.id)
    with pytest.raises(Invalid, match="no copper"):
        unrouted.apply(fresh(routed, "eco_none"))
    assert {"operator": "copper_not_updated", "reason": "the project has no target for it"} in kicad_plan.inapplicable


@needs_kicad
def test_moving_a_part_whose_tracks_stay_is_not_a_consistent_defect(routed):
    a = {m.id.split(":")[1] for m in routed.mutations if m.operator == "part_off_board"}
    b = {m.id.split(":")[1]: m for m in routed.mutations if m.operator == "part_off_board_routed"}
    from circuitique.netlist import load_netlist
    on = {r for (r, _), n in load_netlist(routed.bench.base.path("netlist")).pins.items() if n.lstrip("/") == "INP"}
    assert set(b) == on and a and not a & on and all(m.category == "inconsistency" for m in b.values())
    c = fresh(routed, "off")
    m = b[sorted(b)[0]]
    m.apply(c)
    assert m.witness(c).state == "valid"


# ---- boards of KiCad 9 and older, and tables KiCad does not reproduce

@needs_kicad
def test_a_board_with_a_net_table_gets_new_nets(tmp_path):
    d = sub(tmp_path)
    path = build(d, bom=None, placement=None)
    p = d / "opamp_buffer.kicad_pcb"
    text = p.read_text()
    names = ["", *sorted(set(re.findall(r'\(net "([^"]+)"\)', text)))]
    text = re.sub(r'\(net "([^"]+)"\)', lambda m: f'(net {names.index(m.group(1))} "{m.group(1)}")', text)
    i = text.index("\t(footprint ")
    text = text[:i] + "".join(f'\t(net {k} "{n}")\n' for k, n in enumerate(names)) + text[i:]
    p.write_text(re.sub(r"\(version \d+\)", "(version 20241229)", text, count=1))
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["label_deleted", "control_net_renamed", "board_pad_net"])
    c = fresh(pl, "new")
    m = get(pl, LABEL)
    m.apply(c)
    assert m.witness(c).state == "valid"
    assert f'(net {len(names)} "unconnected-(C3-Pad2)")' in c.read("board").decode()
    p = Path(c.path("board"))
    p.write_text(p.read_text().replace(f'(net {len(names)} "unconnected-(C3-Pad2)")', '(net 1 "unconnected-(C3-Pad2)")'))
    assert m.witness(c).state == "invalid"                          # number and name disagree
    for mid in ("control_net_renamed:VBIAS", "board_pad_net:C2.2"):
        c = fresh(pl, safe(mid))
        get(pl, mid).apply(c)
        assert get(pl, mid).witness(c).state == "valid", mid


@needs_kicad
def test_a_bom_with_reference_ranges_follows_the_schematic(tmp_path):
    d = sub(tmp_path)
    path = build(d, placement=None)
    (d / "bom.csv").write_text('"Reference","Value","Qty"\n"C1-C3","10nF","3"\n"R2 - R3","100k","2"\n"R4","100k","1"\n')
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["value_x10", "dnp_set"])
    c = fresh(pl, "a")
    m = get(pl, "value_x10:R3")
    m.apply(c)
    assert c.read("bom").decode() == '"Reference","Value","Qty"\n"C1-C3","10nF","3"\n"R2","100k","1"\n"R4","100k","1"\n"R3","1000k","1"\n'
    assert m.witness(c).state == "valid"
    c.write("bom", c.base_file(c.path("bom")))                      # forgotten
    assert m.witness(c).state == "invalid"
    c = fresh(pl, "b")
    with pytest.raises(Unavailable, match="R1 was not found in the BOM"):
        get(pl, "value_x10:R1").apply(c)


@needs_kicad
def test_the_patched_bom_is_compared_with_what_changed(tmp_path, monkeypatch):
    """The witness does not trust the code that edits the table: a wrong edit of both is noticed."""
    d = sub(tmp_path)
    path = build(d, placement=None)
    (d / "bom.csv").write_text("Designator,Comment,Qty\nC1,10nF,1\nC2 C4,100nF,2\n")
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["value_x10"])
    m, real = get(pl, "value_x10:C4"), mutators._patch_bom
    for wrong in (lambda b: b.replace(b"1000nF", b"2000nF"), lambda b: b.replace(b"C1,10nF", b"C1,11nF"), lambda b: b.replace(b"C2,", b"C9,")):
        monkeypatch.setattr(mutators, "_patch_bom", lambda copy: wrong(real(copy)))
        pl.bench._cache["recipe:bom"] = lambda copy: {copy.path("bom"): mutators._patch_bom(copy)}
        c = fresh(pl, "x")
        m.apply(c)
        assert m.witness(c).state == "invalid"
        c.cleanup()


@needs_kicad
def test_the_recipe_is_the_one_the_requirement_states(tmp_path):
    """The BOM is the same file under both groupings, until a part changes. Then the stated grouping decides."""
    d = sub(tmp_path)
    path = build(d, placement=None, bom="b.csv")
    shutil.copy(EXAMPLE / "opamp_buffer.kicad_pro", d)
    k, sch = kicad_cli.KicadCli(str(tmp_path / "k")), str(d / "opamp_buffer.kicad_sch")
    shutil.copy(k.bom(sch, group_by="Value").path, d / "b.csv")
    (d / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: A, kind: artifact.bom_current, group_by: Value}\n")
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["footprint_changed"])
    m = pl.mutations[0]
    c = fresh(pl, "a")
    m.apply(c)
    want = Path(k.bom(c.path("schematic"), group_by="Value").path).read_bytes()
    assert c.read("bom") == want and m.witness(c).state == "valid"


def test_a_distribution_version_suffix_still_reproduces_the_netlist():
    """Ubuntu's KiCad writes "Eeschema 10.0.8-10.0.8~ubuntu24.04.1"; the same release must still count as reproducing the
    committed netlist, and another release must not."""
    from circuitique.verify.mutators import _renet
    base = (Path(__file__).parent.parent / "examples" / "opamp_buffer" / "opamp_buffer.net").read_bytes()
    assert b'(tool "Eeschema 10.0.8")' in base
    suffix = base.replace(b'(tool "Eeschema 10.0.8")', b'(tool "Eeschema 10.0.8-10.0.8~ubuntu24.04.1")')
    other = base.replace(b'(tool "Eeschema 10.0.8")', b'(tool "Eeschema 10.0.1")')
    assert _renet(suffix, base) == base and _renet(other, base) != base


# ---- what a mutant changes, and selections (see selection.py)

# The untargeted plan of the fixture without KiCad, recorded with the code as it was before selections existed (seed 0).
UNTARGETED = {1: ["bom_value:C2", "bom_quantity:R9", "bom_dnp_populated:R9", "bom_mpn:C1", "bom_footprint:R9", "bom_row_missing:R9",
                  "placement_row_missing:C1", "placement_row_extra:R901", "placement_shift:C2", "placement_shift_small:C2", "placement_rot90:C1",
                  "placement_rot180:C1", "placement_side:C2", "placement_inch:all", "placement_origin:all", "control_none:none", "control_bom_order:bom",
                  "control_bom_quoting:bom", "control_netlist_layout:netlist", "control_schematic_newline:schematic", "control_board_newline:board",
                  "limit_relaxed:requirements.1.min", "limit_unit:requirements.1.max", "stimulus_value:scenarios.nominal.sources.V1.dc",
                  "binding_value:models.C1.expect_value", "requirement_deleted:S1", "evidence_old_revision:bom"],
              0: ["bom_value:C1", "bom_value:C2", "bom_value:R9", "bom_quantity:C1", "bom_quantity:C2", "bom_quantity:R9", "bom_dnp_populated:R9",
                  "bom_mpn:C1", "bom_mpn:R9", "bom_footprint:C1", "bom_footprint:C2", "bom_footprint:R9", "bom_row_missing:C1", "bom_row_missing:C2",
                  "bom_row_missing:R9", "placement_row_missing:C1", "placement_row_missing:C2", "placement_row_extra:R901", "placement_shift:C1",
                  "placement_shift:C2", "placement_shift_small:C1", "placement_shift_small:C2", "placement_rot90:C1", "placement_rot90:C2",
                  "placement_rot180:C1", "placement_rot180:C2", "placement_side:C1", "placement_side:C2", "placement_inch:all", "placement_origin:all",
                  "control_none:none", "control_bom_order:bom", "control_bom_quoting:bom", "control_netlist_layout:netlist",
                  "control_schematic_newline:schematic", "control_board_newline:board", "limit_relaxed:requirements.1.max",
                  "limit_relaxed:requirements.1.min", "limit_relaxed:requirements.2.min", "limit_unit:requirements.1.max", "limit_unit:requirements.1.min",
                  "stimulus_value:scenarios.nominal.sources.V1.dc", "binding_value:models.C1.expect_value", "requirement_deleted:S1",
                  "requirement_deleted:V1", "requirement_deleted:Z", "evidence_old_revision:netlist", "evidence_old_revision:bom",
                  "evidence_old_revision:placement", "evidence_old_revision:board", "evidence_old_revision:schematic"]}


@pytest.mark.parametrize("cap", [1, 0])
def test_an_untargeted_plan_is_what_it_was(tmp_path, no_kicad, cap):
    pl = generate(load_project(str(build(sub(tmp_path)))), workdir=str(tmp_path / "w"), cap=cap)
    assert [m.id for m in pl.mutations] == UNTARGETED[cap] and pl.selected == [] and pl.unmatched == []
    listed = {x["operator"] for x in pl.inapplicable + pl.unavailable + pl.sampled}
    assert "pin_disconnected" not in listed and all(m.selected is None for m in pl.mutations)
    assert all("subjects" not in m.info() and "scenario" not in m.info() for m in pl.mutations)     # the records do not change


def test_subjects_of_table_and_intent_mutations(plan):
    empty = {"parts": (), "pins": (), "nets": (), "pads": ()}
    assert get(plan, "bom_value:C2").subjects == {**empty, "parts": ("C2", "C4")}      # one BOM row holds C2 and C4
    assert get(plan, "placement_inch:all").subjects == {**empty, "parts": ("C1", "C2")}
    assert get(plan, "placement_row_extra:R901").subjects == {**empty, "parts": ("R901",)}
    assert get(plan, "control_none:none").subjects == empty and get(plan, "evidence_old_revision:bom").subjects == empty
    m = get(plan, "stimulus_value:scenarios.nominal.sources.V1.dc")
    assert (m.scenario, m.requirement, m.subjects) == ("nominal", None, empty)
    m = get(plan, "limit_relaxed:requirements.1.max")
    assert (m.scenario, m.requirement) == (None, "V1")
    assert get(plan, "binding_value:models.C1.expect_value").scenario is None


def test_a_selection_makes_every_matching_target(tmp_path, no_kicad):
    from circuitique.verify.selection import build as select
    p = load_project(str(build(sub(tmp_path))))
    pl = generate(p, workdir=str(tmp_path / "a"), cap=0, selection=select(["part=C1"]))
    # by hand: C1 has a BOM row of its own (value, quantity, MPN, footprint, missing row; its DNP cell is empty, so no DNP
    # mutant), a placement row (missing, two shifts, two rotations, side), and is among all the rows (inches, origin)
    assert [m.id for m in pl.mutations] == ["bom_value:C1", "bom_quantity:C1", "bom_mpn:C1", "bom_footprint:C1", "bom_row_missing:C1",
                                            "placement_row_missing:C1", "placement_shift:C1", "placement_shift_small:C1", "placement_rot90:C1",
                                            "placement_rot180:C1", "placement_side:C1", "placement_inch:all", "placement_origin:all"]
    assert all(m.selected == (0,) for m in pl.mutations)
    rec = {x["operator"]: x for x in pl.selected}
    # bom_value: three rows (C1, the C2/C4 row, R9), one matches; bom_mpn: two rows have an MPN (C1, R9)
    assert rec["bom_value"] == {"operator": "bom_value", "targets": 3, "matched": 1, "made": 1, "excluded": 2, "failed": 0}
    assert rec["bom_mpn"] == {"operator": "bom_mpn", "targets": 2, "matched": 1, "made": 1, "excluded": 1, "failed": 0}
    why = {x["operator"]: x["reason"] for x in pl.unmatched}
    assert why["bom_dnp_populated"] == "none of its 1 target(s) matches the selection" and why["value_x10"] == "kicad-cli is not available"
    assert why["requirement_deleted"] == "none of its 3 target(s) matches the selection"
    assert why["pin_disconnected"] == "kicad-cli is not available"         # a part selector makes it, if it can be made
    assert set(why) | set(rec) == {o.name for o in mutators.OPERATORS}      # every operator is accounted for


def test_the_limit_applies_to_the_matching_targets_with_the_same_seeded_choice(tmp_path, no_kicad):
    from circuitique.verify.selection import build as select
    p = load_project(str(build(sub(tmp_path))))
    pl = generate(p, workdir=str(tmp_path / "a"), cap=1, selection=select(["part=C1,C2"]))
    # every placement operator has the targets C1 and C2, and both match: one of two is chosen exactly as without a selection
    same = [m.id for m in pl.mutations if m.operator.startswith("placement_") and m.operator not in ("placement_inch", "placement_origin")]
    assert same == [i for i in UNTARGETED[1] if i.split(":")[0] in {x.split(":")[0] for x in same}] and len(same) == 6
    assert {x["operator"]: (x["matched"], x["made"]) for x in pl.selected}["bom_value"] == (2, 1)     # C1 and the C2/C4 row; one made


def test_a_selection_that_names_nothing_stops_before_anything_is_made(tmp_path, no_kicad):
    from circuitique.verify.selection import SelectionError, build as select
    p = load_project(str(build(sub(tmp_path))))
    # without kicad-cli the parts come from the netlist file, the board and the tables
    with pytest.raises(SelectionError, match="part=RF9 matches nothing in this project"):
        generate(p, workdir=str(tmp_path / "a"), selection=select(["part=RF9"]))
    pl = generate(p, workdir=str(tmp_path / "b"), selection=select(["category=design"]))      # no design operator without KiCad
    assert pl.mutations == [] and {x["operator"]: x["reason"] for x in pl.unmatched}["pin_disconnected"].startswith("made only when it is named")


def test_confirmed_subjects_of_table_mutations(plan):
    for mid, want in (("bom_value:C2", ["C2", "C4"]), ("placement_shift:C1", ["C1"]), ("placement_row_missing:C2", ["C2"]),
                      ("bom_row_missing:R9", ["R9"]), ("placement_row_extra:R901", ["R901"])):
        c = fresh(plan, safe(mid))
        get(plan, mid).apply(c)
        assert mutators.confirmed_subjects(c) == {"parts": want, "pins": [], "nets": [], "pads": []}, mid
        c.cleanup()
    c = fresh(plan, "nothing")
    assert mutators.confirmed_subjects(c) == {"parts": [], "pins": [], "nets": [], "pads": []}


# ---- where a pin connects, worked out from the drawing

EXAMPLES = EXAMPLE.parent


def kicad_nets(path: Path) -> dict:
    """net name -> [(ref, pin)] of KiCad's own netlist export (the example's committed file), read with the span parser."""
    from circuitique.verify.sexp_edit import Doc
    d = Doc(path.read_bytes())
    return {n.child("name").value(1): [(x.child("ref").value(1), x.child("pin").value(1)) for x in n.children("node")]
            for n in d.root.child("nets").children("net")}


def unexplained(sch: bytes, nets: dict) -> list:
    """Pins that KiCad puts on a net of two or more pins, but whose computed point meets no wire end, label, junction or
    other pin (the drawing would then not connect them)."""
    from collections import Counter
    from circuitique.verify.sexp_edit import Doc
    doc = Doc(sch)
    pins, items = mutators.pin_points(doc), mutators.sheet_items(doc)
    meets = {x for _, a, b in items["wires"] for x in (a, b)} | set(items["labels"]) | set(items["junctions"])
    count, where = Counter(q for _, _, q in pins), {(r, n): q for r, n, q in pins if r}
    return [p for v in nets.values() if len(v) >= 2 for p in v if p not in where or not (where[p] in meets or count[where[p]] > 1)]


def drawn_groups(sch: bytes) -> dict:
    """(ref, pin) -> a group: the pins that the drawing of one sheet connects, worked out here from its wires (a wire end on
    another wire joins them), junctions, labels (the same text joins) and power symbols (the same value joins)."""
    from circuitique.verify.sexp_edit import Doc, prop
    doc = Doc(sch)
    pins, items = mutators.pin_points(doc), mutators.sheet_items(doc)
    up: dict = {}

    def find(x):
        while up.setdefault(x, x) != x:
            x = up[x]
        return x

    def join(a, b):
        up[find(a)] = find(b)

    def on(q, a, b):      # q on the segment a-b: collinear and between
        cross = (b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0])
        return cross == 0 and min(a[0], b[0]) <= q[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= q[1] <= max(a[1], b[1])
    points = {q for _, _, q in pins} | set(items["labels"]) | set(items["junctions"]) | {x for _, a, b in items["wires"] for x in (a, b)}
    for _, a, b in items["wires"]:
        join(a, b)
        for q in points:
            if on(q, a, b) and (q in (a, b) or q in items["junctions"] or q in items["labels"] or any(q == x for _, _, x in pins)
                                or any(q in (c, d) for _, c, d in items["wires"])):
                join(q, a)
    named: dict = {}
    for q, nodes in items["labels"].items():
        named.setdefault(nodes[0].value(1), []).append(q)
    power = {prop(s, "Reference").text: prop(s, "Value").text for s in doc.root.children("symbol") if prop(s, "Reference").text.startswith("#PWR")}
    for r, _, q in pins:
        if r in power:
            named.setdefault(power[r], []).append(q)
    for qs in named.values():
        for q in qs[1:]:
            join(q, qs[0])
    return {(r, n): find(q) for r, n, q in pins if r and not r.startswith("#")}


def grouped_otherwise(sch: bytes, nets: dict) -> list:
    """KiCad's nets of two or more pins that the drawing, read with the computed pin points, does not reproduce exactly."""
    g = drawn_groups(sch)
    bad = [n for n, v in nets.items() if len(v) >= 2 and (any(p not in g for p in v) or len({g[p] for p in v}) != 1)]
    nets_of: dict = {}
    for n, v in nets.items():
        for p in v:
            if p in g:
                nets_of.setdefault(g[p], set()).add(n)
    return bad + sorted(x for ns in nets_of.values() if len(ns) > 1 for x in ns)


@pytest.mark.parametrize("name, connected", [("sensor_frontend", 42), ("opamp_buffer", 26)])
def test_every_connected_pin_meets_something_drawn(name, connected, monkeypatch):
    """KiCad's netlist export of the example (its committed file) is the reference: every pin on a net of two or more pins
    meets a wire end, label, junction or other pin at the computed point, and what the drawing joins there is that net."""
    sch, nets = (EXAMPLES / name / f"{name}.kicad_sch").read_bytes(), kicad_nets(EXAMPLES / name / f"{name}.net")
    assert sum(len(v) for v in nets.values() if len(v) >= 2) == connected
    assert unexplained(sch, nets) == [] and grouped_otherwise(sch, nets) == []
    # the comparison can fail: a mirrored symbol read as not mirrored (sensor_frontend has two, opamp_buffer none) ...
    if b"(mirror y)" in sch:
        assert unexplained(sch.replace(b"(mirror y)", b""), nets) and grouped_otherwise(sch.replace(b"(mirror y)", b""), nets)
    # ... and symbols turned the other way round (both examples have parts at 90 degrees). A two-pin part turned by half a turn
    # still meets something with both pins, so only the grouping shows it.
    monkeypatch.setattr(mutators, "_ORIENT", {**mutators._ORIENT, 90: mutators._ORIENT[270], 270: mutators._ORIENT[90]})
    assert grouped_otherwise(sch, nets)


def test_the_transform_by_hand():
    from circuitique.verify.sexp_edit import Doc
    # Device:R has pin 1 at (0, 3.81) in the library, y up. Placed at (100, 50): unturned, pin 1 is 3.81 mm above (y smaller on
    # the sheet); turned 90 degrees counter-clockwise it points left; mirrored top to bottom (mirror x) it is below; turned 90
    # and then mirrored left to right (mirror y) it points right.
    for at, mirror, want in (("100 50 0", "", (100, 46.19)), ("100 50 90", "", (96.19, 50)), ("100 50 0", "(mirror x)", (100, 53.81)),
                             ("100 50 90", "(mirror y)", (103.81, 50)), ("100 50 180", "", (100, 53.81)), ("100 50 270", "", (103.81, 50))):
        s = Doc(f'(symbol (lib_id "Device:R") (at {at}) {mirror} (unit 1))').root
        assert mutators.place(s, 0, 3.81) == mutators._pt(*want), (at, mirror)
    for bad in ('(symbol (at 1 2 45))', '(symbol (at 1 2 90) (mirror z))', '(symbol (at 1))'):
        with pytest.raises(Invalid):
            mutators.place(Doc(bad).root, 0, 0)


SHEET = """(kicad_sch (lib_symbols (symbol "Device:R" (symbol "R_1_1" (pin passive line (at 0 3.81 270) (length 1.27) (number "1"))
 (pin passive line (at 0 -3.81 90) (length 1.27) (number "2")))))
 (symbol (lib_id "Device:R") (at 100 50 0) (unit 1) (property "Reference" "R1"))
 (symbol (lib_id "Device:R") (at 120 50 0) (unit 1) (property "Reference" "R2"))
 %s)"""


def wire(a, b):
    return f"(wire (pts (xy {a[0]} {a[1]}) (xy {b[0]} {b[1]})))"


@pytest.mark.parametrize("extra, words", [
    (wire((100, 46.19), (100, 40)) + wire((100, 46.19), (90, 46.19)), "2 wires meet at R1.1"),
    (wire((100, 40), (100, 48)), "a wire passes over R1.1"),
    ('(label "X" (at 100 46.19 0))' + wire((100, 46.19), (100, 40)), "touches a label directly"),
    ("(no_connect (at 100 46.19))", "touches a no-connect flag directly"),
    ('(symbol (lib_id "Device:R") (at 100 42.38 0) (unit 1) (property "Reference" "R3"))', "touches another pin directly"),
    ("", "no wire ends at R1.1"),
    (wire((100, 46.19), (100, 40)) + '(label "Y" (at 100 45.5 0))', "something else connects within one grid step"),
    (wire((100, 46.19), (100, 40)) + wire((95, 44.92), (105, 44.92)), "would end on another wire"),
])
def test_disconnect_refuses_what_would_change_more(extra, words):
    from circuitique.verify.sexp_edit import Doc
    doc = Doc(SHEET % extra)
    with pytest.raises(Invalid, match=words):
        mutators.disconnect(doc, mutators._pt(100, 46.19), "R1.1")
    assert not doc.edited


def test_disconnect_shortens_or_deletes_the_one_wire():
    from circuitique.verify.sexp_edit import Doc
    # 6.19 mm long: the end at the pin moves 1.27 mm towards the other end, to y = 46.19 - 1.27 = 44.92
    doc = Doc(SHEET % (wire((100, 46.19), (100, 40)) + "(junction (at 100 46.19))"))
    assert mutators.disconnect(doc, mutators._pt(100, 46.19), "R1.1") == "wire of length 6.19 mm shortened by 1.27 mm"
    assert "(xy 100 44.92) (xy 100 40)" in doc.text() and "junction" not in doc.text()
    doc = Doc(SHEET % wire((90, 46.19), (100, 46.19)))      # horizontal, pin at the second end: it moves to x = 98.73
    mutators.disconnect(doc, mutators._pt(100, 46.19), "R1.1")
    assert "(xy 90 46.19) (xy 98.73 46.19)" in doc.text()
    doc = Doc(SHEET % (wire((100, 46.19), (100, 44.92)) + '(label "X" (at 100 44.92 0))'))     # one grid step long: deleted
    assert mutators.disconnect(doc, mutators._pt(100, 46.19), "R1.1") == "wire of length 1.27 mm deleted"
    assert "wire" not in doc.text() and '(label "X"' in doc.text()


@needs_kicad
def test_pin_points_agree_with_kicad_for_every_turn_and_mirror(tmp_path):
    """KiCad decides. Symbols of the example's library at every quarter turn, plain and mirrored both ways, with a label at
    the computed point of each pin: every pin must be on its own label's net. A second label sits where the other order
    (mirrored first, then turned) would put the pin, where it differs; no pin may be on such a net."""
    import xml.etree.ElementTree as ET
    from circuitique.verify.sexp_edit import Doc
    src = (EXAMPLES / "sensor_frontend" / "sensor_frontend.kicad_sch").read_text()
    top = Doc(src).root
    head, root = src[:top.child("lib_symbols").end], top.child("uuid").value(1)
    syms, n = [], 0
    for name in ("Device:R", "Connector_Generic:Conn_01x03", "Amplifier_Operational:MCP6001-OT", "Device:LED", "Diode:SS14"):
        for rot in (0, 90, 180, 270):
            for mirror in ("", "x", "y"):
                n += 1
                x, y = 30.48 + 25.4 * (n % 10), 30.48 + 25.4 * (n // 10)
                syms.append(f'(symbol (lib_id "{name}") (at {x:g} {y:g} {rot})' + (f" (mirror {mirror})" if mirror else "") +
                            f' (unit 1) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) (uuid "00000000-0000-4000-8000-{n:012d}")'
                            f' (property "Reference" "X{n}" (at {x:g} {y:g} 0) (effects (font (size 1.27 1.27))))'
                            f' (property "Value" "v" (at {x:g} {y:g} 0) (effects (font (size 1.27 1.27))))'
                            f' (instances (project "x" (path "/{root}" (reference "X{n}") (unit 1)))))')
    doc = Doc(head + "\n" + "\n".join(syms) + "\n)")
    lib = mutators.lib_pins(doc)
    turn = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}
    labels, other = [], 0
    for s in doc.root.children("symbol"):
        ref, (x0, y0, rot) = s.child("instances").child("project").child("path").child("reference").value(1), mutators.numbers(s.child("at"))
        mirror = s.child("mirror").value(1) if s.child("mirror") else ""
        for unit, style, num, px, py in lib[s.child("lib_id").value(1)]:
            if unit not in (0, 1) or style not in (0, 1):
                continue
            q = mutators.place(s, px, py)
            u, v = (-px if mirror == "y" else px), (py if mirror == "x" else -py)       # mirrored first, as seen on the sheet ...
            a, b, c, d = turn[int(rot)]
            w = mutators._pt(x0 + a * u + b * v, y0 + c * u + d * v)                   # ... then turned
            labels.append((f"A_{ref}_{num}", q))
            if w != q:
                labels.append((f"B_{ref}_{num}", w))
                other += 1
    text = head + "\n" + "\n".join(syms) + "\n" + "\n".join(
        f'(label "{name}" (at {q[0] / 1e4:g} {q[1] / 1e4:g} 0) (effects (font (size 1.27 1.27))) (uuid "10000000-0000-4000-8000-{i:012d}"))'
        for i, (name, q) in enumerate(labels)) + '\n(sheet_instances (path "/" (page "1")))\n)\n'
    (tmp_path / "turns.kicad_sch").write_text(text)
    out = kicad_cli.KicadCli(str(tmp_path / "k")).netlist(str(tmp_path / "turns.kicad_sch"), "kicadxml")
    assert out.status.value == "completed", out.message
    net = {(x.get("ref"), x.get("pin")): n.get("name").lstrip("/") for n in ET.parse(out.path).getroot().findall("./nets/net") for x in n.findall("node")}
    # 5 symbols x 4 turns x 3 mirrors; 14 pins per set of 12; the two orders differ for the mirrored ones at 90 and 270 degrees
    assert len(net) == 14 * 12 and other == 14 * 4
    assert {p: v for p, v in net.items() if v != f"A_{p[0]}_{p[1]}"} == {}


@pytest.fixture(scope="module")
def frontend(tmp_path_factory):
    """The sensor front end example (one wire at every connected pin), with pin_disconnected selected."""
    from circuitique.verify.selection import build as select
    d = tmp_path_factory.mktemp("frontend")
    shutil.copytree(EXAMPLES / "sensor_frontend", d / "p", ignore=shutil.ignore_patterns("__pycache__"))
    (d / "w").mkdir()
    return generate(load_project(str(d / "p" / "project.yaml")), workdir=str(d / "w"), cap=0, selection=select(["operator=pin_disconnected"]))


@needs_kicad
def test_pin_disconnected_is_made_for_every_connected_pin(frontend):
    ids = [m.id for m in frontend.mutations]
    # 42 pins are on nets of two or more pins (the example's netlist); every one is a target
    assert len(ids) == 42 and ids == sorted(ids) and {m.operator for m in frontend.mutations} == {"pin_disconnected"}
    m = get(frontend, "pin_disconnected:R3.2")
    assert m.subjects == {"parts": ("R3",), "pins": ("R3.2",), "nets": ("/AMP_OUT",), "pads": ()} and m.category == "design"


@needs_kicad
def test_pin_disconnected_moves_that_pin_and_only_that_pin(frontend):
    from circuitique.netlist import load_netlist
    m, c = get(frontend, "pin_disconnected:R3.2"), fresh(frontend, "r3_2")
    changed = m.apply(c)
    assert {"schematic", "netlist"} <= set(changed) and m.witness(c).state == "valid"
    # by hand: R3.2 is drawn at (143.51, 152.4) with one wire to the label AMP_OUT at (140.97, 152.4); the end at the pin moves
    # 1.27 mm towards the label, to x = 142.24
    gone, came = line_diff(c.base_file(c.path("schematic")), c.read("schematic"))
    assert gone == ["(xy 143.51 152.4) (xy 140.97 152.4)"] and came == ["(xy 142.24 152.4) (xy 140.97 152.4)"]
    now = c.read_facts()
    assert now.groups()[("R3", "2")] == {("R3", "2")} and now.groups()[("R4", "1")] == {("R4", "1"), ("U1", "1")}
    assert ("R3", "2") not in load_netlist(c.path("netlist")).connected_pins()     # the exported netlist follows
    seen = mutators.confirmed_subjects(c)
    assert seen["pins"] == ["R3.2"] and "R3" in seen["parts"] and "/AMP_OUT" in seen["nets"]


@needs_kicad
@pytest.mark.parametrize("done", ["pin_disconnected:R3.1", "pin_disconnected:R4.1", "nothing", "and a value"])
def test_pin_disconnected_witness_rejects_anything_else(frontend, done):
    claim, c = get(frontend, "pin_disconnected:R3.2"), fresh(frontend, safe("other_" + done))
    if done == "and a value":           # the claimed pin and a second change of the schematic
        claim.apply(c)
        p = Path(c.path("schematic"))
        p.write_text(p.read_text().replace('(property "Value" "10k"', '(property "Value" "12k"', 1))
        assert claim.witness(c).state == "invalid"
    elif done == "nothing":
        assert claim.witness(c).state == "equivalent"
    else:                                # another pin of the same part, or of the same net
        get(frontend, done).apply(c)
        assert claim.witness(c).state == "invalid"
    c.cleanup()


@needs_kicad
def test_pin_disconnected_refuses_pins_drawn_without_a_wire(kicad_plan):
    """The opamp example connects every pin by a label or power symbol placed on it: no pin can be disconnected alone."""
    op = next(o for o in mutators.OPERATORS if o.name == "pin_disconnected")
    targets = op.targets(kicad_plan.bench)
    assert len(targets) == 26
    for t in targets:
        c = fresh(kicad_plan, safe("pd_" + "_".join(t)))
        with pytest.raises(Invalid, match="touches (a label|another pin) directly"):
            op.build(kicad_plan.bench, t).apply(c)
        assert c.changed_files() == []
        c.cleanup()


# ---- resistors, capacitors and inductors whose reference does not say so

@pytest.mark.parametrize("ref, symbol, want", [
    ("R1", "", "R"), ("C12", "Device:R", "C"),               # where the reference says it, the reference decides (as it always did)
    ("RF1", "Device:R", "R"), ("RG1", "Device:R_Small_US", "R"), ("CG1", "Device:C_Small", "C"), ("CX1", "Device:CP", "C"),
    ("RB1", "Device:C_Polarized_Small", "C"), ("LX1", "Device:L", "L"), ("U1", "Device:L_Small", "L"),
    ("RF1", "Device:R_Potentiometer", None), ("RF1", "", None), ("RF1", "MyLib:R", None), ("D1", "Device:D", None)])
def test_passive_kind(ref, symbol, want):
    assert mutators.passive_kind(ref, {"symbol": symbol} if symbol else {}) == want


def test_a_selected_value_that_makes_no_mutant_is_reported(tmp_path, no_kicad):
    from circuitique.verify.selection import build as select
    p = load_project(str(build(sub(tmp_path))))
    pl = generate(p, workdir=str(tmp_path / "a"), cap=0, selection=select(["part=C1,R9", "operator=placement_shift"]))
    # by hand: C1 has a placement row; R9 is only in the BOM
    assert [m.id for m in pl.mutations] == ["placement_shift:C1"] and pl.unused == [{"selector": "part=R9", "reason": "no selected operator changes it"}]
    pl = generate(p, workdir=str(tmp_path / "b"), cap=1, selection=select(["part=C1,C2", "operator=placement_shift"]))
    # both rows match; the limit of one keeps C2 (the seeded choice, the same as without a selection: UNTARGETED[1]), so C1 is left out
    assert [m.id for m in pl.mutations] == ["placement_shift:C2"]
    assert pl.unused == [{"selector": "part=C1", "reason": "the limit of 1 per operator left out the 1 mutant(s) that change it"}]
    pl = generate(p, workdir=str(tmp_path / "c"), cap=0, selection=select(["net=/INP,/OUT", "operator=bom_value,placement_shift"]))
    # nets exist (netlist file, board), but no table mutant names a net
    assert pl.mutations == [] and pl.unused == [{"selector": "net=/INP", "reason": "no selected operator changes it"},
                                                {"selector": "net=/OUT", "reason": "no selected operator changes it"}]


@needs_kicad
def test_a_resistor_or_capacitor_named_otherwise_is_known_by_its_symbol(tmp_path):
    """The example with R1 and C1 renamed RF1 and CG1 (as gain resistors and a gain-leg capacitor are on real boards): their
    stock symbols Device:R and Device:C say what they are, so their values are mutated like the others'."""
    d = sub(tmp_path)
    path = build(d, board=None, bom=None, placement=None)
    sch = d / "opamp_buffer.kicad_sch"
    text = sch.read_text()
    for old, new in (("R1", "RF1"), ("C1", "CG1")):
        assert text.count(f'(property "Reference" "{old}"') == 1
        text = text.replace(f'(property "Reference" "{old}"', f'(property "Reference" "{new}"').replace(f'(reference "{old}")', f'(reference "{new}")')
    sch.write_text(text)
    shutil.copy(EXAMPLE / "opamp_buffer.kicad_pro", d)      # without it KiCad writes the path of the copy into the netlist
    shutil.copy(kicad_cli.KicadCli(str(tmp_path / "k")).netlist(str(sch)).path, d / "opamp_buffer.net")
    pl = generate(load_project(str(path)), workdir=str(tmp_path / "w"), cap=0, operators=["value_x10", "value_swap"])
    assert pl.bench.facts.parts["RF1"]["symbol"] == "Device:R" and pl.bench.facts.parts["CG1"]["symbol"] == "Device:C"
    # by hand: the example's four resistors and four capacitors, two of them renamed, sorted by reference
    assert [m.id for m in pl.mutations if m.operator == "value_x10"] == [f"value_x10:{r}" for r in ("C2", "C3", "C4", "CG1", "R2", "R3", "R4", "RF1")]
    swaps = [m.subjects["parts"] for m in pl.mutations if m.operator == "value_swap"]
    assert any("RF1" in s for s in swaps) and any("CG1" in s for s in swaps)
    assert all(mutators.passive_kind(a, pl.bench.facts.parts[a]) == mutators.passive_kind(b, pl.bench.facts.parts[b]) for a, b in swaps)
    m, c = get(pl, "value_x10:RF1"), fresh(pl, "rf1")
    assert set(m.apply(c)) == {"schematic", "netlist"} and m.witness(c).state == "valid"
    assert c.read_facts().parts["RF1"]["value"] == "100k"      # 10k times ten
