"""The standalone report: self-contained, escaped, and honest about what is missing."""
from html.parser import HTMLParser
import json
import re

import pytest

from circuitique.verify import html_report as hr

EVIL = '<script>alert(1)</script>"\'><img src=x onerror=alert(2)></script><!--'


def report(**kw):
    rep = {"format": 1, "tool": "circuitique", "version": "0.1.0", "code": "c0de", "project": {"name": "demo", "title": "t", "source": "s"}, "started_utc": "2026-01-01T00:00:00Z",
           "runtime_s": 1.0, "outcome": "fail", "counts": {"pass": 1, "fail": 1, "not_verified": 1, "indeterminate": 1, "not_applicable": 0},
           "snapshot": {"artifacts": {"netlist": "ab" * 32, "bom": None}, "intent": "cd" * 32, "project": "ef" * 32}, "missing_artifacts": ["bom"], "load_errors": {},
           "changed_during_run": [], "lineage_warnings": [], "requirements": [], "engines": [], "findings": [], "measurements": [], "waveforms": {}}
    rep.update(kw)
    return rep


def req(rid="R1", verdict="pass", **kw):
    return {"id": rid, "kind": "sim.voltage", "text": "", "source": "", "scenario": None, "params": {}, "verdict": verdict, "reason": "why", "engine": "ngspice", "validity": "valid",
            "status": "completed", "measurements": [], "limits": {}, "scope": {}, "caveats": [], **kw}


class Page(HTMLParser):
    """Elements and text as a browser would see them."""

    def __init__(self, html):
        super().__init__()
        self.tags, self.attrs, self.scripts, self._in = [], [], [], None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += attrs
        self._in = tag
        if tag == "script":
            self.scripts.append((dict(attrs), ""))

    def handle_endtag(self, tag):
        self._in = None

    def handle_data(self, data):
        if self._in == "script":
            self.scripts[-1] = (self.scripts[-1][0], self.scripts[-1][1] + data)


def wave(**kw):
    return {"kind": "tran", "x_label": "time", "x_unit": "s", "x": [0.0, 1e-3, 2e-3], "traces": [{"name": "OUT", "unit": "V", "y": [0.0, 1.0, 2.0]}], "annotations": [], **kw}


def evil_report():
    return report(
        project={"name": EVIL, "title": EVIL, "source": EVIL}, missing_artifacts=[EVIL], load_errors={"netlist": EVIL}, lineage_warnings=[EVIL], changed_during_run=[EVIL],
        requirements=[req(EVIL, EVIL, kind=EVIL, text=EVIL, source=EVIL, scenario=EVIL, reason=EVIL, engine=EVIL, validity=EVIL, status=EVIL, params={EVIL: EVIL}, caveats=[EVIL],
                          scope={EVIL: [EVIL]}, limits={EVIL: EVIL, "min": EVIL}, measurements=[{"name": EVIL, "value": EVIL, "unit": EVIL, "detail": EVIL}])],
        findings=[{"engine": EVIL, "kind": EVIL, "message": EVIL, "severity": EVIL, "items": [EVIL]}],
        engines=[{"engine": EVIL, "origin": EVIL, "status": EVIL, "message": EVIL, "version": EVIL, "requirements": EVIL, "findings": 1, "runtime_s": 1, "evidence": {"id": EVIL, "config": {EVIL: EVIL}}}],
        snapshot={"artifacts": {EVIL: EVIL}, "intent": EVIL, "project": EVIL},
        waveforms={EVIL: wave(x_label=EVIL, x_unit=EVIL, traces=[{"name": EVIL, "unit": EVIL, "y": [0.0, 1.0, 2.0]}], annotations=[{"requirement": EVIL, "type": "band", "y0": 0.5, "y1": 1.5}])})


