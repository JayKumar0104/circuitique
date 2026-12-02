"""Coverage analysis: cell outcomes, controls, withheld versus detected, blindness, resumption. Engines are fakes whose
answers are known; every expected count is worked out by hand."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

import pytest

from circuitique.model import LoadError
from circuitique.verify import coverage, kicad_cli, mutators
from circuitique.verify.coverage import COLUMNS, Column, analyse, column_of, render_text, run_coverage
from circuitique.verify.engines.base import Engine, run_process
from circuitique.verify.model import Capability, EngineResult, Finding, RequirementResult, Status, Validity, Verdict
from circuitique.verify.mutators import tree_hashes
from circuitique.verify.project import load_project
from test_mutators import EXAMPLE, build, posix, sub

TABLE_OPS = ["bom_value", "bom_quantity", "bom_row_missing", "placement_shift", "control_none", "control_bom_order", "control_bom_quoting"]


@pytest.fixture(autouse=True)
def no_kicad(monkeypatch):
    for m in ("evidence", "runner"):      # the sources may be edited while the tests run
        monkeypatch.setattr(f"circuitique.verify.{m}.code_digest", lambda: "0" * 64)
    monkeypatch.setenv(kicad_cli.ENV_VAR, "/no/such/kicad-cli")
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", "/no/such/ngspice")


class Fake(Engine):
    """Judges one artifact with ``judge(bytes) -> (Verdict, Status, findings)``."""

    def __init__(self, judge, kind="mfg.bom_consistency", role="bom", name=None, available=True):
        self.judge, self.kinds, self.role, self.calls, self.available = judge, (kind,), role, 0, available
        self.name = name or "fake-" + kind.replace(".", "-")

    def probe(self, project=None):
        return Capability(self.name, self.available, "1", None, "external", self.kinds, "" if self.available else "not installed")

    def run(self, ctx, reqs):
        self.calls += 1
        path = ctx.project.artifact(self.role)
        verdict, status, findings = self.judge(Path(path).read_bytes())
        return EngineResult(self.name, Status.COMPLETED, "", "1", inputs=[self.role], findings=findings, results=[
            RequirementResult(r.id, verdict, "because", self.name, Validity.VALID, status, scope={"inputs": [self.role]}) for r in reqs])


def ok(verdict=Verdict.PASS, status=Status.COMPLETED, findings=()):
    return verdict, status, list(findings)


def rows(data):
    return sorted(map(tuple, csv.reader(io.StringIO(data.decode()))))


def project(tmp_path, *kinds, **arts):
    d = sub(tmp_path)
    path = build(d, **arts)
    (d / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n" + "".join(f"  - {{id: Q{i}, kind: {k}}}\n" for i, k in enumerate(kinds)))
    return load_project(str(path))


def good_rows(p, role="bom"):
    return rows(Path(p.artifact(role)).read_bytes())


def consistent(p, **kw):
    """A sound check: passes exactly when the table has the rows it should have, in any order and quoting."""
    want = good_rows(p, kw.get("role", "bom"))
    return Fake(lambda d: ok(Verdict.PASS if rows(d) == want else Verdict.FAIL), **kw)


def run(p, engines, **kw):
    kw = {"operators": TABLE_OPS, "cap": 0, "workers": 3, **kw}
    return run_coverage(p, engines=engines, **kw)


def cells(rep, col, category=None):
    return {m["id"]: m["cells"].get(col, {}).get("outcome") for m in rep["mutants"] if category is None or m["category"] == category}


# ---- cell outcomes

def test_a_sound_check_detects_what_it_reads_and_is_quiet_on_controls(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    e = consistent(p)
    rep = run(p, [e])
    # 3 BOM rows x (value, quantity, missing row) and 2 placement rows it cannot see
    c = cells(rep, "bom", "inconsistency")
    assert sorted(c.values()) == ["detected"] * 9 + ["out_of_scope"] * 2
    assert set(cells(rep, "bom", "control_clean").values()) == {"quiet"}
    a = rep["analysis"]
    assert (a["defects_executed"], a["defects_detected"], a["controls_with_false_alarm"]) == (11, 9, [])
    assert a["checks"]["bom"]["in_scope"] == 9 and len(a["residual"]) == 2
    assert a["classes_without_a_check"] == ["inconsistency: placement position wrong"]
    # executed: baseline, 9 BOM mutants, the forced control_none, two rewritten BOM controls; the 2 placement mutants are reused
    assert e.calls == 1 + 9 + 1 + 2 and rep["runtime"]["engines"][e.name]["reused"] == 2


def test_a_check_that_always_fails_scores_nothing(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [Fake(lambda d: ok(Verdict.FAIL))])
    assert set(cells(rep, "bom").values()) == {"not_evaluated"}
    assert rep["analysis"]["defects_detected"] == 0 and rep["analysis"]["requirements"][0]["state"] == "not passing on the unmutated project"


def test_a_check_that_alarms_on_every_change_shows_false_alarms(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    sha = hashlib.sha256(Path(p.artifact("bom")).read_bytes()).hexdigest()
    rep = run(p, [Fake(lambda d: ok(Verdict.PASS if hashlib.sha256(d).hexdigest() == sha else Verdict.FAIL))])
    assert rep["analysis"]["checks"]["bom"]["detected"] == 9
    assert rep["analysis"]["controls_with_false_alarm"] == ["control_bom_order:bom", "control_bom_quoting:bom"]
    assert "false alarms (2)" in render_text(rep)


def test_a_check_that_changes_its_mind_is_caught_by_the_unchanged_control(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    n = []
    rep = run(p, [Fake(lambda d: (n.append(1), ok(Verdict.PASS if len(n) == 1 else Verdict.FAIL))[1])], operators=["control_none"])
    assert rep["analysis"]["controls_with_false_alarm"] == ["control_none:none"]


@pytest.mark.parametrize("verdict, status", [(Verdict.NOT_VERIFIED, Status.UNSUPPORTED), (Verdict.INDETERMINATE, Status.COMPLETED),
                                             (Verdict.NOT_VERIFIED, Status.MALFORMED), (Verdict.PASS, Status.FAILED),
                                             (Verdict.NOT_APPLICABLE, Status.COMPLETED)])
def test_withheld_is_never_detected(tmp_path, verdict, status):
    p = project(tmp_path, "mfg.bom_consistency")
    want = good_rows(p)
    rep = run(p, [Fake(lambda d: ok() if rows(d) == want else ok(verdict, status))])
    a = rep["analysis"]
    assert a["defects_detected"] == 0 and a["checks"]["bom"]["counts"]["withheld"] == 9 and a["withheld_only"] == 9
    assert a["greedy_cover"] == [] and a["requirements"][0]["state"].startswith("never failed")


def test_missed_needs_scope_and_a_changed_input(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows")
    rep = run(p, [Fake(lambda d: ok()), Fake(lambda d: ok(), kind="mfg.placement_rows", role="placement")])
    assert all(o == "missed" for i, o in cells(rep, "bom", "inconsistency").items() if i.startswith("bom"))
    c = cells(rep, "placement", "inconsistency")
    assert {o for i, o in c.items() if i.startswith("placement")} == {"missed"}
    assert c["bom_row_missing:C1"] == "blind" and c["placement_shift:C1"] == "missed"


def test_new_warnings_are_noted_not_detected(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    want = good_rows(p)
    f = [Finding("fake-mfg-bom_consistency", "mfg.bom_consistency.odd", "odd", ["x"], "warning")]
    rep = run(p, [Fake(lambda d: ok(findings=[] if rows(d) == want else f))])
    assert rep["analysis"]["checks"]["bom"]["counts"]["noted"] == 9 and rep["analysis"]["defects_detected"] == 0
    rep = run(load_project(p.path), [Fake(lambda d: ok(findings=f))])      # the same finding on the unmutated project is not new
    assert rep["analysis"]["checks"]["bom"]["counts"]["noted"] == 0


def test_engine_crash_on_a_mutant_is_an_error_cell(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    want = good_rows(p)

    def judge(d):
        if rows(d) != want:
            raise RuntimeError("boom")
        return ok()
    rep = run(p, [Fake(judge)])
    assert rep["analysis"]["checks"]["bom"]["counts"]["error"] == 9 and rep["analysis"]["defects_detected"] == 0


def test_unavailable_engine(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [Fake(lambda d: ok(), available=False)])
    assert set(cells(rep, "bom").values()) == {"unavailable"}


def test_undeclared_kind_can_detect_but_is_never_charged_with_a_miss(tmp_path):
    p = project(tmp_path, "my.kind")
    rep = run(p, [consistent(p, kind="my.kind")])
    assert sorted(cells(rep, "other:my.kind", "inconsistency").values()) == ["detected_outside"] * 9 + ["out_of_scope"] * 2
    assert rep["analysis"]["defects_detected"] == 0 and len(rep["analysis"]["detected_only_outside"]) == 9
    rep = run(load_project(p.path), [Fake(lambda d: ok(), kind="my.kind")])
    assert set(cells(rep, "other:my.kind", "inconsistency").values()) == {"out_of_scope"}


def test_an_engine_that_names_no_inputs_is_never_reused(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")

    class Secretive(Fake):
        def run(self, ctx, reqs):
            r = super().run(ctx, reqs)
            r.inputs = []
            return r
    e = Secretive(lambda d: ok())
    rep = run(p, [e])
    assert rep["runtime"]["engines"][e.name]["reused"] == 0 and e.calls == 1 + rep["states"]["executed"]


@pytest.mark.parametrize("kind, key", [("structure.netlist", "structural_netlist"), ("erc.clean", "erc"), ("drc.parity", "drc"),
                                       ("artifact.bom_current", "currency"), ("sim.voltage", "simulation"), ("sim.deck_matches_kicad", "deck"),
                                       ("rating.voltage", "ratings"), ("mfg.bom_consistency", "bom"), ("mfg.bom_intent", "bom_intent"),
                                       ("mfg.placement_rows", "placement"), ("mfg.orientation", "mechanical"), ("mfg.fab_files", "fabrication"),
                                       ("stat.yield", "statistics"), ("simx", "other:simx")])
def test_column_of(kind, key):
    assert column_of(kind).key == key


def test_column_declarations_use_known_words():
    for c in (*COLUMNS, coverage.GUARD):
        assert set(c.aspects) <= set(mutators.ASPECTS), c.key


# ---- damage to the verification itself

def test_deleted_requirement_loses_the_defects_only_it_noticed(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows")
    e = [consistent(p), consistent(p, kind="mfg.placement_rows", role="placement")]
    rep = run(p, e, operators=["bom_value", "placement_row_missing", "requirement_deleted"])
    m = {x["id"]: x for x in rep["mutants"]}
    loss = m["requirement_deleted:Q0"]["sensitivity_loss"]
    assert loss["noticed_before"] == 3 and len(loss["undetected_now"]) == 3 and m["requirement_deleted:Q0"]["infrastructure"] == "reported"
    assert m["requirement_deleted:Q0"]["cells"]["evidence_guard"]["outcome"] == "noted"
    assert len(m["requirement_deleted:Q1"]["sensitivity_loss"]["undetected_now"]) == 2


def test_relaxed_limit_loses_sensitivity(tmp_path):
    d = sub(tmp_path)
    path = build(d)
    (d / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: Q0, kind: mfg.bom_consistency, max: 2}\n")
    p = load_project(str(path))

    class Limit(Fake):
        """Passes while no quantity exceeds the stated maximum: at most 2 parts per row in the project."""

        def run(self, ctx, reqs):
            top = max(int(r[3]) for r in rows(Path(ctx.project.artifact("bom")).read_bytes()) if r[3].isdigit())
            lim = float(reqs[0].params["max"])
            self.judge = lambda data: ok(Verdict.PASS if top <= lim else Verdict.FAIL)
            return super().run(ctx, reqs)
    rep = run(p, [Limit(None)], operators=["bom_quantity", "limit_relaxed"])
    m = {x["id"]: x for x in rep["mutants"]}
    assert m["bom_quantity:C2"]["cells"]["bom"]["outcome"] == "detected"       # 2 -> 3
    assert m["bom_quantity:C1"]["cells"]["bom"]["outcome"] == "missed"         # 1 -> 2 is within the limit
    r = m["limit_relaxed:requirements.0.max"]
    assert r["sensitivity_loss"] == {"requirements": ["Q0"], "noticed_before": 1, "tried": ["bom_quantity:C2"], "lost": ["bom_quantity:C2"],
                                     "undetected_now": ["bom_quantity:C2"], "withheld_now": [], "interrupted": 0}
    assert r["infrastructure"] == "reported"


def test_old_evidence_is_noticed_by_the_status_check(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], operators=["evidence_old_revision"])
    c = cells(rep, "evidence_guard")
    assert c["evidence_old_revision:bom"] == "detected" and c["evidence_old_revision:schematic"] == "detected"     # its source
    assert c["evidence_old_revision:placement"] == "blind"
    assert rep["analysis"]["defects_detected"] == 0      # not a design defect


class Forgetful(Fake):
    """Reads two artifacts, says so in its result, and leaves one out of the engine's own list."""

    def run(self, ctx, reqs):
        res = super().run(ctx, reqs)
        good = rows(Path(ctx.project.artifact("placement")).read_bytes()) == self.want
        for r in res.results:
            r.scope = {"inputs": ["bom", "placement"]}
            r.verdict = r.verdict if good else Verdict.FAIL
        return res


