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
from circuitique.verify.engines.kicad import KicadEngine, compare_facts, fab_file, netlist_facts
from circuitique.verify.project import load_project, sheet_tree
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
    home = tmp_path.parent / (tmp_path.name + "-kicad")
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "share" / "kicad" / "template").mkdir(parents=True, exist_ok=True)
    for t in ("sym-lib-table", "fp-lib-table"):
        (home / "share" / "kicad" / "template" / t).write_text(f"({t.replace('-', '_')})")
    exe = home / "bin" / "kicad-cli"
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
    ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", "not_verified", "failed"),   # killed by a signal (abort() would hand a core
                                                                                            # dump to a Linux crash reporter that can outlast the time limit)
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
    assert sheet_tree(str(f)) == ([], ["sub.kicad_sch"])
    (tmp_path / "sub.kicad_sch").write_text('(kicad_sch (sheet (property "Sheetfile" "a.kicad_sch")))')   # a cycle must end
    assert sheet_tree(str(f)) == ([str(tmp_path / "sub.kicad_sch")], [])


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
                                                       "CON": "fail", "NET": "pass"}, {k: v["reason"] for k, v in r.items()}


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


# ---- found by independent review: ways a clean report was believed although KiCad had not looked

def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@needs_kicad
def test_real_sheet_outside_the_project_directory_is_read(tmp_path):
    """The whole circuit moved into a sheet in ../shared: KiCad must be given that sheet, not an empty one."""
    d = tmp_path / "proj"
    d.mkdir()
    p = make(d, "{id: ERC, kind: erc.clean, min_severity: error}", "{id: NET, kind: artifact.netlist_current}")
    old = (d / "opamp_buffer.kicad_sch").read_text()
    put(tmp_path / "shared" / "sub.kicad_sch", old)
    uid = re.search(r'\(uuid "([^"]+)"\)', old).group(1)
    put(d / "opamp_buffer.kicad_sch", f'''(kicad_sch (version 20250114) (generator "eeschema") (uuid "{uid}") (paper "A4")
      (sheet (at 50 50) (size 30 20) (uuid "11111111-2222-4333-8444-555555555555")
        (property "Sheetname" "S" (at 50 49 0)) (property "Sheetfile" "../shared/sub.kicad_sch" (at 50 71 0))))''')
    _, r = run(p)
    assert r["NET"]["verdict"] == "fail"          # sheet paths and net names differ, so the sheet was read
    (tmp_path / "shared" / "sub.kicad_sch").unlink()
    _, r = run(p)
    assert r["NET"]["verdict"] == r["ERC"]["verdict"] == "not_verified" and "empty" in r["ERC"]["reason"]


@needs_kicad
@pytest.mark.parametrize("dru, want", [
    ("(version 1)\n", "pass"),
    ('(version 1)\n(rule "ok" (constraint clearance (min 0.3mm)))\n', "pass"),
    ('(version 1)\n(rule "typo" (constrant clearance (min 0.1mm)))\n', "not_verified"),
    ('(version 1)\n(rule "no unit" (constraint clearance (min 0.1zz)))\n', "not_verified"),
    ('(rule "no version" (constraint clearance (min 0.1mm)))\n', "not_verified"),
    ('(version 1)\n(rule "lenient" (severity ignore) (constraint clearance (min 5mm)))\n', "indeterminate"),
])
def test_real_custom_rules_must_take_effect(tmp_path, dru, want):
    p = make(tmp_path, "{id: DRC, kind: drc.clean}")
    put(tmp_path / "opamp_buffer.kicad_dru", dru)
    _, r = run(p)
    assert r["DRC"]["verdict"] == want, r["DRC"]["reason"]


@needs_kicad
def test_real_no_project_file(tmp_path):
    p = make(tmp_path, "{id: DRC, kind: drc.clean}", "{id: ACC, kind: drc.clean, default_rules: accept}", "{id: ERC, kind: erc.clean, " + U1_WAIVER + "}")
    (tmp_path / "opamp_buffer.kicad_pro").unlink()
    _, r = run(p)
    assert [r[k]["verdict"] for k in ("DRC", "ACC", "ERC")] == ["indeterminate", "pass", "indeterminate"]