def evil_coverage():
    return {"columns": [{"key": EVIL, "title": EVIL}], "planned": 1, "states": {EVIL: 1}, "seed": EVIL, "cap": 4, "identity": EVIL,
            "mutants": [{"id": EVIL, "state": "executed", "category": EVIL, "defect_class": EVIL, "description": EVIL, "reason": EVIL, "cells": {EVIL: {"outcome": "missed"}}}],
            "analysis": {"residual": [{"id": EVIL, "description": EVIL, "kind": EVIL, "missed_by": [EVIL]}], "classes_without_a_check": [EVIL],
                         "requirements": [{"id": EVIL, "check": EVIL, "state": EVIL, "baseline": EVIL}], "parts": {"gaps": [{"part": EVIL, "aspect": EVIL, "where": EVIL, "suggest": EVIL}],
                                                                                                               "untested": [{"part": EVIL, "aspects": [EVIL]}]}}}


def test_untrusted_text_cannot_become_markup():
    html = hr.render(evil_report(), evil_coverage())
    page = Page(html)
    assert "img" not in page.tags
    assert not [a for a, _ in page.attrs if a.startswith("on")]
    assert not [(a, v) for a, v in page.attrs if a in ("href", "src") and not v.startswith("#")]
    code = [text for attrs, text in page.scripts if attrs.get("type") != "application/json"]
    assert len(code) == 1 and "alert" not in code[0]
    data = [json.loads(text) for attrs, text in page.scripts if attrs.get("type") == "application/json"]
    assert data[0]["names"] == [EVIL]          # the data survives intact


def test_nothing_is_loaded_and_the_policy_names_exactly_the_embedded_code():
    html = hr.render(report(requirements=[req()], waveforms={"up": wave()}))
    assert not re.search(r"@import|url\(|https?:(?!//www\.w3\.org/2000/svg)", html)
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
    assert "default-src 'none'" in csp and "unsafe" not in csp
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
    assert hr._csp_hash(style) in csp and hr._csp_hash(script) in csp
    assert " style=" not in html


def test_every_verdict_carries_a_mark_and_a_word():
    html = hr.requirements(report(requirements=[req(str(i), v) for i, v in enumerate(hr.VERDICTS)]))
    for mark, name in hr.VERDICTS.values():
        assert f'aria-hidden="true">{mark}</span>{name}' in html
    assert len({m for m, _ in hr.VERDICTS.values()}) == len(hr.VERDICTS)
    assert len({c[0] for c in hr.CELLS.values()}) == len(hr.CELLS)


def test_engine_status_is_shown_apart_from_the_verdict():
    html = hr.requirements(report(requirements=[req("A", "not_verified", status="timeout", validity="none")]))
    assert "Not verified" in html and "timeout" in html and "no evidence" in html


def test_unknown_verdict_is_never_shown_as_a_pass():
    assert 'v-pass' not in hr.chip("surprise") and "outcome v-not_verified" in hr.summary(report(outcome="surprise", counts={}))


def test_empty_report_says_nothing_was_verified():
    html = hr.summary(report(outcome="incomplete", counts={}))
    assert "nothing was verified" in html
    assert "No coverage campaign" in hr.coverage(None)


@pytest.mark.parametrize("value, lo, hi, word", [(2.0, 1.0, 3.0, "inside"), (4.0, 1.0, 3.0, "outside"), (0.5, 1.0, None, "outside"), (9e9, None, 1.0, "outside"),
                                                 (1.0, 1.0, 1.0, "inside"), (0.0, 0.0, None, "inside"), (-5.0, -6.0, None, "inside")])
def test_limit_bar(value, lo, hi, word):
    svg = hr.limit_bar(value, lo, hi)
    assert f'aria-label="{word} the limits"' in svg and "nan" not in svg
    assert all(-1 <= float(x) <= 161 for x in re.findall(r'(?:cx|x)="(-?[\d.]+)"', svg))


def test_no_bar_without_value_or_limit():
    assert hr.limit_bar(None, 1.0, 2.0) == "" and hr.limit_bar(1.0, None, None) == ""