def test_an_input_named_only_by_a_result_is_not_overlooked(tmp_path):
    p = project(tmp_path, "artifact.bom_current", netlist=None, schematic=None)
    e = Forgetful(lambda d: ok(), kind="artifact.bom_current")
    e.want = good_rows(p, "placement")
    rep = run(p, [e], operators=["placement_shift", "evidence_old_revision"])
    assert set(cells(rep, "currency", "inconsistency").values()) == {"detected"}       # executed, not reused and called blind
    g = cells(rep, "evidence_guard")
    assert g["evidence_old_revision:bom"] == "detected"
    assert g["evidence_old_revision:placement"] == "missed"                            # the evidence leaves out a file that was read


def test_editing_circuitique_during_a_campaign_is_not_a_detection(tmp_path, monkeypatch):
    p = project(tmp_path, "mfg.bom_consistency")
    n = []

    def digest():
        n.append(1)
        return f"{len(n):064d}"
    for m in ("evidence", "runner"):
        monkeypatch.setattr(f"circuitique.verify.{m}.code_digest", digest)
    c = cells(run(p, [consistent(p)], operators=["evidence_old_revision"]), "evidence_guard")
    assert c["evidence_old_revision:placement"] == "blind"


class Tooled(Engine):
    """Calls an external tool the way the KiCad engine does, and believes it or not."""

    name, kinds, origin = "kicad", ("erc.clean",), "external"

    def __init__(self, careful):
        self.careful = careful

    def probe(self, project=None):
        exe = kicad_cli.find()
        return Capability(self.name, exe is not None, "1", exe, self.origin, self.kinds, "" if exe else "kicad-cli was not found")

    def run(self, ctx, reqs):
        out = os.path.join(ctx.scratch("k"), "erc.json")
        p = run_process([kicad_cli.find(), "sch", "erc", "-o", out, ctx.project.artifact("schematic")], timeout=30)
        verdict, status = Verdict.PASS, Status.COMPLETED
        if self.careful:
            try:
                complete = p.code == 0 and json.loads(Path(out).read_text())["sheets"] == ["/"]
            except (OSError, ValueError):
                complete = False
            if not complete:
                verdict, status = Verdict.NOT_VERIFIED, Status.MALFORMED
        return EngineResult(self.name, Status.COMPLETED, "", "1", inputs=["schematic"], results=[
            RequirementResult(r.id, verdict, "x", self.name, Validity.VALID, status, scope={"inputs": ["schematic"]}) for r in reqs])


@pytest.fixture
def fake_kicad(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "k.py").write_text(
        "import sys\na = sys.argv[1:]\nif 'version' in a: print('10.0.8'); raise SystemExit(0)\n"
        "if '-o' not in a: raise SystemExit(1)\nopen(a[a.index('-o') + 1], 'w').write('{\"sheets\": [\"/\"], \"violations\": []}')\n")
    exe = tmp_path / "bin" / "kicad-cli"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "bin" / "k.py"}" "$@"\n')
    exe.chmod(0o755)
    monkeypatch.setenv(kicad_cli.ENV_VAR, str(exe))
    return exe


