"""The verification layer's core: verdict rules, evidence identity, project loading and the runner's guarantees."""
import json
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

from circuitique.cli import main
from circuitique.model import LoadError
from circuitique.verify import quantity
from circuitique.verify.engines.base import Engine, run_process
from circuitique.verify.evidence import assess, recompute_id, snapshot
from circuitique.verify.model import Capability, EngineResult, RequirementResult, Status, Validity, Verdict, plain
from circuitique.verify.project import ProjectError, hash_path, lineage, load_project, parse_intent
from circuitique.verify.runner import outcome, run_project

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
INTENT = """
circuitique_intent: 1
requirements:
  - {id: S1, kind: structure.netlist}
  - {id: S2, kind: structure.board}
"""


@pytest.fixture
def proj(tmp_path):
    for f in ("spec.yaml", "opamp_buffer.net", "opamp_buffer.kicad_pcb", "opamp_buffer.kicad_sch"):
        shutil.copy(EXAMPLE / f, tmp_path / f)
    (tmp_path / "intent.yaml").write_text(INTENT)
    (tmp_path / "project.yaml").write_text("""
circuitique_project: 1
name: demo
intent: intent.yaml
artifacts: {spec: spec.yaml, netlist: opamp_buffer.net, board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch}
""")
    return tmp_path


class Fake(Engine):
    """An engine whose answers are given, to test what the runner accepts."""

    name = "fake"
    kinds = ("fake.x", "artifact.netlist_current")

    def __init__(self, results=(), status=Status.COMPLETED, available=True, raises=None, inputs=(), during=None):
        self.a = (results, status, available, raises, inputs, during)

    def probe(self, project=None):
        return Capability(self.name, self.a[2], "1", None, "external", self.kinds, "" if self.a[2] else "not installed")

    def run(self, ctx, reqs):
        results, status, _, raises, inputs, during = self.a
        if during:
            during()
        if raises:
            raise raises
        return EngineResult(self.name, status, "", "1", results=list(results), inputs=list(inputs))


def fake_project(proj, *extra):
    (proj / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: A, kind: fake.x}\n" + "".join(extra))
    return load_project(str(proj / "project.yaml"))


def res(verdict=Verdict.PASS, validity=Validity.VALID, status=Status.COMPLETED, rid="A", **kw):
    return RequirementResult(rid, verdict, "r", "fake", validity, status, **kw)


def only(rep, rid="A"):
    return next(r for r in rep["requirements"] if r["id"] == rid)


# ---- verdict rules

def test_pass_needs_completed_job(proj):
    rep = run_project(fake_project(proj), engines=[Fake([res()])])
    assert rep["outcome"] == "pass"


@pytest.mark.parametrize("status", [s for s in Status if s is not Status.COMPLETED])
def test_pass_is_downgraded_unless_job_completed(proj, status):
    r = only(run_project(fake_project(proj), engines=[Fake([res(status=status)])]))
    assert r["verdict"] == "not_verified" and "downgraded" in r["reason"]


@pytest.mark.parametrize("status", [s for s in Status if s is not Status.COMPLETED])
def test_pass_is_downgraded_unless_engine_completed(proj, status):
    assert only(run_project(fake_project(proj), engines=[Fake([res()], status=status)]))["verdict"] == "not_verified"


@pytest.mark.parametrize("validity", [v for v in Validity if v is not Validity.VALID])
def test_pass_is_downgraded_unless_evidence_valid(proj, validity):
    assert only(run_project(fake_project(proj), engines=[Fake([res(validity=validity)])]))["verdict"] == "not_verified"


@pytest.mark.parametrize("engine", [Fake([]), Fake([res(rid="OTHER")]), Fake(available=False), Fake(raises=ValueError("boom")),
                                    Fake(raises=LoadError("bad"))])
def test_no_answer_is_never_a_pass(proj, engine):
    rep = run_project(fake_project(proj), engines=[engine])
    assert only(rep)["verdict"] == "not_verified" and rep["outcome"] == "incomplete"


def test_two_answers_for_one_requirement_are_indeterminate(proj):
    assert only(run_project(fake_project(proj), engines=[Fake([res(), res()])]))["verdict"] == "indeterminate"


