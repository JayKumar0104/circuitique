"""KiCad engine: when a report may be believed, and whether exported files still match the design."""
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest

from circuitique.verify import kicad_cli
from circuitique.verify.engines.kicad import KicadEngine, compare_facts, fab_file, missing_sheets, netlist_facts
from circuitique.verify.project import load_project
from circuitique.verify.runner import run_project

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
HAVE = kicad_cli.find() is not None and os.environ.get("CIRCUITIQUE_SKIP_KICAD") != "1"
needs_kicad = pytest.mark.skipif(not HAVE, reason="kicad-cli is not installed")
U1_WAIVER = "waive: [{type: lib_symbol_mismatch, match: U1, reason: the embedded symbol has its datasheet link removed}]"


def make(tmp_path, *reqs, arts="spec: spec.yaml, netlist: opamp_buffer.net, board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch"):
    for f in EXAMPLE.iterdir():
        if f.is_file():
            shutil.copy(f, tmp_path / f.name)
    (tmp_path / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n" + "".join(f"  - {r}\n" for r in reqs))
    (tmp_path / "project.yaml").write_text(f"circuitique_project: 1\nname: x\nintent: intent.yaml\nartifacts: {{{arts}}}\n")
    return tmp_path / "project.yaml"


def run(path, **kw):
    rep = run_project(load_project(str(path)), **kw)
    return rep, {r["id"]: r for r in rep["requirements"]}


def edit(path, old, new, count=1):
    s = path.read_text()
    assert old in s
    path.write_text(s.replace(old, new, count))


# ---- a scripted stand-in for kicad-cli: what if its answer is not what it should be?

def fake_cli(tmp_path, body):
    exe = tmp_path / "fake-kicad-cli"
    exe.write_text(f"#!{sys.executable}\nimport json, sys\na = sys.argv[1:]\nif a == ['version']:\n    print('10.0.8'); sys.exit(0)\n"
                   "out = a[a.index('-o') + 1]\n" + body)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


GOOD = {"source": "opamp_buffer.kicad_sch", "included_severities": ["error", "warning"], "ignored_checks": [], "sheets": [{"violations": []}]}


@pytest.mark.parametrize("body, verdict, status", [
    (f"open(out, 'w').write({json.dumps(json.dumps(GOOD))})", "pass", "completed"),
    ("pass", "not_verified", "malformed"),                                  # exit 0, no file
    ("open(out, 'w').close()", "not_verified", "malformed"),                # exit 0, empty file
    ("open(out, 'w').write('{')", "not_verified", "malformed"),
    ("open(out, 'w').write('{}')", "not_verified", "malformed"),
    ("open(out, 'w').write('[]')", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'sheets': []}))})", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'sheets': [{}]}))})", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'source': 'other.kicad_sch'}))})", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'included_severities': ['error']}))})", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'sheets': [{'violations': ['x']}]}))})", "not_verified", "malformed"),
    (f"open(out, 'w').write({json.dumps(json.dumps({**GOOD, 'ignored_checks': [{'key': 'pin_not_connected'}]}))})", "indeterminate", "completed"),
    (f"open(out, 'w').write({json.dumps(json.dumps(GOOD))}); sys.exit(5)", "not_verified", "failed"),
    ("sys.exit(3)", "not_verified", "failed"),
    ("import os; os.abort()", "not_verified", "failed"),
    ("import time; time.sleep(60)", "not_verified", "timeout"),
])
@pytest.mark.skipif(os.name != "posix", reason="needs an executable script")
def test_erc_report_is_believed_only_when_complete(tmp_path, monkeypatch, body, verdict, status):
    p = make(tmp_path, "{id: A, kind: erc.clean}")
    monkeypatch.setenv(kicad_cli.ENV_VAR, fake_cli(tmp_path, body))
    _, r = run(p, timeout=1.5, only={"kicad"})
    assert (r["A"]["verdict"], r["A"]["status"]) == (verdict, status), r["A"]["reason"]


def test_missing_kicad_is_unavailable(tmp_path, monkeypatch):
    p = make(tmp_path, "{id: A, kind: erc.clean}")
    monkeypatch.setenv(kicad_cli.ENV_VAR, "/no/such/kicad-cli")
    rep, r = run(p)
    assert (r["A"]["verdict"], r["A"]["status"]) == ("not_verified", "unavailable")