def test_limits_with_units_and_explanations_are_read():
    assert hr._quantity("2 ms", "s") == pytest.approx(2e-3)
    assert hr._quantity("16 V: 80 % of 20 V", "V") == pytest.approx(16)
    assert hr._quantity("5 A", "V") is None and hr._quantity({"a": 1}, "V") is None


def test_non_finite_and_missing_samples_are_gaps():
    html = hr.waveforms(report(waveforms={"a": wave(x=[0.0, 1.0, 2.0, 3.0], traces=[{"name": "N", "unit": "V", "y": [0.0, "nan", 2.0, 3.0]}])}))
    d = re.search(r'class="trace t0" data-i="0" d="([^"]+)"', html).group(1)
    assert d.count("M") == 2 and "nan" not in d


@pytest.mark.parametrize("bad", [{}, "x", wave(x=[]), wave(x=[1.0, 1.0, 1.0]), wave(traces=[{"name": "N", "unit": "V", "y": ["nan", "inf", None]}])])
def test_unplottable_waveforms_are_reported(bad):
    assert 'class="empty"' in hr.waveforms(report(waveforms={"a": bad}))


def test_different_units_get_different_panels():
    html = hr.waveforms(report(waveforms={"a": wave(traces=[{"name": "V1", "unit": "V", "y": [0, 1, 2]}, {"name": "I1", "unit": "A", "y": [0, 1e-3, 2e-3]}])}))
    assert html.count("<figure") == 2


def test_annotations_are_drawn_only_where_their_unit_belongs():
    a = {"requirement": "E7", "unit": "s", "type": "band", "y0": 2.18, "y1": 2.22, "x0": 1e-4, "x1": 2e-3, "max": 6e-4}
    n = hr.annotation(a, "V", "s", False, (0.0, 2e-3))
    assert n["band"] == (2.18, 2.22) and n["lines"] == [(pytest.approx(7e-4), "max")]      # the limit counts from the start of the window
    assert hr.annotation({"requirement": "E8", "unit": "%", "type": "band", "x0": 0.0, "x1": 1.0, "max": 1.0}, "V", "s", False, (0.0, 1.0)) is None
    f = hr.annotation({"requirement": "E5", "unit": "Hz", "type": "time", "x": 1500.0, "min": 1400.0, "max": 1800.0}, "dB", "Hz", True, (1.0, 1e5))
    assert [v for v, _ in f["lines"]] == [1500.0, 1400.0, 1800.0] and f["band"] == (None, None)
    level = hr.annotation({"requirement": "V1", "unit": "V", "type": "level", "max": 40.0}, "V", "s", False, (0.0, 1.0))
    assert level["band"] == (None, 40.0)


def test_far_limit_does_not_flatten_the_data():
    html = hr.waveforms(report(requirements=[req("RV", params={"at": "OUT"})], waveforms={"a": wave(annotations=[{"requirement": "RV", "unit": "V", "type": "level", "max": 4000.0}])}))
    assert "RV max 4 kV (off scale)" in html
    assert json.loads(Page(html).scripts[0][1])["d"][3] < 3


def test_log_axis_for_ac():
    html = hr.waveforms(report(waveforms={"a": wave(kind="ac", x=[1.0, 10.0, 100.0], x_unit="Hz")}))
    xs = [float(x) for x in re.findall(r"[ML]([\d.]+) ", re.search(r'data-i="0" d="([^"]+)"', html).group(1))]
    assert xs[1] - xs[0] == pytest.approx(xs[2] - xs[1], abs=0.2)


def test_external_and_own_engines_are_labelled():
    e = {"status": "completed", "message": "", "version": "1", "requirements": 1, "findings": 0, "runtime_s": 0.1, "evidence": {}}
    html = hr.engines(report(engines=[{"engine": "kicad", "origin": "external", **e}, {"engine": "structural", "origin": "circuitique", **e}]))
    assert "external tool" in html and "Circuitique's own" in html