@needs_kicad
def test_real_lowered_severity_still_counts(tmp_path):
    """A short made a 'warning' in the project file is an error to a requirement about errors."""
    p = make(tmp_path, "{id: DRC, kind: drc.clean, min_severity: error}")
    pro = tmp_path / "opamp_buffer.kicad_pro"
    d = json.loads(pro.read_text())
    d["board"] = {"design_settings": {"rule_severities": {"courtyards_overlap": "warning"}}}
    pro.write_text(json.dumps(d))
    b = tmp_path / "opamp_buffer.kicad_pcb"
    s = b.read_text()
    at = {m.group(1): m for m in re.finditer(r'\(footprint "Resistor_SMD:R_0603_1608Metric"(?:(?!\(footprint ).)*?\n\t\t\(at ([^)]*)\)', s, flags=re.S)}
    spots = sorted(at)
    assert len(spots) >= 2
    m = at[spots[0]]
    b.write_text(s[:m.start(1)] + spots[1] + s[m.end(1):])      # two resistors in one place
    _, r = run(p)
    assert r["DRC"]["verdict"] == "fail"


@pytest.mark.parametrize("pro", ['{"board": {"design_settings": {"rules": {"min_clearance": "5.0"}}}}', '{"board": {"design_settings": {"rules": {"min_claerance": 5.0}}}}',
                                 '{"board": {"design_settings": {"rule_severities": {"clearance": "warn"}}}}', '{"erc": {"pin_map": [[0]]}}', '{"board": []}'])
def test_mistyped_project_settings_stop_the_check(tmp_path, monkeypatch, pro):
    p = make(tmp_path, "{id: A, kind: erc.clean}")
    (tmp_path / "opamp_buffer.kicad_pro").write_text(pro)
    monkeypatch.setenv(kicad_cli.ENV_VAR, fake_cli(tmp_path, f"open(out, 'w').write({json.dumps(json.dumps(GOOD))})"))
    _, r = run(p, only={"kicad"})
    assert r["A"]["verdict"] == "not_verified" and "silently" in r["A"]["reason"]


def test_zeroed_pin_map_is_not_a_clean_erc(tmp_path, monkeypatch):
    p = make(tmp_path, "{id: A, kind: erc.clean}", "{id: B, kind: erc.clean, accept_relaxed: true}")
    (tmp_path / "opamp_buffer.kicad_pro").write_text(json.dumps({"erc": {"pin_map": [[0] * 12] * 12}}))
    monkeypatch.setenv(kicad_cli.ENV_VAR, fake_cli(tmp_path, f"open(out, 'w').write({json.dumps(json.dumps(GOOD))})"))
    _, r = run(p, only={"kicad"})
    assert (r["A"]["verdict"], r["B"]["verdict"]) == ("indeterminate", "pass")


def test_a_waiver_needs_a_match(tmp_path):
    for w in ("{type: clearance, reason: r}", "{type: clearance, match: '', reason: r}", "{type: clearance, match: , reason: r}"):
        assert KicadEngine().validate(load_project(str(make(tmp_path, f"{{id: A, kind: drc.clean, waive: [{w}]}}"))))


@needs_kicad
def test_real_fabrication_set_that_could_not_be_compared(tmp_path):
    p = make(tmp_path, "{id: FAB, kind: artifact.fabrication_current}", arts="board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch, gerbers: fab")
    w = tmp_path / "w"
    w.mkdir()
    k = kicad_cli.KicadCli(str(w))
    fab, good = tmp_path / "fab", k.gerbers(str(tmp_path / "opamp_buffer.kicad_pcb")).path

    def verdict(change):
        shutil.rmtree(fab, ignore_errors=True)
        shutil.copytree(good, fab)
        change()
        return run(p)[1]["FAB"]["verdict"]

    def only_job():
        for f in fab.iterdir():
            if f.suffix != ".gbrjob":
                f.unlink()

    def strip():
        f = fab / "opamp_buffer-F_Cu.gtl"
        f.write_text("\n".join(ln for ln in f.read_text().splitlines() if "TF." not in ln) + "\n")

    def smuggle():
        f = fab / "opamp_buffer-F_Cu.gtl"
        f.write_text(re.sub(r"(G04 Created by KiCad[^*]*\*)", r"\1X1000000Y-1000000D03*", f.read_text()))

    def nested():
        (fab / "more").mkdir()
        (fab / "opamp_buffer-F_Cu.gtl").rename(fab / "more" / "opamp_buffer-F_Cu.gtl")
    assert verdict(lambda: None) == "pass"
    assert verdict(only_job) == "not_verified"
    assert verdict(strip) == "indeterminate" and verdict(nested) == "indeterminate"
    assert verdict(smuggle) == "fail"


def test_netlist_library_records_count():
    a = '(export (components) (libraries (library (logical "Device") (uri "a"))) (libparts (libpart (lib "Device") (part "R") (pins (pin (num "1"))))))'
    assert compare_facts(netlist_facts(a), netlist_facts(a.replace('uri "a"', 'uri "b"')))
    assert compare_facts(netlist_facts(a), netlist_facts(a.replace('num "1"', 'num "2"')))