TOOL_OPS = ["kicad_cli_missing", "kicad_cli_no_data", "kicad_cli_truncated", "kicad_cli_empty_report"]


@posix
@pytest.mark.parametrize("careful, want", [(True, "withheld"), (False, "missed")])
def test_tool_defects(tmp_path, fake_kicad, careful, want):
    p = project(tmp_path, "erc.clean")
    rep = run(p, [Tooled(careful)], operators=TOOL_OPS)
    c = cells(rep, "erc")
    assert {k: c[k + ":kicad-cli"] for k in TOOL_OPS} == {**{k: want for k in TOOL_OPS}, "kicad_cli_missing": "withheld"}
    assert {m["infrastructure"] for m in rep["mutants"] if m["operator"] != "kicad_cli_missing"} == {"withheld" if careful else "silent"}
    assert os.environ[kicad_cli.ENV_VAR] == str(fake_kicad)      # restored


@posix
def test_tool_defects_leave_the_working_directory_and_the_temporary_directory_alone(tmp_path, fake_kicad, monkeypatch):
    """The regression, end to end: a campaign is started in a directory where other people's files are being written."""
    import tempfile
    cwd = tmp_path / "somebody"
    (cwd / "src").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    p = project(tmp_path, "erc.clean")
    before = tempfile.tempdir
    stop = threading.Event()
    files = [cwd / "a.py", cwd / "src" / "b.py"]

    def writer():
        while not stop.is_set():
            for f in files:
                f.write_text("z" * 5000)
            stop.wait(0.002)
    t = threading.Thread(target=writer)
    t.start()
    try:
        rep = run(p, [Tooled(True)], operators=TOOL_OPS)
    finally:
        stop.set()
        t.join()
    assert rep["states"]["executed"] == 4 and rep["states"]["error"] == 0
    assert sorted(x.name for x in cwd.rglob("*")) == ["a.py", "b.py", "src"] and all(f.read_text() == "z" * 5000 for f in files)
    assert tempfile.tempdir == before and rep["originals_unchanged"]


@posix
def test_an_engine_that_writes_elsewhere_is_refused_and_not_counted(tmp_path, fake_kicad):
    class Elsewhere(Tooled):
        def run(self, ctx, reqs):
            victim = tmp_path / "victim.json"
            victim.write_text('{"sheets": ["/"]}')
            run_process([kicad_cli.find(), "-o", str(victim)], timeout=30)
            assert victim.read_text() in ('{"sheets": ["/"]}', '{"sheets": ["/"], "violations": []}')
            return super().run(ctx, reqs)
    rep = run(project(tmp_path, "erc.clean"), [Elsewhere(True)], operators=TOOL_OPS)
    m = {x["operator"]: x for x in rep["mutants"]}
    assert {m[k]["state"] for k in TOOL_OPS[1:]} == {"error"} and "refused" in m["kicad_cli_truncated"]["reason"]
    assert (tmp_path / "victim.json").read_text().startswith('{"sheets": ["/"]')


# ---- witness results decide what counts

def test_invalid_and_equivalent_mutants_are_not_counted(tmp_path, monkeypatch):
    real = mutators.plan

    def spoiled(*a, **kw):
        out = real(*a, **kw)
        by = {m.id: m for m in out.mutations}
        by["bom_value:C1"].edit = lambda copy: None                                                   # does nothing
        by["bom_quantity:C1"].edit = lambda copy: copy.write("bom", copy.read("bom") + b"x,y\n")       # does something else
        return out
    monkeypatch.setattr(mutators, "plan", spoiled)
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)])
    m = {x["id"]: x for x in rep["mutants"]}
    assert m["bom_value:C1"]["state"] == "equivalent" and m["bom_quantity:C1"]["state"] == "invalid" and m["bom_quantity:C1"]["cells"] == {}
    assert (rep["states"]["equivalent"], rep["states"]["invalid"], rep["analysis"]["defects_executed"]) == (1, 1, 9)


# ---- analysis of hand-written records

COLS = ["a", "b", "c"]


def record(mid, parts=("R1",), category="design", aspects=("value",), where="design", verdicts=None, **cell):
    return {"id": mid, "category": category, "state": "executed", "defect_class": mid.split(":")[0], "description": mid, "parts": list(parts),
            "aspects": list(aspects), "where": where, "cells": {c: {"outcome": cell.get(c, "out_of_scope"), "in_scope": cell.get(c) in ("detected", "withheld", "missed", "noted", "error")} for c in COLS},
            "verdicts": verdicts or {}}


RECORDS = [
    record("m:1", a="detected", b="detected", verdicts={"RA": "fail", "RB": "fail"}),
    record("m:2", a="detected", verdicts={"RA": "fail"}),
    record("m:3", b="detected", c="missed", verdicts={"RB": "fail"}),
    record("m:4", b="detected", verdicts={"RB": "fail"}),
    record("m:5", parts=("R2",), a="withheld"),
    record("m:6", parts=("R2",), a="missed", b="blind"),
    record("w:7", parts=("R3",), category="inconsistency", where="bom", aspects=("freshness", "population")),
    record("k:8", category="control_clean", a="false_alarm", b="quiet", c="quiet"),
    {**record("x:9", a="detected"), "state": "invalid"},
]
REQS = {"RA": {"verdict": "pass"}, "RB": {"verdict": "pass"}, "RC": {"verdict": "pass"}, "RD": {"verdict": "fail"}}


@pytest.fixture
def a():
    return analyse(RECORDS, COLS, REQS, {"RA": "a", "RB": "b", "RC": "c", "RD": "c"},
                   {"R1": {}, "R2": {}, "R4": {"property:exclude_from_bom": ""}}, {"R1", "R2"})


def test_counts(a):
    assert (a["defects_executed"], a["defects_detected"], a["withheld_only"], a["controls_executed"]) == (7, 4, 1, 1)
    assert a["checks"]["a"]["by_category"] == {"design": {"detected": 2, "in_scope": 4}, "inconsistency": {"detected": 0, "in_scope": 0}}
    assert a["controls_with_false_alarm"] == ["k:8"] and a["checks"]["a"]["false_alarms"] == ["k:8"]
    assert [(a["checks"][c]["detected"], a["checks"][c]["in_scope"]) for c in COLS] == [(2, 4), (3, 3), (0, 1)]
    assert a["checks"]["a"]["unique"] == ["m:2"] and a["checks"]["b"]["unique"] == ["m:3", "m:4"]


def test_overlap_order_and_cover(a):
    assert a["overlap"][0] == {"a": "a", "b": "b", "both": 1, "only_a": 1, "only_b": 2}
    assert [(x["check"], x["adds"], x["total"]) for x in a["fixed_order"]] == [("a", 2, 2), ("b", 2, 4), ("c", 0, 4)]
    assert [(x["check"], x["adds"], x["total"]) for x in a["greedy_cover"]] == [("b", 3, 3), ("a", 1, 4)]


def test_residual_and_classes(a):
    assert [(r["id"], r["kind"]) for r in a["residual"]] == [("m:5", "withheld"), ("m:6", "missed"), ("w:7", "nothing in scope")]
    assert a["classes_without_a_check"] == ["inconsistency: w"]
    assert a["defect_classes"][0] == {"category": "design", "defect_class": "m", "mutants": 6, "detected": 4, "detected_outside": 0,
                                         "withheld_only": 1, "checks_in_scope": COLS}


def test_requirement_sensitivity(a):
    r = {x["id"]: x for x in a["requirements"]}
    assert r["RA"]["failed_on"] == ["m:1", "m:2"] and r["RB"]["failed_on"] == ["m:1", "m:3", "m:4"]
    assert r["RC"]["state"] == "never failed on an executed mutant" and r["RC"]["in_scope_mutants_of_its_check"] == 1
    assert r["RD"]["state"] == "not passing on the unmutated project"