@pytest.mark.parametrize("req", ["{id: A, kind: erc.clean, sevrity: error}", "{id: A, kind: erc.clean, min_severity: none}",
                                 "{id: A, kind: erc.clean, waive: [{type: x}]}", "{id: A, kind: drc.connected, waive: []}",
                                 "{id: A, kind: artifact.fabrication_current, gerber_options: ['--output /x']}",
                                 "{id: A, kind: artifact.bom_current, fields: '--output'}"])
def test_bad_parameters_are_refused(tmp_path, req):
    assert KicadEngine().validate(load_project(str(make(tmp_path, req))))


@pytest.mark.parametrize("name, text", [("opamp_buffer.kicad_pro", "{"), ("opamp_buffer.kicad_pro", "[]"), ("opamp_buffer.kicad_dru", "(rule")])
def test_unreadable_rules_stop_the_check(tmp_path, monkeypatch, name, text):
    p = make(tmp_path, "{id: A, kind: erc.clean}")
    (tmp_path / name).write_text(text)
    monkeypatch.setenv(kicad_cli.ENV_VAR, fake_cli(tmp_path, f"open(out, 'w').write({json.dumps(json.dumps(GOOD))})"))
    _, r = run(p, only={"kicad"})
    assert r["A"]["verdict"] == "not_verified" and "silently" in r["A"]["reason"]


def test_missing_subsheet_is_found(tmp_path):
    f = tmp_path / "a.kicad_sch"
    f.write_text('(kicad_sch (sheet (property "Sheetname" "S") (property "Sheetfile" "sub.kicad_sch")))')
    assert missing_sheets(str(f)) == ["sub.kicad_sch"]
    (tmp_path / "sub.kicad_sch").write_text('(kicad_sch (sheet (property "Sheetfile" "a.kicad_sch")))')   # a cycle must end
    assert missing_sheets(str(f)) == []


def test_netlist_facts_ignore_header_and_node_order_only():
    a = '(export (design (date "1")) (components (comp (ref "R1") (value "1k"))) (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "R1") (pin "2")))))'
    b = '(export (design (date "2")) (components (comp (ref "R1") (value "1k"))) (nets (net (code "7") (name "A") (node (ref "R1") (pin "2")) (node (ref "R1") (pin "1")))))'
    assert compare_facts(netlist_facts(a), netlist_facts(b)) == []
    assert compare_facts(netlist_facts(a), netlist_facts(b.replace("1k", "2k"))) == [("comp", "R1", "differs")]
    assert compare_facts(netlist_facts(a), netlist_facts(b.replace('(pin "2")', '(pin "3")'))) == [("net", "A", "differs")]


def test_fab_file_normalisation():
    base = "%TF.GenerationSoftware,KiCad,Pcbnew,10.0.8*%\n%TF.CreationDate,{}*%\n%TF.FileFunction,Copper,L1,Top*%\nX1Y{}D03*\nM02*\n"
    k1, g, a = fab_file(base.format("2026-01-01", 1).encode(), "a.gtl")
    k2, _, b = fab_file(base.format("2027-01-01", 1).encode(), "b.gbr")
    _, _, c = fab_file(base.format("2027-01-01", 2).encode(), "b.gbr")
    assert (k1, g) == ("Copper,L1,Top", "KiCad,Pcbnew,10.0.8") and k1 == k2 and a == b != c


# ---- real KiCad

@needs_kicad
def test_real_clean_example(tmp_path):
    p = make(tmp_path, "{id: ERC, kind: erc.clean, " + U1_WAIVER + "}", "{id: ERC0, kind: erc.clean}", "{id: ERCE, kind: erc.clean, min_severity: error}",
             "{id: DRC, kind: drc.clean}", "{id: PAR, kind: drc.parity}", "{id: CON, kind: drc.connected}", "{id: NET, kind: artifact.netlist_current}")
    _, r = run(p)
    # the example is placed but not routed, and U1's embedded symbol differs from the library (see its DESCRIPTION.md)
    assert {k: v["verdict"] for k, v in r.items()} == {"ERC": "pass", "ERC0": "fail", "ERCE": "pass", "DRC": "pass", "PAR": "pass",
                                                       "CON": "fail", "NET": "pass"}


@needs_kicad
def test_real_schematic_change_makes_netlist_stale(tmp_path):
    p = make(tmp_path, "{id: NET, kind: artifact.netlist_current}", "{id: S, kind: structure.netlist}", "{id: PAR, kind: drc.parity}")
    edit(tmp_path / "opamp_buffer.kicad_sch", '"Value" "10k"', '"Value" "100k"')
    rep, r = run(p)
    assert r["NET"]["verdict"] == "fail" and "R1" in r["NET"]["reason"]
    assert r["PAR"]["verdict"] == "fail"
    # the netlist still equals the specification, but it no longer describes the schematic
    assert (r["S"]["verdict"], r["S"]["validity"]) == ("not_verified", "stale")