@needs_kicad
def test_real_exchanged_fabrication_files(tmp_path):
    """Two complete, current files under each other's names: a board house goes by the name."""
    p = make(tmp_path, "{id: FAB, kind: artifact.fabrication_current}", arts="board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch, gerbers: fab")
    w = tmp_path / "w"
    w.mkdir()
    k = kicad_cli.KicadCli(str(w))
    board = str(tmp_path / "opamp_buffer.kicad_pcb")
    shutil.copytree(k.gerbers(board).path, tmp_path / "fab")
    shutil.copytree(k.drill(board).path, tmp_path / "fab", dirs_exist_ok=True)
    assert run(p)[1]["FAB"]["verdict"] == "pass"
    for a, b in (("F_Cu.gtl", "B_Cu.gbl"), ("F_Mask.gts", "B_Mask.gbs"), ("PTH.drl", "NPTH.drl")):
        fa, fb = tmp_path / "fab" / f"opamp_buffer-{a}", tmp_path / "fab" / f"opamp_buffer-{b}"
        fa.rename(tmp_path / "x")
        fb.rename(fa)
        (tmp_path / "x").rename(fb)
        r = run(p)[1]["FAB"]
        assert r["verdict"] == "fail" and "named like" in r["reason"], (a, b)
        fa.rename(tmp_path / "x")
        fb.rename(fa)
        (tmp_path / "x").rename(fb)


@needs_kicad
@pytest.mark.parametrize("rule, want", [("(constraint clearance (min 0mm))", "indeterminate"), ("(constraint track_width (min 1mil))", "indeterminate"),
                                        ("(constraint clearance (min 0.3mm))", "pass"), ("(constraint edge_clearance (min -1mm))", "indeterminate")])
def test_real_custom_rule_that_lowers_a_limit(tmp_path, rule, want):
    p = make(tmp_path, "{id: DRC, kind: drc.clean}", "{id: ACC, kind: drc.clean, accept_relaxed: true}")
    put(tmp_path / "opamp_buffer.kicad_dru", f'(version 1)\n(rule "r" {rule})\n')
    _, r = run(p)
    assert (r["DRC"]["verdict"], r["ACC"]["verdict"]) == (want, "pass"), r["DRC"]["reason"]


@needs_kicad
@pytest.mark.parametrize("where", ["../libs", "libs/deep/er", "linked"])
def test_real_libraries_outside_the_project_directory(tmp_path, where):
    """A correct design whose symbols come from a library elsewhere must not fail ERC for it."""
    d = tmp_path / "proj"
    d.mkdir()
    p = make(d, "{id: ERC, kind: erc.clean, min_severity: warning}")
    real = tmp_path / "libs" if where == "linked" else Path(os.path.normpath(d / where))
    real.mkdir(parents=True, exist_ok=True)
    if where == "linked":
        (d / "linked").symlink_to(real)
    base = Path(kicad_cli.find()).resolve().parent.parent      # macOS: the app bundle; Linux: the installation prefix
    stock = next((x for x in (base / "SharedSupport" / "symbols" / "Device.kicad_sym", base / "share" / "kicad" / "symbols" / "Device.kicad_sym")
                  if x.is_file()), None)
    if stock is None:
        pytest.skip("the stock symbol library is elsewhere on this system")
    (real / "Mine.kicad_sym").write_text(stock.read_text())
    (d / "sym-lib-table").write_text('(sym_lib_table (version 7) (lib (name "Mine") (type "KiCad") (uri "${KIPRJMOD}/' + where
                                     + '/Mine.kicad_sym") (options "") (descr "")))')
    f = d / "opamp_buffer.kicad_sch"
    f.write_text(f.read_text().replace('"Device:C"', '"Mine:C"'))
    rep, r = run(p)
    kinds = {x["kind"] for x in rep["findings"]}
    assert "erc.lib_symbol_issues" not in kinds, r["ERC"]["reason"]


def test_library_only_differences_do_not_make_a_netlist_stale(tmp_path, monkeypatch):
    p = make(tmp_path, "{id: A, kind: artifact.netlist_current}")
    text = (tmp_path / "opamp_buffer.net").read_text()
    lib = re.search(r"\(library\s*\(logical \"Device\"\)\s*\(uri \"[^\"]*\"\)\s*\)", text).group(0)
    (tmp_path / "other.net").write_text(text.replace(lib, ""))
    monkeypatch.setenv(kicad_cli.ENV_VAR, fake_cli(tmp_path, f"import shutil; shutil.copy({str(tmp_path / 'other.net')!r}, out)"))
    r = run(p, only={"kicad"})[1]["A"]
    assert r["verdict"] == "indeterminate" and "library records" in r["reason"]