def test_unknown_kind_and_deselected_engine_are_reported(proj):
    p = fake_project(proj, "  - {id: B, kind: nobody.knows}\n")
    rep = run_project(p, engines=[Fake([res()])], only=set())
    assert only(rep)["verdict"] == "not_verified" and "not selected" in only(rep)["reason"]
    assert "no engine evaluates" in only(rep, "B")["reason"]


def test_cancelled_before_start(proj):
    ev = threading.Event()
    ev.set()
    assert only(run_project(fake_project(proj), engines=[Fake([res()])], cancel=ev))["status"] == "cancelled"


def test_file_changed_during_run_withdraws_verdicts(proj):
    p = fake_project(proj)
    rep = run_project(p, engines=[Fake([res()], during=lambda: (proj / "opamp_buffer.net").write_text("x"))])
    assert only(rep)["verdict"] == "not_verified" and rep["changed_during_run"] == ["netlist"]


def test_stale_netlist_withdraws_passes_that_rest_on_it(proj):
    p = fake_project(proj, "  - {id: CUR, kind: artifact.netlist_current}\n")
    rep = run_project(p, engines=[Fake([res(), res(Verdict.FAIL, rid="CUR")], inputs=["netlist"])])
    assert only(rep)["verdict"] == "not_verified" and only(rep)["validity"] == "stale" and rep["outcome"] == "fail"
    rep = run_project(p, engines=[Fake([res(), res(rid="CUR")], inputs=["netlist"])])
    assert only(rep)["verdict"] == "pass" and rep["lineage_warnings"] == []


def test_result_scope_limits_what_a_stale_file_withdraws(proj):
    p = fake_project(proj, "  - {id: CUR, kind: artifact.netlist_current}\n")
    rep = run_project(p, engines=[Fake([res(scope={"inputs": ["board"]}), res(Verdict.FAIL, rid="CUR")], inputs=["netlist", "board"])])
    assert only(rep)["verdict"] == "pass"


def test_unproven_lineage_is_a_warning(proj):
    rep = run_project(fake_project(proj), engines=[Fake([res()], inputs=["netlist"])])
    assert "nothing established that the netlist" in rep["lineage_warnings"][0]


@pytest.mark.parametrize("verdicts, want", [
    ([], "incomplete"), (["pass"], "pass"), (["pass", "fail"], "fail"), (["pass", "not_verified"], "incomplete"),
    (["pass", "indeterminate"], "incomplete"), (["not_applicable"], "incomplete"), (["pass", "not_applicable"], "pass"),
    (["fail", "not_verified"], "fail"),
])
def test_outcome(verdicts, want):
    assert outcome([res(Verdict(v)) for v in verdicts]) == want


# ---- evidence

def test_evidence_valid_until_any_input_changes(proj):
    p = load_project(str(proj / "project.yaml"))
    ev = run_project(p)["engines"][0]["evidence"]
    assert recompute_id(ev) == ev["id"]
    assert assess(p, ev, ev["engine_version"])[0] is Validity.VALID
    for f, word in (("opamp_buffer.net", "netlist"), ("spec.yaml", "spec"), ("intent.yaml", "intent"), ("project.yaml", "project")):
        path = proj / f
        old = path.read_text()
        path.write_text(old + "\n")
        v, why = assess(p, ev, ev["engine_version"])
        assert v is Validity.STALE and any(word in w for w in why), f
        path.write_text(old)
    assert assess(p, ev, "9.9")[0] is Validity.STALE
    assert assess(p, ev, ev["engine_version"], code="0")[0] is Validity.STALE


def test_evidence_includes_the_source_of_a_derived_input(proj):
    p = load_project(str(proj / "project.yaml"))
    ev = run_project(p)["engines"][0]["evidence"]
    (proj / "opamp_buffer.kicad_sch").write_text("changed")
    v, why = assess(p, ev, ev["engine_version"])
    assert v is Validity.STALE and why == ["schematic changed (source of an input)"]


def test_edited_evidence_record_does_not_match_its_id(proj):
    ev = run_project(load_project(str(proj / "project.yaml")))["engines"][0]["evidence"]
    ev["artifacts"]["netlist"] = "0" * 64
    assert recompute_id(ev) != ev["id"]