@needs_kicad
def test_real_parity_runs_when_names_differ(tmp_path):
    p = make(tmp_path, "{id: PAR, kind: drc.parity}", arts="board: opamp_buffer.kicad_pcb, schematic: other.kicad_sch")
    (tmp_path / "opamp_buffer.kicad_sch").rename(tmp_path / "other.kicad_sch")
    edit(tmp_path / "other.kicad_sch", '"Value" "10k"', '"Value" "100k"')
    _, r = run(p)
    assert r["PAR"]["verdict"] == "fail"      # kicad-cli alone reports no parity problem here


@needs_kicad
def test_real_erc_missing_connection(tmp_path):
    p = make(tmp_path, "{id: ERC, kind: erc.clean, min_severity: error}")
    sch = tmp_path / "opamp_buffer.kicad_sch"
    labels = re.findall(r'\(label "INP"', sch.read_text())
    assert len(labels) == 3                     # C3.2, R4.1, U1.3: each pin has its own label
    # renaming the label at U1.3 leaves the op-amp input alone on a net of its own
    s = sch.read_text()
    at = [m.start() for m in re.finditer(r'\(label "INP"', s)]
    verdicts = []
    for pos in at:
        sch.write_text(s[:pos] + s[pos:].replace('"INP"', '"ELSEWHERE"', 1))
        verdicts.append(run(p)[1]["ERC"]["verdict"])
    assert verdicts.count("fail") == 1          # ERC sees an undriven input; a lone passive pin is no error to it


@needs_kicad
def test_real_switched_off_rule_is_indeterminate(tmp_path):
    p = make(tmp_path, "{id: DRC, kind: drc.clean}", "{id: ACC, kind: drc.clean, accept_ignored: [courtyards_overlap]}")
    pro = tmp_path / "opamp_buffer.kicad_pro"
    d = json.loads(pro.read_text())
    d.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rule_severities", {})["courtyards_overlap"] = "ignore"
    pro.write_text(json.dumps(d))
    _, r = run(p)
    assert (r["DRC"]["verdict"], r["ACC"]["verdict"]) == ("indeterminate", "pass")


@needs_kicad
def test_real_exports_current_then_stale(tmp_path):
    p = make(tmp_path, "{id: BOM, kind: artifact.bom_current}", "{id: POS, kind: artifact.placement_current}",
             "{id: FAB, kind: artifact.fabrication_current}",
             arts="board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch, bom: bom.csv, placement: pos.csv, gerbers: fab")
    w = tmp_path / "w"
    w.mkdir()
    k = kicad_cli.KicadCli(str(w))
    board, sch = str(tmp_path / "opamp_buffer.kicad_pcb"), str(tmp_path / "opamp_buffer.kicad_sch")
    shutil.copy(k.bom(sch).path, tmp_path / "bom.csv")
    shutil.copy(k.positions(board).path, tmp_path / "pos.csv")
    shutil.copytree(k.gerbers(board).path, tmp_path / "fab")
    shutil.copytree(k.drill(board).path, tmp_path / "fab", dirs_exist_ok=True)
    _, r = run(p)
    assert {x: r[x]["verdict"] for x in r} == {"BOM": "pass", "POS": "pass", "FAB": "pass"}, r
    edit(tmp_path / "opamp_buffer.kicad_sch", '"Value" "10k"', '"Value" "12k"')
    s = Path(board).read_text()
    new = re.sub(r'(\(footprint "Resistor_SMD:R_0603_1608Metric".*?\(at )(\S+)', lambda m: f"{m.group(1)}{float(m.group(2)) + 1:g}", s, count=1, flags=re.S)
    assert new != s
    Path(board).write_text(new)
    _, r = run(p)
    assert {x: r[x]["verdict"] for x in r} == {"BOM": "fail", "POS": "fail", "FAB": "fail"}
    assert "R1" in r["BOM"]["reason"] and re.search(r"row R\d", r["POS"]["reason"])


@needs_kicad
def test_real_inputs_are_not_modified(tmp_path):
    p = make(tmp_path, "{id: ERC, kind: erc.clean}", "{id: DRC, kind: drc.clean}", "{id: PAR, kind: drc.parity}", "{id: NET, kind: artifact.netlist_current}")
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    run(p)
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before