def test_coverage_matrix_tells_outcomes_apart_by_letter():
    cov = {"columns": [{"key": "erc", "title": "ERC"}], "mutants": [
        {"id": "a", "state": "executed", "category": "design", "defect_class": "open", "cells": {"erc": {"outcome": o}}} for o in ("detected", "missed", "missed", "withheld")]
        + [{"id": "z", "state": "equivalent", "category": "design", "defect_class": "open", "cells": {}}]}
    row = re.search(r'<tr><th scope="row">open</th>.*?</tr>', hr.coverage_matrix(cov)).group(0)
    cells = re.sub(r"<[^>]+>", "", row.replace("&#8202;", ""))
    assert cells == "open4D1 w1 M2"


def test_coverage_of_nothing_claims_nothing():
    html = hr.coverage({"columns": [], "mutants": [], "states": {}, "analysis": {}})
    assert "No defect was executed" in html and "Every executed defect" not in html


def test_many_caveats_are_listed_once():
    caveats = ["one", "two", "three"]
    html = hr.requirements(report(requirements=[req("A", caveats=caveats), req("B", caveats=caveats)]))
    assert html.count("<li>two</li>") == 1 and html.count("3 caveats, listed below the table: 1, 2, 3") == 2


def test_report_of_a_real_run(tmp_path):
    import shutil
    from pathlib import Path
    from circuitique.verify.engines.structural import StructuralEngine
    from circuitique.verify.project import load_project
    from circuitique.verify.runner import run_project
    ex = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
    for f in ("spec.yaml", "opamp_buffer.net"):
        shutil.copy(ex / f, tmp_path / f)
    (tmp_path / "i.yaml").write_text("circuitique_intent: 1\nrequirements:\n  - {id: S1, kind: structure.netlist}\n  - {id: X, kind: nobody.knows}\n")
    (tmp_path / "p.yaml").write_text("circuitique_project: 1\nname: d\nintent: i.yaml\nartifacts: {spec: spec.yaml, netlist: opamp_buffer.net}\n")
    html = hr.render(run_project(load_project(str(tmp_path / "p.yaml")), engines=[StructuralEngine()]))
    assert "no differences" in html and "no engine evaluates requirement kind" in html and "INCOMPLETE" in html


def test_marker_is_not_green_when_the_verdict_is_open():
    from circuitique.verify.html_report import limit_bar
    assert 'class="lb-in"' in limit_bar(5.0, 4.0, 6.0)
    open_ = limit_bar(5.0, 4.0, 6.0, False)
    assert 'class="lb-in"' not in open_ and "not decided" in open_
    assert 'class="lb-off"' in limit_bar(7.0, 4.0, 6.0, False)


def test_campaign_of_other_files_is_marked():
    from circuitique.verify.html_report import render
    rep = {"project": {"name": "x"}, "snapshot": {"artifacts": {"netlist": "a"}}, "code": "c", "requirements": [], "engines": [], "findings": [],
           "counts": {}, "outcome": "incomplete", "lineage_warnings": [], "missing_artifacts": [], "waveforms": {}, "measurements": []}
    cov = {"kind": "coverage", "snapshot": {"artifacts": {"netlist": "b"}}, "code": "c"}
    assert "made on other files" in render(rep, cov)
    assert "made on other files" in render(rep, {**cov, "snapshot": rep["snapshot"], "code": "d"})
    assert "made on other files" not in render(rep, {**cov, "snapshot": rep["snapshot"]})