def test_directory_hash_sees_names_and_contents(tmp_path):
    d = tmp_path / "g"
    d.mkdir()
    (d / "a").write_text("1")
    h1 = hash_path(str(d))
    (d / ".DS_Store").write_text("x")
    assert hash_path(str(d)) == h1
    (d / "a").rename(d / "b")
    h2 = hash_path(str(d))
    (d / "b").write_text("2")
    assert len({h1, h2, hash_path(str(d))}) == 3
    assert hash_path(str(tmp_path / "none")) is None


def test_lineage():
    assert lineage("gerbers") == ["gerbers", "board", "schematic"]
    assert lineage("spec") == ["spec"]


def test_schematic_hash_covers_subsheets(tmp_path):
    from circuitique.verify.project import hash_artifact
    top, sub = tmp_path / "a.kicad_sch", tmp_path / "s" / "b.kicad_sch"
    sub.parent.mkdir()
    top.write_text('(kicad_sch (sheet (property "Sheetname" "x") (property "Sheetfile" "s/b.kicad_sch")))')
    h0 = hash_artifact("schematic", str(top))
    sub.write_text('(kicad_sch (sheet (property "Sheetfile" "../a.kicad_sch")))')      # a cycle must end
    h1 = hash_artifact("schematic", str(top))
    sub.write_text("(kicad_sch)")
    assert len({h0, h1, hash_artifact("schematic", str(top))}) == 3


# ---- project and intent loading

@pytest.mark.parametrize("text, msg", [
    ("requirements: []", "circuitique_intent"),
    ("circuitique_intent: 2", "circuitique_intent"),
    ("circuitique_intent: 1\nrequirments: []", "unknown key"),
    ("circuitique_intent: 1\nrequirements: {a: b}", "must be a list"),
    ("circuitique_intent: 1\nrequirements: [{kind: x}]", "identifier"),
    ("circuitique_intent: 1\nrequirements: [{id: A}]", "kind"),
    ("circuitique_intent: 1\nrequirements: [{id: A, kind: x}, {id: A, kind: y}]", "twice"),
    ("circuitique_intent: 1\nrequirements: [{id: A, kind: x, scenario: none}]", "not defined"),
    ("circuitique_intent: 1\nscenarios: [a]", "mapping"),
    ("circuitique_intent: 1\ncircuitique_intent: 1", "duplicate key"),
])
def test_bad_intent(proj, text, msg):
    (proj / "intent.yaml").write_text(text)
    with pytest.raises(LoadError, match=msg):
        load_project(str(proj / "project.yaml"))


@pytest.mark.parametrize("text, msg", [
    ("name: x\nartifacts: {}", "circuitique_project"), ("circuitique_project: 1\nname: x\nartifacts: {foo: a}", "unknown artifact role"),
    ("circuitique_project: 1\nname: x\nartifacts: {spec: [a]}", "expected text"), ("[]", "mapping"),
])
def test_bad_project(tmp_path, text, msg):
    (tmp_path / "p.yaml").write_text(text)
    with pytest.raises(ProjectError, match=msg):
        load_project(str(tmp_path / "p.yaml"))


def test_requirement_keeps_its_parameters():
    i = parse_intent({"circuitique_intent": "1", "scenarios": {"s": {}},
                      "requirements": [{"id": "A", "kind": "sim.voltage", "scenario": "s", "max": "5", "text": "t"}]})
    r = i.requirement("A")
    assert (r.params, r.scenario, r.text) == ({"max": "5"}, "s", "t")


# ---- quantities

@pytest.mark.parametrize("text, unit, want", [
    ("10k", "ohm", 1e4), ("2.5 V", "V", 2.5), ("1ms", "s", 1e-3), ("-3 dB", "dB", -3.0), ("5 mA", "A", 5e-3), ("1M", None, 1e6),
    ("1 MHz", "Hz", 1e6), ("0.1uF", "F", 1e-7), ("5 %", "%", 5.0), ("3 mm", "mm", 3.0), ("3 m", None, 3e-3), (7, "V", 7.0), ("1e-3", "s", 1e-3),
])
def test_quantity(text, unit, want):
    assert quantity.parse(text, "x", unit) == pytest.approx(want, rel=1e-12)