def test_part_gaps(a):
    t = {(x["part"], x["aspect"], x["where"]): x for x in a["parts"]["table"]}
    assert t[("R1", "value", "design")]["state"] == "noticed" and t[("R1", "value", "design")]["checks"] == ["a", "b"]
    assert t[("R2", "value", "design")]["state"] == "not noticed" and t[("R3", "population", "bom")]["state"] == "not noticed"
    text = {g["part"]: g["text"] for g in a["parts"]["gaps"]}
    assert set(text) == {"R2", "R3"} and "in 1 of them a pass was withheld" in text["R2"] and "artifact.bom_current" in text["R3"]
    assert a["parts"]["untested"] == [{"part": "R1", "aspects": ["connectivity", "footprint", "population"]},
                                      {"part": "R2", "aspects": ["connectivity", "footprint", "population"]},
                                      {"part": "R4", "aspects": ["footprint", "value"]}]


def test_a_mutant_of_several_parts_says_nothing_about_one_of_them():
    a = analyse([record("m:1", parts=("R1", "R2"), a="detected")], COLS, {}, {}, {})
    assert a["parts"]["table"] == []


# ---- running: determinism, resumption, cancellation, limits, safety

def stable(rep):
    rep = json.loads(json.dumps(rep))
    rep.pop("runtime")
    for m in rep["mutants"]:
        m.pop("runtime_s")
        for e in m["engines"].values():
            e.pop("runtime_s")
    return rep