def test_fault_and_tolerance_tables():
    from circuitique.verify.html_report import statistics
    evil = "<img src=x onerror=alert(1)>"
    rep = {"requirements": [
        {"id": "F", "kind": "fault.coverage", "reason": evil, "scope": {"analysis": {"faults": {"R1:open": evil}, "matrix": {"R1:open": {
            "A": {"class": "detected"}, "B": {"class": "indeterminate"}}}}}},
        {"id": "M", "kind": "stat.corners", "reason": "", "measurements": [{"name": "lowest corner", "unit": "Hz"}], "scope": {"analysis": {"sensitivity": {
            "parts": [{"part": "C3", "at_minus_limit": 1000.0, "at_plus_limit": 2000.0, "normalised": -0.5}], "variance_shares": {"C3": 0.25}}}}}]}
    page = statistics(rep)
    assert "D detected" in page and "~ indeterminate" in page and evil not in page
    assert "1 kHz" in page and "2 kHz" in page and "25 %" in page
    assert "No tolerance" in statistics({"requirements": []})


# ---- placement rows, diagnoses, recommendations, targeted campaigns

def prow(ref, result, **kw):
    """A row record as mfg.placement_position writes it (placement._record)."""
    row = {"ref": ref, "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", "side": "top",
           "expected": {"x": 10.0, "y": 5.0, "rotation": 0.0}, "observed": {"x": 10.0, "y": 3.73, "rotation": 90.0},
           "error": {"position_mm": 1.27, "dx_mm": 0.0, "dy_mm": -1.27, "rotation_deg": 90.0},
           "tolerance": {"position_mm": 2.5, "rotation_deg": 0.5, "from": "group 1", "source": "candidate centres differ", "rotation_from": "placement block",
                         "rotation_source": ""},
           "frame": {"origin": "drill_origin", "y_axis": "up", "units": "mm", "rotation": "ccw"},
           "convention": {"point": "pad_centre", "location": "centre of the numbered pads", "point_from": "parts J3", "point_status": "user",
                          "rotation_offset": 270.0, "rotation_from": "parts J3", "rotation_status": "documented", "source": "assembler preview",
                          "reference": "placement guide, issue 3"},
           "compared": ["position", "rotation"], "result": result}
    for k, v in kw.items():
        row[k] = {**row[k], **v} if isinstance(v, dict) else v
    return row


def test_placement_rows_are_a_table_not_raw_text():
    rows = [prow("J3", "fail"),
            # the zero rotation nobody states: rotation not compared, the part not passed
            prow("J4", "not compared", expected={"rotation": None}, error={"rotation_deg": None}, compared=["position"],
                 convention={"rotation_offset": None, "rotation_from": None, "rotation_status": "not established"})]
    r = req("M-POS", "fail", kind="mfg.placement_position", engine="manufacturing", scope={"rows": rows, "file_rows": 2, "parts": ["J3", "J4"]})
    html = hr.requirements(report(requirements=[r]))
    table = html[html.index("Placement rows of M-POS"):]
    text = re.sub(r"<[^>]+>", " ", table)
    # J3: expected (10, 5) at 0 deg, the row gives (10, 3.73) at 90 deg: 1.27 mm and +90 deg off; tolerance 2.5 mm from group 1
    assert "J3" in text and "10, 5" in text and "10, 3.73" in text and "1.27 mm" in text and "+90 deg" in text
    assert "2.5 mm" in text and "from group 1: candidate centres differ" in text and "from placement block" in text
    assert "pad_centre" in text and "centre of the numbered pads" in text and "270 deg offset" in text and "documented" in text
    assert "placement guide, issue 3; assembler preview" in text
    j4 = text[text.index("J4"):]
    assert "rotation not established" in j4 and "rotation not compared" in j4 and "not established" in j4 and "Not compared" in j4
    assert '<tr data-result="fail">' in table and 'class="chip v-pass"' not in table
    # the scope details no longer carry the row records as JSON
    scope = html[html.index("<summary>scope</summary>"):html.index("</details>", html.index("<summary>scope</summary>"))]
    assert "2 part(s), in the table of placement rows" in scope and "pad_centre" not in scope and "file_rows: 2" in scope


