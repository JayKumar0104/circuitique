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