@pytest.mark.parametrize("text, unit", [("5 mA", "V"), ("abc", None), ("", None), (None, None), (True, None), ("1e999", None),
                                        ("nan", None), (float("nan"), None), ("1,5", None), ("1 k k", None), ("5 V", "dB"), ("x", "V")])
def test_bad_quantity(text, unit):
    with pytest.raises(LoadError):
        quantity.parse(text, "x", unit)


def test_plain_never_emits_bare_nan():
    assert json.loads(json.dumps(plain({"a": float("nan"), "b": [Status.FAILED, (1, 2)]}), allow_nan=False)) == {"a": "nan", "b": ["failed", [1, 2]]}


# ---- process handling

def test_run_process_outcomes():
    ok = run_process([sys.executable, "-c", "print('hi')"], timeout=20)
    assert (ok.status, ok.code, ok.out.strip()) == (Status.COMPLETED, 0, b"hi")
    assert run_process([sys.executable, "-c", "raise SystemExit(3)"], timeout=20).code == 3
    assert run_process(["/no/such/program"], timeout=5).status is Status.UNAVAILABLE
    t0 = time.monotonic()
    slow = run_process([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert slow.status is Status.TIMEOUT and time.monotonic() - t0 < 20
    ev = threading.Event()
    ev.set()
    assert run_process([sys.executable, "-c", "import time; time.sleep(60)"], timeout=50, cancel=ev).status is Status.CANCELLED


# ---- command line

def test_cli_verify_and_status(proj, capsys):
    rep = proj / "r.json"
    # the schematic is named and nothing shows that the netlist was exported from it: everything passes, the run does not
    assert main(["verify", str(proj / "project.yaml")]) == 3
    assert "nothing established" in capsys.readouterr().out
    p = proj / "project.yaml"
    p.write_text(p.read_text().replace(", schematic: opamp_buffer.kicad_sch", ""))
    assert main(["verify", str(proj / "project.yaml"), "--json", str(rep)]) == 0
    assert "Result: PASS" in capsys.readouterr().out
    assert main(["status", str(proj / "project.yaml"), str(rep)]) == 0
    (proj / "opamp_buffer.net").write_text((proj / "opamp_buffer.net").read_text().replace('"10k"', '"100k"'))
    assert main(["status", str(proj / "project.yaml"), str(rep)]) == 1
    assert "netlist changed" in capsys.readouterr().out
    assert main(["verify", str(proj / "project.yaml")]) == 1
    assert "spec '10k', netlist '100k'" in capsys.readouterr().out


def test_cli_incomplete_is_exit_3(proj):
    (proj / "intent.yaml").write_text(INTENT + "  - {id: Z, kind: not.a.kind}\n")
    assert main(["verify", str(proj / "project.yaml")]) == 3


def test_cli_refuses_to_overwrite_inputs(proj, capsys):
    assert main(["verify", str(proj / "project.yaml"), "--json", str(proj / "intent.yaml")]) == 2
    assert "refusing" in capsys.readouterr().err


def test_cli_errors(proj, capsys):
    assert main(["verify", str(proj / "nope.yaml")]) == 2
    (proj / "r.json").write_text("{}")
    assert main(["status", str(proj / "project.yaml"), str(proj / "r.json")]) == 2
    assert main(["engines"]) == 0
    assert "structural" in capsys.readouterr().out


def test_status_lists_requirements_added_since(proj, capsys):
    rep = proj / "r.json"
    main(["verify", str(proj / "project.yaml"), "--json", str(rep)])
    (proj / "intent.yaml").write_text(INTENT + "  - {id: NEW, kind: structure.netlist}\n")
    assert main(["status", str(proj / "project.yaml"), str(rep)]) == 1
    assert "run again: NEW" in capsys.readouterr().out


# ---- found by independent review

def test_requirements_changed_after_loading_are_not_judged_with_old_limits(proj):
    p = load_project(str(proj / "project.yaml"))
    (proj / "intent.yaml").write_text(INTENT + "# changed\n")
    with pytest.raises(LoadError, match="changed after it was read"):
        run_project(p)


@pytest.mark.parametrize("extra", ["compare_net_names: true", "scenario: s"])
def test_structural_requirements_take_no_parameters(proj, extra):
    (proj / "intent.yaml").write_text(f"circuitique_intent: 1\nscenarios: {{s: {{}}}}\nrequirements: [{{id: A, kind: structure.netlist, {extra}}}]\n")
    assert only(run_project(load_project(str(proj / "project.yaml"))))["verdict"] == "not_verified"


def test_not_fitted_part_is_a_difference_unless_declared(proj):
    net = proj / "opamp_buffer.net"
    s = net.read_text()
    at = s.index('(ref "C4")')
    end = s.index("\n", s.index('(value "100nF")', at))
    net.write_text(s[:end] + '\n\t\t\t(property (name "dnp"))' + s[end:])
    rep = run_project(load_project(str(proj / "project.yaml")))
    assert only(rep, "S1")["verdict"] == "fail" and "C4" in only(rep, "S1")["reason"]
    (proj / "intent.yaml").write_text(INTENT + "manufacturing: {parts: {'R1,C4': {populated: false, source: x}}}\n")
    assert only(run_project(load_project(str(proj / "project.yaml"))), "S1")["verdict"] == "pass"


def test_nothing_compared_is_not_a_pass(proj):
    s = proj / "spec.yaml"
    s.write_text(s.read_text() + "\noptions: {ignore_pins: ['*']}\n")
    assert only(run_project(load_project(str(proj / "project.yaml"))), "S1")["verdict"] == "indeterminate"


def test_structural_difference_without_a_requirement_prevents_a_pass(proj):
    (proj / "intent.yaml").write_text("circuitique_intent: 1\nrequirements: [{id: A, kind: fake.x}]\n")
    p = load_project(str(proj / "project.yaml"))
    from circuitique.verify.engines.structural import StructuralEngine
    assert run_project(p, engines=[StructuralEngine(), Fake([res()])])["outcome"] == "pass"
    (proj / "opamp_buffer.net").write_text((proj / "opamp_buffer.net").read_text().replace('"10k"', '"100k"'))
    rep = run_project(p, engines=[StructuralEngine(), Fake([res()])])
    assert rep["outcome"] == "incomplete" and "R1 value" in rep["notes"][0]


def test_not_applicable_needs_a_completed_job(proj):
    rep = run_project(fake_project(proj), engines=[Fake([res(Verdict.NOT_APPLICABLE, status=Status.FAILED)])])
    assert only(rep)["verdict"] == "not_verified"


@pytest.mark.parametrize("bad", ["pass", None])
def test_a_verdict_of_the_wrong_type_is_not_accepted(proj, bad):
    r = res()
    r.verdict = bad
    assert only(run_project(fake_project(proj), engines=[Fake([r])]))["verdict"] == "not_verified"


@pytest.mark.parametrize("change", [
    lambda d: d["requirements"][0].update(verdict="fail"), lambda d: d["engines"].clear(), lambda d: d.update(outcome="fail"),
    lambda d: d["requirements"][0]["scope"].update(x=1), lambda d: d.pop("digest"),
])
def test_an_edited_report_is_refused(proj, capsys, change):
    rep = proj / "r.json"
    main(["verify", str(proj / "project.yaml"), "--json", str(rep)])
    assert main(["status", str(proj / "project.yaml"), str(rep)]) == 0
    d = json.loads(rep.read_text())
    change(d)
    rep.write_text(json.dumps(d))
    assert main(["status", str(proj / "project.yaml"), str(rep)]) == 2
    assert "digest" in capsys.readouterr().err


def test_reports_do_not_overwrite_other_files(proj, capsys):
    (proj / "m.lib").write_text(".model D D\n")
    (proj / "notes.html").write_text("<!doctype html><p>mine")
    for out in ("m.lib", "notes.html", "opamp_buffer.kicad_pcb"):
        for opt in ("--json", "--html"):
            assert main(["verify", str(proj / "project.yaml"), opt, str(proj / out)]) == 2
    assert (proj / "m.lib").read_text() == ".model D D\n"
    for _ in range(2):      # but a report may be written again
        assert main(["verify", str(proj / "project.yaml"), "--json", str(proj / "r.json"), "--html", str(proj / "r.html")]) == 3


def test_rule_files_and_libraries_beside_the_design_are_part_of_the_evidence(proj):
    p = load_project(str(proj / "project.yaml"))
    ev = run_project(p)["engines"][0]["evidence"]
    for name in ("opamp_buffer.kicad_dru", "opamp_buffer.kicad_pro", "sym-lib-table", "fp-lib-table"):
        assert assess(p, ev, ev["engine_version"])[0] is Validity.VALID
        (proj / name).write_text("x")
        v, why = assess(p, ev, ev["engine_version"])
        assert v is Validity.STALE and any(name in w for w in why)
        (proj / name).unlink()


def test_a_swapped_program_makes_evidence_stale(proj):
    exe = proj / "tool"
    exe.write_text("1")

    class External(Fake):
        def probe(self, project=None):
            return Capability("fake", True, "1", str(exe), "external", self.kinds)
    e = External([res()])
    p = fake_project(proj)
    ev = run_project(p, engines=[e])["engines"][0]["evidence"]
    assert assess(p, ev, "1", cap=e.probe())[0] is Validity.VALID
    exe.write_text("2")
    assert "program file changed" in assess(p, ev, "1", cap=e.probe())[1][0]


@pytest.mark.parametrize("flag", ["dnp", "exclude_from_bom"])
def test_part_that_nobody_buys_or_fits_is_a_difference(proj, flag):
    net = proj / "opamp_buffer.net"
    s = net.read_text()
    end = s.index("\n", s.index('(value "100nF")', s.index('(ref "C4")')))
    net.write_text(s[:end] + f'\n\t\t\t(property (name "{flag}"))' + s[end:])
    r = only(run_project(load_project(str(proj / "project.yaml"))), "S1")
    assert r["verdict"] == "fail" and "C4" in r["reason"]
    net.write_text(s[:end] + f'\n\t\t\t(property (name "{flag}") (value "no"))' + s[end:])      # a user field of that name is not KiCad's attribute
    assert only(run_project(load_project(str(proj / "project.yaml"))), "S1")["verdict"] == "pass"


def test_restricted_placement_check_proves_nothing_about_the_whole_file(proj):
    from circuitique.verify import runner
    (proj / "pos.csv").write_text("x")
    for params, want in (("", []), (", parts: [U1]", ["placement"])):
        (proj / "intent.yaml").write_text(f"circuitique_intent: 1\nrequirements: [{{id: A, kind: mfg.placement_position{params}}}]\n")
        (proj / "project.yaml").write_text("circuitique_project: 1\nname: x\nintent: intent.yaml\nartifacts: {board: opamp_buffer.kicad_pcb, placement: pos.csv}\n")
        p = load_project(str(proj / "project.yaml"))
        assert runner._withdraw_stale(p, {"A": res(scope={"inputs": ["placement"]})}, {})[1] == want


def test_project_libraries_are_part_of_the_evidence(proj):
    (proj / "lib.pretty").mkdir()
    (proj / "lib.pretty" / "a.kicad_mod").write_text("1")
    (proj / "x.kicad_sym").write_text("1")
    (proj.parent / "shared.kicad_sym").write_text("1")
    (proj / "sym-lib-table").write_text('(sym_lib_table (lib (name "s") (type "KiCad") (uri "${KIPRJMOD}/../shared.kicad_sym")))')
    p = load_project(str(proj / "project.yaml"))
    ev = run_project(p)["engines"][0]["evidence"]
    for f in (proj / "lib.pretty" / "a.kicad_mod", proj / "x.kicad_sym", proj.parent / "shared.kicad_sym"):
        assert assess(p, ev, ev["engine_version"])[0] is Validity.VALID
        f.write_text("2")
        assert assess(p, ev, ev["engine_version"])[0] is Validity.STALE, f
        f.write_text("1")


def test_outputs_with_one_path_and_manifests_are_refused(proj, capsys):
    same = str(proj / "o.x")
    assert main(["verify", str(proj / "project.yaml"), "--json", same, "--html", same]) == 2
    man = proj / "manifest.json"
    assert main(["hash", str(proj / "spec.yaml"), "-o", str(man)]) == 0
    before = man.read_text()
    assert main(["verify", str(proj / "project.yaml"), "--json", str(man)]) == 2 and man.read_text() == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_interrupting_verify_stops_the_programs_it_started(proj, tmp_path, sig):
    import os
    import signal
    import subprocess
    home = tmp_path.parent / (tmp_path.name + "-k")
    (home / "bin").mkdir(parents=True)
    (home / "share" / "kicad" / "template").mkdir(parents=True)
    for t in ("sym-lib-table", "fp-lib-table"):
        (home / "share" / "kicad" / "template" / t).write_text(f"({t.replace('-', '_')})")
    pid = home / "pid"
    exe = home / "bin" / "kicad-cli"
    exe.write_text(f"#!{sys.executable}\nimport sys, time, os\nif sys.argv[1:] == ['version']:\n    print('10.0.8'); sys.exit(0)\n"
                   f"open({str(pid)!r} + '.tmp', 'w').write(str(os.getpid())); os.rename({str(pid)!r} + '.tmp', {str(pid)!r}); time.sleep(120)\n")
    exe.chmod(0o755)
    (proj / "intent.yaml").write_text("circuitique_intent: 1\nrequirements: [{id: A, kind: artifact.netlist_current}]\n")
    (home / "tmp").mkdir()
    env = {**os.environ, "CIRCUITIQUE_KICAD_CLI": str(exe), "TMPDIR": str(home / "tmp"),
           "PYTHONPATH": os.pathsep.join([str(Path(__file__).resolve().parent.parent / "src"), os.environ.get("PYTHONPATH", "")])}
    # SIGINT restored in the child: a shell's background job (and its children) would ignore it otherwise
    p = subprocess.Popen([sys.executable, "-m", "circuitique", "verify", str(proj / "project.yaml")], env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    for _ in range(600):
        if pid.exists():
            break
        time.sleep(0.05)
    p.send_signal(getattr(signal, sig))
    out, err = p.communicate(timeout=30)
    assert p.returncode == 3 and "Traceback" not in err and "cancelled" in out
    with pytest.raises(OSError):
        os.kill(int(pid.read_text()), 0)
    assert list((home / "tmp").iterdir()) == []


# ---- recommendations in the report (recommend.py)

def test_a_report_carries_recommendations_outside_its_digest(proj):
    from circuitique.verify import recommend
    from circuitique.verify.cli import report_text
    from circuitique.verify.evidence import report_digest
    gap = {"execution": {"state": "established"}, "scenario": {"state": "established"},
           "model": {"state": "not_established", "missing": [{"fact": "the model of U9 is not established", "how": "bind it", "withholds": "a pass"}]}}
    rep = run_project(fake_project(proj), engines=[Fake([res(Verdict.INDETERMINATE, evaluation=gap)])])
    # the keys every reader knows are all still there; recommendations and their notes are added
    assert {"format", "tool", "version", "code", "project", "outcome", "counts", "notes", "snapshot", "requirements", "engines", "findings",
            "measurements", "waveforms", "lineage_warnings", "digest"} <= set(rep)
    recs = rep["recommendations"]
    assert recs == recommend.recommend({k: v for k, v in rep.items() if not k.startswith("recommendation")}, load_project(str(proj / "project.yaml")))["recommendations"]
    # A is withheld on a model fact: one observed recommendation about it
    model = [r for r in recs if r["category"] == "incomplete_model"]
    assert len(model) == 1 and model[0]["basis"] == "observed" and model[0]["affects"]["requirements"] == ["A"]
    # advice, not evidence: the digest covers verdicts and evidence identities only, so it is the same with or without them
    bare = {k: v for k, v in rep.items() if not k.startswith("recommendation")}
    assert rep["digest"] == report_digest(bare) == report_digest({**rep, "recommendations": []})
    observed = sum(r["basis"] == "observed" for r in recs)
    assert f"  recommendations: {observed} observed in this run, {len(recs) - observed} general from the project file" in report_text(rep)
    assert "recommendations:" not in report_text(bare)        # a report written before them reads as before