def no_dc(template='loads: {J4_3: {kind: R, a: J4.3, b: "<ENGINEER: the pin it returns to>", value: "<ENGINEER: resistance at J4.3 in this scenario>"}}', **kw):
    return {"kind": "no_dc_path", "class": "scenario", "nets": ["/SENSE"],
            "pins": [{"pin": "C3.1", "kind": "Device:C", "why": "a capacitor passes no DC"},
                     {"pin": "J4.3", "kind": "Connector_Generic:Conn_01x03, connector", "role": "", "why": "nothing is attached to it in this scenario"}],
            "other": [], "missing": "what holds J4.3 in scenario s1", "remedy": "state what is connected at J4.3 in scenario s1 as a load",
            "template": template, "summary": "the scenario leaves /SENSE with no DC path to ground", **kw}


def test_diagnoses_of_results_and_findings():
    weak = {"kind": "held_by_junctions", "class": "design", "nets": ["/B"], "held_by": [{"pin": "D1.1", "kind": "diode", "via": "junction"}],
            "runs": [{"net": "/B", "fine": 0.41, "coarse": 0.39, "at": "at the operating point"}], "missing": "a path", "remedy": "a bias resistor",
            "template": "", "summary": "/B is held only through D1.1 (junctions)"}
    r = req("E1", "indeterminate", evaluation={"execution": {"state": "established"}, "diagnosis": [weak]},
            measurements=[{"name": "voltage", "value": 0.4, "unit": "V", "detail": ""}])
    f = {"engine": "ngspice", "kind": "sim.floating", "message": "scenario s1: nodes without a DC path", "severity": "error", "items": ["s1"],
         "detail": {"diagnosis": [no_dc()]}}
    rep = report(requirements=[r], findings=[f])
    reqs, finds = hr.requirements(rep), hr.findings(rep)
    # an indeterminate number stays simulation output, with or without a diagnosis
    assert "Simulation output, not a verified result" in reqs
    text = re.sub(r"<[^>]+>", " ", reqs)
    assert "Held only through junctions" in text and "D1.1" in text and "410 mV" in text and "390 mV" in text and "a bias resistor" in text
    assert '<pre class="template">' not in reqs          # no template: nothing to show
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", finds))
    assert "In the scenario" in text and "C3.1 Device:C a capacitor passes no DC" in text and "nothing is attached to it in this scenario" in text
    assert "Missing: what holds J4.3 in scenario s1" in text and "Remedy: state what is connected at J4.3" in text
    pre = re.search(r'<pre class="template">(.*?)</pre>', finds, re.S).group(1)
    assert pre == 'loads: {J4_3: {kind: R, a: J4.3, b: &quot;&lt;ENGINEER: the pin it returns to&gt;&quot;, value: &quot;&lt;ENGINEER: resistance at J4.3 in this scenario&gt;&quot;}}'
    # a finding without a diagnosis is shown as before
    assert "<details" not in hr.findings(report(findings=[{**f, "detail": {}}])) and "<details" not in hr.findings(report(findings=[{k: v for k, v in f.items() if k != "detail"}]))


def rec(rid, basis, test=None, template="components: {C1: {rating: \"<ENGINEER: from the data sheet>\"}}", **kw):
    return {"id": rid, "origin": "coverage" if basis == "observed" else "configuration", "origins": [], "basis": basis, "category": "missing_requirement",
            "gap": f"gap of {rid}", "evidence": [{"mutant": f"value_x10:{rid}", "outcome": "missed", "checks": ["structural netlist"]}] if basis == "observed" else
            [{"statement": "the specification states no value"}], "affects": {}, "verification": "structure", "missing_information": f"fact of {rid}",
            "requirement_kind": "structure.netlist", "template": template, "targeted_test": test, "why": "because", "addresses": 1,
            "priority": {"rank": 1, "uncovered_defects": 1 if basis == "observed" else 0, "concern": "independent intent", "critical": [], "engine_available": True}, **kw}