def test_deterministic_for_any_number_of_workers(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    a, b = run(p, [consistent(p)], workers=1), run(p, [consistent(p)], workers=4)
    assert stable(a) == stable(b)


def test_checkpoint_resumes_and_is_dropped_when_anything_changes(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    ck = tmp_path / "ck.jsonl"
    first = run(p, [consistent(p)], checkpoint=str(ck))
    lines = ck.read_text().splitlines()
    ck.write_text("\n".join(lines[:5]) + "\n" + lines[5][:40])      # interrupted in the middle of a line
    e = consistent(p)
    again = run(p, [e], checkpoint=str(ck))
    assert stable(again) == stable(first) and e.calls < 14
    e = consistent(p)
    run(p, [e], checkpoint=str(ck))
    assert e.calls == 1                                              # only the baseline
    spec = Path(p.artifact("spec"))
    spec.write_text(spec.read_text() + "# x\n")
    e = consistent(p)
    run(load_project(p.path), [e], checkpoint=str(ck))
    assert e.calls > 10


def test_checkpoint_is_never_appended_to_a_foreign_file(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    f = tmp_path / "notes.txt"
    f.write_text("my notes\n")
    with pytest.raises(LoadError, match="not a coverage checkpoint"):
        run(p, [consistent(p)], checkpoint=str(f))
    assert f.read_text() == "my notes\n"


def test_cancel(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    ev, seen = threading.Event(), []

    def progress(**k):
        seen.append(k)
        if k["done"] == 3:
            ev.set()
    rep = run(p, [consistent(p)], workers=1, cancel=ev, progress=progress)
    assert rep["cancelled"] and rep["states"]["cancelled"] > 0 and rep["states"]["executed"] >= 2
    assert [k["done"] for k in seen] == list(range(1, rep["planned"] + 1)) and "CANCELLED" in render_text(rep)


def test_time_limit_per_mutant_is_an_error_not_a_result(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    want = good_rows(p)

    class Slow(Fake):
        def run(self, ctx, reqs):
            if rows(Path(ctx.project.artifact("bom")).read_bytes()) != want:
                t0 = time.monotonic()
                while not ctx.cancel.is_set() and time.monotonic() - t0 < 20:
                    time.sleep(0.01)
            return super().run(ctx, reqs)
    rep = run(p, [Slow(lambda d: ok(Verdict.FAIL if rows(d) != want else Verdict.PASS))], operators=["bom_value"], mutant_limit=0.3)
    assert rep["states"]["error"] == 3 and rep["analysis"]["defects_detected"] == 0 and "not finished within" in rep["mutants"][0]["reason"]


@pytest.mark.parametrize("status", [Status.TIMEOUT, Status.CANCELLED])
def test_a_slow_tool_is_an_error_and_is_tried_again(tmp_path, status):
    """A time limit under load says nothing about the check: no detection, no refusal, and nothing to resume from."""
    p = project(tmp_path, "mfg.bom_consistency")
    want, ck = good_rows(p), str(tmp_path / "ck.jsonl")
    slow = Fake(lambda d: ok() if rows(d) == want else ok(Verdict.NOT_VERIFIED, status))
    rep = run(p, [slow], operators=["bom_value"], checkpoint=ck)
    assert set(cells(rep, "bom").values()) == {"error"} and rep["analysis"]["withheld_only"] == 0
    rep = run(p, [consistent(p)], operators=["bom_value"], checkpoint=ck)
    assert set(cells(rep, "bom").values()) == {"detected"}


def test_a_baseline_that_runs_out_of_time_stops_the_campaign(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    with pytest.raises(LoadError, match="time limit"):
        run(p, [Fake(lambda d: ok(Verdict.NOT_VERIFIED, Status.TIMEOUT))])


def test_an_interrupted_witness_is_an_error_not_an_invalid_mutant(tmp_path, monkeypatch):
    real = mutators.plan

    def slow(*a, **kw):
        out = real(*a, **kw)

        def check(copy):
            raise mutators.Interrupted("kicad-cli netlist: no result within 1 s")
        for m in out.mutations:
            m.check = check
        return out
    monkeypatch.setattr(mutators, "plan", slow)
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], operators=["bom_value"])
    assert rep["states"]["error"] == 3 and rep["states"]["invalid"] == 0


def test_a_timeout_while_retrying_is_not_lost_sensitivity(tmp_path):
    d = sub(tmp_path)
    path = build(d)
    (d / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: Q0, kind: mfg.bom_consistency, max: 2}\n")
    p = load_project(str(path))

    class Limit(Fake):
        def run(self, ctx, reqs):
            top = max(int(r[3]) for r in rows(Path(ctx.project.artifact("bom")).read_bytes()) if r[3].isdigit())
            lim = float(reqs[0].params["max"])
            self.judge = lambda data: ok(Verdict.NOT_VERIFIED, Status.TIMEOUT) if lim > 2 and top > 2 else ok(Verdict.PASS if top <= lim else Verdict.FAIL)
            return super().run(ctx, reqs)
    m = {x["id"]: x for x in run(p, [Limit(None)], operators=["bom_quantity", "limit_relaxed"], workers=1)["mutants"]}
    loss = m["limit_relaxed:requirements.0.max"]["sensitivity_loss"]
    assert (loss["lost"], loss["tried"], loss["interrupted"]) == ([], [], 1)


def test_originals_are_never_modified(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    before = tree_hashes(os.path.dirname(p.path))
    rep = run_coverage(p, engines=[consistent(p)], cap=2)
    assert tree_hashes(os.path.dirname(p.path)) == before and rep["originals_unchanged"]


def test_a_change_of_the_originals_during_the_run_is_reported(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], progress=lambda **k: Path(p.artifact("spec")).write_text("x") if k["done"] == 1 else None)
    assert not rep["originals_unchanged"] and "WARNING" in render_text(rep)


def test_report_is_plain_json_and_text_states_its_limits(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)])
    json.dumps(rep, allow_nan=False)
    text = render_text(rep)
    assert "9 of 11 executed mutants" in text and "not probabilities" in text and "nothing about defects that were not tried" in text and "%" not in text.replace("20 %", "")


def test_custom_columns(tmp_path):
    p = project(tmp_path, "my.kind")
    col = Column("mine", "mine", ("my.*",), ("value",), ("bom",))
    rep = run(p, [Fake(lambda d: ok(), kind="my.kind")], columns=(col,))
    assert cells(rep, "mine")["bom_value:C1"] == "missed"


def test_command_line(tmp_path, capsys):
    import argparse
    p = project(tmp_path, "structure.netlist")
    ap = argparse.ArgumentParser()
    coverage.add_coverage_command(ap.add_subparsers())
    out = tmp_path / "r.json"
    args = ap.parse_args(["coverage", p.path, "--max-per-operator", "1", "--category", "inconsistency", "--workers", "2", "--json", str(out)])
    assert args.func(args) == 0
    assert json.loads(out.read_text())["kind"] == "coverage" and "Circuitique coverage: demo" in capsys.readouterr().out
    for bad in (["--workers", "0"], ["--seed", "x"], ["--category", "nope"]):
        with pytest.raises(SystemExit):
            ap.parse_args(["coverage", p.path, *bad])
    args = ap.parse_args(["coverage", p.path, "--max-per-operator", "1", "--category", "control_clean", "--workers", "1", "--checkpoint", str(tmp_path / "p" / "c.jsonl")])
    assert args.func(args) == args.func(args) == 0 and "WARNING" not in capsys.readouterr().out
    for name in ("--json", "--checkpoint"):
        args = ap.parse_args(["coverage", p.path, name, p.artifact("bom")])
        with pytest.raises(LoadError, match="refusing"):
            args.func(args)
    args = ap.parse_args(["coverage", p.path, "--json", p.artifact("bom")])
    with pytest.raises(LoadError, match="refusing"):
        args.func(args)


# ---- scope is decided before the answer

class ReadsBom(Fake):
    """A placement check that reads the BOM: of the BOM mutants, only population (quantity, missing row) is in its scope."""

    def __init__(self, p, answer):
        want = good_rows(p)
        super().__init__(lambda d: ok() if rows(d) == want else answer(), kind="mfg.placement_rows")


def crash():
    raise RuntimeError("boom")


@pytest.mark.parametrize("answer, outcome, outside", [
    (lambda: ok(), "missed", "out_of_scope"), (lambda: ok(Verdict.FAIL), "detected", "detected_outside"),
    (lambda: ok(Verdict.NOT_VERIFIED, Status.UNSUPPORTED), "withheld", "out_of_scope"), (crash, "error", "error"),
    (lambda: ok(Verdict.NOT_VERIFIED, Status.TIMEOUT), "error", "error"),
    (lambda: ok(findings=[Finding("fake-mfg-placement_rows", "mfg.placement_rows.odd", "odd", ["x"], "warning")]), "noted", "out_of_scope")])
def test_the_denominator_does_not_depend_on_the_answer(tmp_path, answer, outcome, outside):
    p = project(tmp_path, "mfg.placement_rows")
    col = Column("placement", "placement", ("mfg.placement_rows",), ("position", "population"), ("bom",))
    rep = run(p, [ReadsBom(p, answer)], operators=["bom_value", "bom_quantity", "bom_row_missing", "placement_shift"], columns=(col,))
    a = rep["analysis"]["checks"]["placement"]
    # 3 rows x (quantity, missing row); the 3 value mutants are another aspect, the 2 placement mutants another file
    assert a["in_scope"] == 6 and a["by_category"] == {"design": {"detected": 0, "in_scope": 0},
                                                       "inconsistency": {"detected": 6 if outcome == "detected" else 0, "in_scope": 6}}
    c = cells(rep, "placement")
    assert {o for i, o in c.items() if i.startswith(("bom_quantity", "bom_row"))} == {outcome}
    assert {o for i, o in c.items() if i.startswith("bom_value")} == {outside}
    assert {o for i, o in c.items() if i.startswith("placement")} == {"blind"}
    assert len(a["detected_outside"]) == (3 if outcome == "detected" else 0)
    assert rep["analysis"]["defects_detected"] == (6 if outcome == "detected" else 0)
    if outcome == "detected":
        assert "3 more only one outside its declared scope" in render_text(rep)
        assert not {x["id"] for x in rep["analysis"]["residual"]} & set(a["detected_outside"])


def test_checks_are_not_excused_from_what_they_examine():
    by = {c.key: set(c.aspects) for c in COLUMNS}
    assert "connectivity" in by["fabrication"] and {"netlist", "ipc356"} <= set(next(c for c in COLUMNS if c.key == "fabrication").roles)
    assert {"value", "rating", "connectivity"} <= by["ratings"] and {"value", "population", "connectivity"} <= by["statistics"]
    assert "layout" in by["drc"] and [k for k, v in by.items() if "layout" in v] == ["drc"]


def spoil(monkeypatch, fn):
    real = mutators.plan

    def plan(*a, **kw):
        out = real(*a, **kw)
        fn({m.id: m for m in out.mutations})
        return out
    monkeypatch.setattr(mutators, "plan", plan)


def test_a_stale_file_on_a_design_mutant_is_our_mistake_and_not_a_detection(tmp_path, monkeypatch):
    def fn(by):
        by["bom_value:C1"].category, by["bom_value:C1"].current = "design", True
        by["bom_value:R9"].category = "design"                     # a defect that does not claim to be exported again
    spoil(monkeypatch, fn)
    p = project(tmp_path, "artifact.bom_current")
    rep = run(p, [consistent(p, kind="artifact.bom_current")], operators=["bom_value"])
    m = {x["id"]: x for x in rep["mutants"]}
    assert m["bom_value:C1"]["state"] == "invalid" and "propagation error" in m["bom_value:C1"]["reason"] and m["bom_value:C1"]["cells"] == {}
    assert m["bom_value:R9"]["state"] == "executed" and rep["analysis"]["defects_executed"] == 2


def test_what_would_have_to_be_laid_out_again_is_neither_credited_nor_charged(tmp_path, monkeypatch):
    """A mutant without the board: every check that reads the board, or a file made from it, is not evaluated."""
    def fn(by):
        m = by["bom_value:C1"]
        edit, m.category, m.aspects = m.edit, "design", ("value", "connectivity", "position")

        def left(copy):
            edit(copy)
            copy.left_out = "the board would have to be laid out again (copper on /X)"
        m.edit = left
    spoil(monkeypatch, fn)
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows", "structure.board")
    seen = []

    class Board(Fake):
        def run(self, ctx, reqs):
            seen.append(ctx.project.artifact("board"))
            return super().run(ctx, reqs) if ctx.project.artifact("board") else EngineResult(self.name, Status.COMPLETED, "", "1", inputs=[], results=[
                RequirementResult(r.id, Verdict.FAIL, "no board", self.name, Validity.VALID, Status.COMPLETED) for r in reqs])
    rep = run(p, [consistent(p), Fake(lambda d: ok(), kind="mfg.placement_rows", role="placement"), Board(lambda d: ok(), kind="structure.board", role="board")],
              operators=["bom_value"])
    m = next(x for x in rep["mutants"] if x["id"] == "bom_value:C1")
    assert {k: v["outcome"] for k, v in m["cells"].items()} == {"bom": "detected", "placement": "not_evaluated", "structural_board": "not_evaluated",
                                                                "evidence_guard": "out_of_scope"}
    assert "laid out again" in m["cells"]["placement"]["detail"] and m["verdicts"] == {"Q0": "fail"}
    assert None in seen and rep["analysis"]["checks"]["structural_board"]["in_scope"] == 0
    assert [r["state"] for r in rep["analysis"]["requirements"]] == ["sensitive"] + ["never failed on an executed mutant"] * 2
    assert "executed without the board (1)" in render_text(rep)


# ---- the baseline

def test_failures_before_any_mutation_come_first_and_end_with_code_3(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows", "artifact.bom_current")
    e = [Fake(lambda d: ok(Verdict.FAIL)), Fake(lambda d: ok(), kind="mfg.placement_rows", role="placement"),
         consistent(p, kind="artifact.bom_current")]
    rep = run(p, e)
    text = render_text(rep)
    assert [x["id"] for x in rep["baseline"]["not_passing"]] == ["Q0"] and rep["baseline"]["checks_without_a_pass"] == ["bom"]
    assert "NOT PASSING: 1 of 3 requirements" in text and "Q0 (mfg.bom_consistency): fail: because" in text
    assert coverage.exit_code(rep) == 3
    at = [text.index(x) for x in ("1. Before any mutation", "2. Defects that no check detected", "3. Requirements that never failed",
                                  "4. Facts that nothing noticed", "5. Checks and mutants")]
    assert at == sorted(at) and text.index("NOT PASSING") < at[1]
    rep = run(load_project(p.path), [consistent(p), *e[1:]])
    assert coverage.exit_code(rep) == 0 and "every requirement passes" in render_text(rep)
    assert coverage.exit_code({**rep, "originals_unchanged": False}) == 1 and coverage.exit_code({**rep, "cancelled": True}) == 3
    assert coverage.exit_code({**rep, "states": {**rep["states"], "executed": 0}}) == 3


def test_suggestions_never_propose_what_the_project_states():
    every = {p for d in coverage.SUGGEST.values() for opts in d.values() for p, _ in opts}
    for where, d in coverage.SUGGEST.items():
        for aspect, opts in d.items():
            for verdict in ("pass", "fail", "not_verified"):
                text = coverage.suggestion(where, aspect, {p.replace("*", "x"): [verdict] for p in every})
                assert "could be added" not in text and all(p in text for p, _ in opts), (where, aspect)
                assert ("resolve that first" in text) == (verdict != "pass")
    assert coverage.suggestion("bom", "value", {"mfg.bom_consistency": ["fail"]}).startswith("mfg.bom_consistency is stated but does not pass")
    assert "artifact.bom_current" in coverage.suggestion("bom", "value", {"mfg.bom_consistency": ["pass"]})


def test_the_pairwise_listing_is_in_the_json_only(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency", "artifact.bom_current")
    rep = run(p, [consistent(p), consistent(p, kind="artifact.bom_current")])
    assert rep["analysis"]["overlap"][0]["both"] == 9 and " / BOM consistency" not in render_text(rep) and "greedy set cover" in render_text(rep)


# ---- the copy is the project, and stays it

@pytest.mark.parametrize("make", ["hidden", "link"])
def test_a_directory_that_is_not_copied_stops_the_campaign(tmp_path, make):
    p = project(tmp_path, "mfg.bom_consistency", bom="fab/bom.csv")
    d = tmp_path / "p"
    (d / "bom.csv").rename(tmp_path / "bom.csv")
    if make == "hidden":
        (d / ".release").mkdir()
        (tmp_path / "bom.csv").rename(d / ".release" / "bom.csv")
        Path(p.path).write_text(Path(p.path).read_text().replace("fab/bom.csv", ".release/bom.csv"))
    else:
        (tmp_path / "release").mkdir()
        (tmp_path / "bom.csv").rename(tmp_path / "release" / "bom.csv")
        (d / "fab").symlink_to(tmp_path / "release")
    p = load_project(p.path)
    assert rows(Path(p.artifact("bom")).read_bytes())
    with pytest.raises(LoadError, match="the copy is not the same: bom"):
        run(p, [Fake(lambda d: ok())])


def test_models_beside_the_project_are_copied_too(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "x.lib").write_text("a")
    i = Path(p.intent_path)
    i.write_text(i.read_text() + "models: {X: {include: ../models/x.lib}}\n")
    (tmp_path / "note.txt").write_text("not an input")
    i.write_text(i.read_text() + "source: ../note.txt\n")
    p = load_project(p.path)
    assert [v for v, _ in mutators._named_files(p)] == ["../models/x.lib"]
    seen = []

    class Reads(Fake):
        def run(self, ctx, reqs):
            seen.append(Path(ctx.project.resolve("../models/x.lib")).read_text())
            return super().run(ctx, reqs)
    run(p, [Reads(lambda d: ok())], operators=["control_none"])
    assert seen == ["a", "a"]


def test_an_edit_during_the_campaign_does_not_reach_the_mutants(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    bom, ck = Path(p.artifact("bom")), str(tmp_path / "ck.jsonl")
    orig = bom.read_text()
    want = stable(run(p, [consistent(p)], workers=1))
    e = consistent(p)

    def edit(done, **_):
        if done == 1:
            bom.write_text(orig.replace("100nF", "120nF"))
    rep = run(p, [e], workers=1, checkpoint=ck, progress=edit)
    # the recommendations say so too (recommend.notes); everything else is what the unedited files give
    assert rep["recommendation_notes"] == ["files of the project changed while the campaign ran: the report may not describe the current files"]
    assert not rep["originals_unchanged"] and {**stable(rep), "originals_unchanged": True, "recommendation_notes": []} == want
    bom.write_text(orig)
    assert stable(run(p, [consistent(p)], workers=1, checkpoint=ck)) == want


def test_checkpoint_and_report_inside_the_project(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    d = tmp_path / "p"
    kw = {"checkpoint": str(d / "cov.jsonl"), "outputs": [str(d / "cov.json")]}
    a = run(p, [consistent(p)], **kw)
    assert a["originals_unchanged"] and set(cells(a, "bom", "control_clean").values()) == {"quiet"}
    (d / "cov.json").write_text(json.dumps(a))
    e = consistent(p)
    b = run(p, [e], **kw)
    assert stable(b) == stable(a) and e.calls == 1                         # only the baseline
    assert not coverage._own_file(p.artifact("bom"), p)                    # never an artifact, nor somebody else's file
    (d / "notes.json").write_text("{}")
    assert not coverage._own_file(str(d / "notes.json"), p) and coverage._own_file(str(d / "cov.json"), p)


def test_sensitivity_loss_follows_the_outcomes_not_the_ids(tmp_path):
    d = sub(tmp_path)
    path = build(d)
    (d / "intent.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: Q0, kind: mfg.bom_consistency, max: 2}\n")
    p, slow = load_project(str(path)), [True]

    class Limit(Fake):
        def run(self, ctx, reqs):
            top = max(int(r[3]) for r in rows(Path(ctx.project.artifact("bom")).read_bytes()) if r[3].isdigit())
            lim = float(reqs[0].params["max"])
            self.judge = lambda data: ok(Verdict.NOT_VERIFIED, Status.TIMEOUT) if slow[0] and top > 2 else ok(Verdict.PASS if top <= lim else Verdict.FAIL)
            return super().run(ctx, reqs)

    def loss():
        rep = run(p, [Limit(None)], operators=["bom_quantity", "limit_relaxed"], workers=1, checkpoint=str(tmp_path / "ck.jsonl"))
        return {m["id"]: m.get("sensitivity_loss") for m in rep["mutants"]}["limit_relaxed:requirements.0.max"]
    assert loss()["noticed_before"] == 0                                   # the only mutant it notices ran out of time
    slow[0] = False
    assert loss()["noticed_before"] == 1 and loss()["lost"] == ["bom_quantity:C2"]


def test_a_sub_sheet_in_a_folder_is_an_input(tmp_path):
    p = project(tmp_path, "erc.clean")
    d = tmp_path / "p"
    (d / "sheets").mkdir()
    (d / "opamp_buffer.kicad_sch").write_text('(kicad_sch (sheet (property "Sheetname" "a") (property "Sheetfile" "sheets/a.kicad_sch")))')
    (d / "sheets" / "a.kicad_sch").write_text("(kicad_sch)")
    res = EngineResult("x", Status.COMPLETED, "", "1", inputs=["schematic"])
    before = coverage.input_key(p, res)
    (d / "sheets" / "a.kicad_sch").write_text('(kicad_sch (label "X"))')
    assert coverage.input_key(p, res) != before


# ---- slow and ended tools

@pytest.fixture
def slow_kicad(tmp_path, monkeypatch):
    exe = tmp_path / "slow-kicad-cli"
    exe.write_text('#!/bin/sh\nif [ "$1" = version ]; then echo 10.0.8; exit 0; fi\nexec sleep 30\n')
    exe.chmod(0o755)
    monkeypatch.setenv(kicad_cli.ENV_VAR, str(exe))
    return exe


@posix
def test_a_slow_tool_before_the_first_mutant_is_a_plain_error(tmp_path, slow_kicad):
    p = project(tmp_path, "mfg.bom_consistency")
    with pytest.raises(LoadError, match="before the first mutant.*raise --timeout"):
        mutators.generate(p, workdir=str(tmp_path / "w"), timeout=0.5)


@posix
@pytest.mark.parametrize("signum", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_signal_ends_the_programs_and_removes_the_scratch_files(tmp_path, slow_kicad, signum):
    import signal
    import subprocess
    p = project(tmp_path, "mfg.bom_consistency")
    (tmp_path / "t").mkdir()
    env = {**os.environ, "TMPDIR": str(tmp_path / "t"), "PYTHONPATH": str(Path(coverage.__file__).parents[2])}
    # SIGINT restored in the child: a shell's background job (and its children) would ignore it otherwise
    child = subprocess.Popen([sys.executable, "-B", "-m", "circuitique", "coverage", p.path, "--workers", "1"], cwd=tmp_path / "t", env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    try:
        t0 = time.monotonic()
        while not list((tmp_path / "t").glob("circuitique-coverage-*/base-kicad/kicad-*")) and time.monotonic() - t0 < 60 and child.poll() is None:
            time.sleep(0.05)
        time.sleep(0.3)
        child.send_signal(getattr(signal, signum))
        out, _ = child.communicate(timeout=20)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert child.returncode == 2 and b"cancelled" in out and b"Traceback" not in out, out
    assert list((tmp_path / "t").glob("circuitique-*")) == []


# ---- registered engines get a process of their own

needs_kicad = pytest.mark.skipif(kicad_cli.find() is None, reason="kicad-cli is not installed")


@needs_kicad
@posix
def test_a_substituted_tool_never_shows_in_this_process(tmp_path, monkeypatch):
    import tempfile
    from circuitique.verify.registry import all_engines
    monkeypatch.delenv(kicad_cli.ENV_VAR)
    p = project(tmp_path, "artifact.netlist_current", placement=None, bom=None)
    shutil.copy(EXAMPLE / "opamp_buffer.kicad_pro", tmp_path / "p")      # without it KiCad writes the path of the copy into the file
    k = kicad_cli.KicadCli(str(tmp_path / "k")).netlist(p.artifact("schematic"))      # an export of this very copy
    Path(p.artifact("netlist")).write_bytes(Path(k.path).read_bytes())
    engines = [e for e in all_engines() if e.name in ("kicad", "manufacturing")]
    before, stop, odd = (os.environ.get(kicad_cli.ENV_VAR), tempfile.tempdir), threading.Event(), []

    def watch():
        while not stop.wait(0.002):
            if (os.environ.get(kicad_cli.ENV_VAR), tempfile.tempdir) != before:
                odd.append(1)
    versions = dict(kicad_cli._versions)
    t = threading.Thread(target=watch)
    t.start()
    try:
        rep = run(p, engines, operators=TOOL_OPS, timeout=120)
    finally:
        stop.set()
        t.join()
    assert not odd and not any(coverage.alone(m, engines) for m in [mutators.Mutation("x", "x", "infrastructure", "", "", (), env=lambda d, o: {})])
    c = cells(rep, "currency")
    assert c == {k + ":kicad-cli": "withheld" for k in TOOL_OPS}, [m["reason"] for m in rep["mutants"]]
    assert set(kicad_cli._versions) - set(versions) <= {kicad_cli.find() and (kicad_cli.find(), os.stat(kicad_cli.find()).st_mtime_ns)}


def test_the_in_process_way_restores_cached_versions(tmp_path, fake_kicad):
    before = dict(kicad_cli._versions)
    p = project(tmp_path, "erc.clean")
    run(p, [Tooled(True)], operators=["kicad_cli_no_data"])
    assert all("-tool" not in k[0] for k in kicad_cli._versions) and before.items() <= kicad_cli._versions.items()


# ---- targeted campaigns (see selection.py)

from circuitique.verify.selection import SelectionError, build as select  # noqa: E402

OLD_KEYS = {"format", "tool", "kind", "project", "seed", "cap", "identity", "kicad_cli", "cancelled", "originals_unchanged", "columns", "baseline",
            "planned", "states", "inapplicable", "unavailable", "sampled", "recipes", "mutants", "analysis", "runtime"}


def test_an_untargeted_report_gains_only_an_empty_selection(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)])
    # the selection, and the recommendations (recommend.py) added by the wiring; every other key is as before
    assert set(rep) == OLD_KEYS | {"selection", "recommendations", "recommendation_notes"} and rep["selection"] is None
    assert not any(k in m for m in rep["mutants"] for k in ("subjects", "selected_by", "target_confirmed", "confirmed"))
    assert set(rep["baseline"]) == {"outcome", "counts", "engines", "not_passing", "checks_without_a_pass", "stated"}


def test_a_targeted_campaign_is_about_its_mutants_only(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    e = consistent(p)
    rep = run(p, [e], selection=select(["part=C1"]))
    # by hand, of TABLE_OPS: C1's own BOM row (value, quantity, missing row) and its placement row (shift); the controls name no part
    assert [m["id"] for m in rep["mutants"]] == ["bom_value:C1", "bom_quantity:C1", "bom_row_missing:C1", "placement_shift:C1"]
    assert e.calls == 1 + 3          # the baseline and the three BOM mutants; the placement mutant reuses the BOM check's answer
    s = rep["selection"]
    assert s["clauses"] == [["part=C1"]] and s["selectors"] == ["part=C1"] and s["engines"] is None and s["cap"] == 0
    assert {x["operator"]: (x["targets"], x["matched"], x["made"], x["excluded"]) for x in s["operators"]} == {
        "bom_value": (3, 1, 1, 2), "bom_quantity": (3, 1, 1, 2), "bom_row_missing": (3, 1, 1, 2), "placement_shift": (2, 1, 1, 1),
        "control_none": (1, 0, 0, 1), "control_bom_order": (1, 0, 0, 1), "control_bom_quoting": (1, 0, 0, 1)}
    assert "these 4 selected mutants only" in s["about"]
    for m in rep["mutants"]:
        assert m["selected_by"] == ["part=C1"] and m["target_confirmed"] is True and m["confirmed"]["parts"] == ["C1"]
        assert m["subjects"] == {"parts": ["C1"], "pins": [], "nets": [], "pads": []}
    a = rep["analysis"]
    assert (a["defects_executed"], a["defects_detected"], a["controls_executed"]) == (4, 3, 0)
    text = render_text(rep)
    assert text.startswith("Circuitique coverage: demo, selected mutants only") and "SELECTION: part=C1" in text
    assert "COUNTS ARE ABOUT THESE 4 MUTANTS ONLY" in text and "of these, design and consistency defects: 3 of 4 executed" in text
    assert "bom_value:C1 (executed): BOM row of C1" in text and "      detected by: Q0 (BOM consistency)" in text
    assert "    placement_shift:C1 (executed)" in text and "design and consistency defects: 3 of 4 executed mutants" not in text


def test_a_change_that_does_not_involve_the_target_is_invalid_and_not_counted(tmp_path, monkeypatch):
    def fn(by):          # a sloppy mutant: it claims C1's row and changes R9's (row 3), and its witness believes it
        m = by["bom_value:C1"]
        m.edit = mutators._table_edit("bom", lambda t: t.set(3, t.value, "2k"))
        m.check = lambda copy: mutators.Witness("valid", "trusted")
    spoil(monkeypatch, fn)
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], selection=select(["part=C1"]))
    m = {x["id"]: x for x in rep["mutants"]}["bom_value:C1"]
    assert m["state"] == "invalid" and m["target_confirmed"] is False and m["cells"] == {}
    assert m["reason"] == "the confirmed change does not involve the selected target (it shows parts R9)"
    assert (rep["states"]["invalid"], rep["analysis"]["defects_executed"], rep["analysis"]["defects_detected"]) == (1, 3, 2)
    # selected by its operator alone, the witness's own confirmation is enough
    rep = run(load_project(p.path), [consistent(p)], selection=select(["operator=bom_value"]))
    assert {x["id"]: x["target_confirmed"] for x in rep["mutants"]}["bom_value:C1"] is True


def test_withheld_is_never_detected_in_a_targeted_campaign(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    want = good_rows(p)
    rep = run(p, [Fake(lambda d: ok() if rows(d) == want else ok(Verdict.INDETERMINATE))], selection=select(["part=C1"]))
    a = rep["analysis"]
    assert a["defects_detected"] == 0 and a["withheld_only"] == 3 and a["checks"]["bom"]["counts"]["withheld"] == 3
    text = render_text(rep)
    assert "pass withheld by: Q0 (BOM consistency)" in text and "  detected by:" not in text and "0 of 4 executed made" in text


def test_a_selection_that_matches_no_mutation_does_not_start(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    e = consistent(p)
    with pytest.raises(coverage.NoMutation) as x:       # R9 has no placement row
        run(p, [e], selection=select(["part=R9", "operator=placement_shift"]))
    assert e.calls == 0 and str(x.value).startswith("not started: the selection matches no mutation (part=R9 and operator=placement_shift)")
    assert "placement_shift: none of its 2 target(s) matches the selection" in str(x.value)
    why = {u["operator"]: u["reason"] for u in x.value.unmatched}
    assert why["bom_value"] == "not selected by operator=placement_shift" and why["value_x10"] == "not among the operators or categories of this campaign"


def test_a_selector_that_names_nothing_stops_before_any_engine_runs(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    e = consistent(p)
    with pytest.raises(SelectionError, match="part=RF9 matches nothing in this project"):
        run(p, [e], selection=select(["part=RF9"]))
    with pytest.raises(SelectionError, match="no such engine: spice"):
        run(p, [e], selection=select(["part=C1"], engines=["spice"]))
    with pytest.raises(SelectionError, match=r"net=INPUT matches nothing in this project \(did you mean /INP"):
        run(p, [e], selection=select(["net=INPUT"]))      # without kicad-cli the nets come from the netlist file and the board
    assert e.calls == 0


def test_only_the_engines_named_are_run(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows")
    b, q = consistent(p), consistent(p, kind="mfg.placement_rows", role="placement")
    rep = run(p, [b, q], selection=select(engines=[q.name]))
    assert b.calls == 0 and set(cells(rep, "bom").values()) == {"not_evaluated"}
    assert {m["cells"]["bom"]["detail"] for m in rep["mutants"] if m["state"] == "executed"} == {"its engine is not run in this campaign"}
    base = rep["baseline"]
    assert (base["not_run"], base["checks_not_run"], base["not_passing"], base["checks_without_a_pass"]) == (["Q0"], ["bom"], [], [])
    c = cells(rep, "placement", "inconsistency")      # the placement check still detects both shifted rows
    assert (c["placement_shift:C1"], c["placement_shift:C2"]) == ("detected", "detected")
    assert rep["selection"]["clauses"] == [] and rep["selection"]["engines"] == [q.name] and rep["cap"] == 0
    text = render_text(rep)
    assert f"ENGINES RUN: {q.name} only" in text and "not evaluated: 1 requirement(s) of engines this campaign does not run (Q0)" in text
    # Q0 was never evaluated, so the campaign is incomplete: 3; the same project with both engines run is complete: 0
    assert coverage.exit_code(rep) == 3 and coverage.exit_code(run(load_project(p.path), [consistent(p), q])) == 0


def test_targeted_records_are_kept_apart_in_the_checkpoint(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    ck = str(tmp_path / "ck.jsonl")
    run(p, [consistent(p)], checkpoint=ck, selection=select(["part=C1"]))
    e = consistent(p)
    rep = run(p, [e], checkpoint=ck)        # untargeted: nothing of the targeted campaign is taken over
    assert e.calls == 1 + 9 + 1 + 2 and not any("subjects" in m for m in rep["mutants"])
    e = consistent(p)
    again = run(p, [e], checkpoint=ck, selection=select(["part=C1"]))
    assert e.calls == 1 and all(m["target_confirmed"] for m in again["mutants"])      # the targeted campaign resumes from its own


def test_command_line_selection(tmp_path, capsys):
    import argparse
    p = project(tmp_path, "structure.netlist")
    Path(p.path).write_text(Path(p.path).read_text() + "coverage:\n  targets:\n    c1: {select: {part: [C1], category: [inconsistency]}, text: first capacitor}\n")
    ap = argparse.ArgumentParser()
    coverage.add_coverage_command(ap.add_subparsers())
    out = tmp_path / "r.json"
    for argv in (["--select", "part=C1", "--select", "category=inconsistency"], ["--target", "c1"]):
        args = ap.parse_args(["coverage", p.path, *argv, "--workers", "2", "--json", str(out)])
        assert args.max_per_operator is None and args.func(args) in (0, 3)
        rep = json.loads(out.read_text())
        assert rep["cap"] == 0 and rep["selection"]["clauses"] == [["part=C1", "category=inconsistency"]]
        assert {m["id"].split(":")[1] for m in rep["mutants"]} == {"C1", "all"} and {m["category"] for m in rep["mutants"]} == {"inconsistency"}
        assert "COUNTS ARE ABOUT THESE" in capsys.readouterr().out
    assert rep["selection"]["named"] == [{"name": "c1", "select": {"part": ["C1"], "category": ["inconsistency"]}, "engines": [], "text": "first capacitor"}]
    args = ap.parse_args(["coverage", p.path, "--select", "part=C1", "--max-per-operator", "1", "--category", "control_clean", "--workers", "1"])
    with pytest.raises(coverage.NoMutation, match="not among the operators or categories of this campaign"):
        args.func(args)


# ---- recommendations in the report (recommend.py)

def test_a_report_carries_its_recommendations_and_the_text_names_the_first(tmp_path):
    from circuitique.verify import recommend
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], selection=select(["part=C1"]))
    recs = rep["recommendations"]
    assert recs == recommend.recommend({k: v for k, v in rep.items() if not k.startswith("recommendation")}, p)["recommendations"]
    # placement_shift:C1 changed a file that no requirement compares (the project states only Q0, a BOM check): one observed
    # recommendation rests on it, and it is the first; a targeted campaign says nothing about requirements that never failed
    first = recs[0]
    assert first["basis"] == "observed" and [e["mutant"] for e in first["evidence"]] == ["placement_shift:C1"]
    assert not any(e.get("outcome") == "never failed" for r in recs for e in r["evidence"])
    assert any("targeted campaign (part=C1)" in n for n in rep["recommendation_notes"])
    text = render_text(rep)
    head = text.index("  Recommendations: ")
    assert f"    {first['id']} (observed)" in text[head:] and f"      test: {first['targeted_test']}" in text[head:]
    assert text.index("4. Checks and mutants") < head < text.index("These counts are about the selected mutants")


def test_engines_alone_do_not_make_a_campaign_targeted(tmp_path):
    from circuitique.verify import recommend
    p = project(tmp_path, "mfg.bom_consistency", "mfg.placement_rows")
    b, q = consistent(p), consistent(p, kind="mfg.placement_rows", role="placement")
    rep = run(p, [b, q], selection=select(engines=[q.name]))
    assert rep["selection"]["selectors"] == [] and not recommend.targeted(rep)
    assert any(n.startswith(f"only {q.name} was run") for n in rep["recommendation_notes"])
    assert not any("targeted campaign" in n for n in rep["recommendation_notes"])


def test_a_selected_part_that_no_mutant_changes_is_reported(tmp_path):
    p = project(tmp_path, "mfg.bom_consistency")
    rep = run(p, [consistent(p)], selection=select(["part=C1,R9", "operator=placement_shift"]))
    # by hand: C1 has a placement row; R9 is only in the BOM, so no placement mutant changes it, though the project has R9
    assert [m["id"] for m in rep["mutants"]] == ["placement_shift:C1"]
    assert rep["selection"]["unused_values"] == [{"selector": "part=R9", "reason": "no selected operator changes it"}]
    assert "  part=R9 selected no mutant: no selected operator changes it" in render_text(rep)
    rep = run(load_project(p.path), [consistent(p)], selection=select(["part=C1"]))
    assert rep["selection"]["unused_values"] == [] and "selected no mutant" not in render_text(rep)
    with pytest.raises(coverage.NoMutation) as x:          # nothing at all: every value is named in the message
        run(load_project(p.path), [consistent(p)], selection=select(["part=R9", "operator=placement_shift"]))
    assert "\n  part=R9 selected no mutant: no selected operator changes it\n" in str(x.value) and x.value.unused == [
        {"selector": "part=R9", "reason": "no selected operator changes it"}]


def test_a_resistor_or_capacitor_known_by_its_symbol_has_untested_values():
    parts = {"RF1": {"symbol": "Device:R"}, "CG1": {"symbol": "Device:C_Small"}, "R9": {}, "X1": {"symbol": "Device:D"},
             "U1": {"symbol": "Amplifier_Operational:MCP6001"}}
    # by hand: a value is a fact of R9 by its reference and of RF1 and CG1 by their stock symbols; not of the diode or the amplifier
    untested = {x["part"]: x["aspects"] for x in coverage.part_table([], ["a"], parts)["untested"]}
    assert untested == {"CG1": ["footprint", "population", "value"], "R9": ["footprint", "population", "value"],
                        "RF1": ["footprint", "population", "value"], "U1": ["footprint", "population"], "X1": ["footprint", "population"]}