def test_recommendations_keep_observed_and_general_apart():
    cov_test = "circuitique coverage project.yaml --select part=R10 --select operator=value_x10"
    recs = [rec("R1", "observed", cov_test), rec("R2", "observed", "circuitique verify project.yaml --engine ngspice"), rec("R3", "general", None, template=EVIL)]
    html = hr.recommendations(recs, ["a targeted campaign (part=R10): it is evidence about its 1 mutant only"])
    observed, general = html.index("<h3>Observed"), html.index("<h3>General")
    assert observed < html.index(">R1<") < html.index(">R2<") < general < html.index(">R3<")
    assert "fact of R1" in html and "value_x10:R1 missed (structural netlist)" in html and f"<code>{cov_test}</code>" in html
    assert "the specification states no value" in html and "a targeted campaign (part=R10)" in html
    # a template is text: escaped, in a pre element
    assert EVIL not in html and f'<pre class="template">{hr.esc(EVIL)}</pre>' in html
    assert "<button" not in html          # the standalone report starts nothing
    acts = hr.recommendations(recs, actions=True)
    buttons = re.findall(r'<button type="button" class="run-targeted" data-run="([^"]*)">', acts)
    assert [json.loads(b.replace("&quot;", '"')) for b in buttons] == [{"select": ["part=R10", "operator=value_x10"], "engines": []}]
    assert "carries no recommendations" in hr.recommendations(None) and hr.recommendations([]).count("None.") == 2


def test_recommendations_in_the_whole_report_and_its_coverage():
    page = hr.render(report(recommendations=[rec("R1", "general", template=EVIL)], recommendation_notes=[EVIL]),
                     {**evil_coverage(), "recommendations": [rec("R2", "observed", f"circuitique coverage p --select part={EVIL}", gap=EVIL)], "recommendation_notes": []})
    p = Page(page)
    assert '<section id="recommendations">' in page and "img" not in p.tags and not [a for a, _ in p.attrs if a.startswith("on")]
    assert not re.findall(r'<button[^>]*run-targeted', page)        # nothing to start in a standalone page
    assert hr.esc(EVIL) in page.split('<section id="recommendations">')[1].split("</section>")[0]
    old = hr.render(report())        # a report written before recommendations existed
    assert "carries no recommendations" in old


def test_a_targeted_campaign_states_its_selection_before_any_count():
    cov = {"columns": [], "planned": 2, "states": {"executed": 2}, "seed": 0, "cap": 0, "mutants": [], "analysis": {"defects_executed": 2, "defects_detected": 1},
           "selection": {"selectors": ["part=R10"], "clauses": [["part=R10", "operator=value_*"]], "named": [{"name": "gain", "select": {}, "engines": [], "text": "sets the gain"}],
                         "engines": ["structural"], "operators": [{"operator": "value_x10", "targets": 9, "matched": 1, "made": 1}, {"operator": "dnp_set", "targets": 9, "matched": 0, "made": 0}],
                         "unmatched_operators": [{"operator": "dnp_set", "reason": "none of its 9 target(s) matches the selection"}]}}
    html = hr.coverage(cov)
    head = html.index("Targeted campaign.")
    assert head < html.index('<div class="tiles">')
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    assert "Selection: part=R10 and operator=value_*" in text and "target gain : sets the gain" in text
    assert "The counts below are about these 2 selected mutants only." in text and "Engines run: structural; the checks of the other engines were not evaluated" in text
    assert "value_x10 9 1 1" in text and "dnp_set 9" not in text and "1 operator(s) made no mutant for this selection" in text
    assert "none of the selected mutants made it fail" in text
    # engines alone: the whole campaign, with the other engines' checks not evaluated; no targeted header
    plain = hr.coverage({**cov, "selection": {"selectors": [], "clauses": [], "named": [], "engines": ["structural"], "operators": [], "unmatched_operators": []}})
    assert "Targeted campaign" not in plain and "Only structural was run; the checks of the other engines were not evaluated." in plain
    assert "Targeted campaign" not in hr.coverage({**cov, "selection": None}) and "Only" not in hr.coverage({**cov, "selection": None})
