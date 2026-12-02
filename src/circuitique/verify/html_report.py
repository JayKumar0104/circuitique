"""Standalone HTML report of a verification run, and of a coverage campaign if one is given.

``render`` returns one page with no external reference: style, script and waveform data are inside it, and a content
security policy allows exactly that style and script, so text from a design file cannot run even if it were not escaped.
The section functions return HTML fragments; the browser application shows the same fragments.
"""
from __future__ import annotations

import base64
import hashlib
from html import escape
import json
import math
import os

from ..model import LoadError
from .quantity import parse, show
from .recommend import _evidence_text, targeted as _targeted, targeted_run

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui", "static")
VERDICTS = {"pass": ("✓", "Pass"), "fail": ("✕", "Fail"), "not_verified": ("?", "Not verified"), "indeterminate": ("≈", "Indeterminate"),
            "not_applicable": ("–", "Not applicable")}
OUTCOMES = {"pass": ("pass", "Every stated requirement passed. Nothing beyond them was examined"), "fail": ("fail", "At least one requirement failed"),
            "incomplete": ("not_verified", "Nothing failed, but not everything was verified")}
VALIDITY = {"valid": "evidence valid", "stale": "evidence stale", "incomplete": "evidence incomplete", "unbound": "evidence not bound to the design",
            "none": "no evidence"}
# outcome of one check on one mutant: letter, name, meaning
CELLS = {
    "detected": ("D", "detected", "a requirement of the check went from pass to fail"),
    "detected_outside": ("o", "detected outside its scope", "a requirement failed although the check is not meant to examine this kind of defect; never part of a ratio"),
    "noted": ("n", "noted", "new findings, but no verdict changed"),
    "withheld": ("w", "withheld", "a pass became not verified; nothing was diagnosed"),
    "missed": ("M", "missed", "the check examines this kind of defect, read a changed file, and still passes"),
    "out_of_scope": ("·", "out of scope", "the check does not examine this kind of defect"),
    "blind": ("b", "blind", "none of the files the check reads was changed"),
    "not_evaluated": ("-", "not evaluated", "the project states no requirement for this check that passes"),
    "unavailable": ("u", "unavailable", "the tool is missing"),
    "error": ("E", "error", "the run itself failed"),
    "false_alarm": ("!", "false alarm", "a requirement failed on a harmless change"),
    "quiet": ("q", "quiet", "a harmless change left the verdict alone"),
}
CATEGORY = {"design": "Design defects (the same in every artifact)", "inconsistency": "Artifacts that disagree",
            "infrastructure": "Damage to the verification itself", "control_clean": "Controls: nothing relevant changed",
            "control_equivalent": "Controls: equivalent change"}


def esc(v) -> str:
    return escape("" if v is None else str(v), quote=True)


def data_block(obj) -> str:
    """JSON inside an inert script element. ``<``, ``>`` and ``&`` are escaped, so no text can end the element."""
    s = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/json">{s}</script>'


def chip(verdict) -> str:
    mark, name = VERDICTS.get(verdict, ("?", str(verdict)))
    cls = verdict if verdict in VERDICTS else "not_verified"
    return f'<span class="chip v-{cls}"><span class="mark" aria-hidden="true">{mark}</span>{esc(name)}</span>'


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _quantity(v, unit: str = ""):
    if _num(v) is not None:
        return float(v)
    try:
        return parse(v.split(":")[0].strip() if isinstance(v, str) else v, "limit", unit or None)     # "16 V: how it was derived"
    except LoadError:
        return None


def _value(v, unit="") -> str:
    n = _num(v)
    return show(n, unit or "") if n is not None else "n/a" if v is None else f"{v} {unit}".strip()


def _limit(v, unit="") -> str:
    return show(float(v), unit) if _num(v) is not None else ", ".join(map(str, v)) if isinstance(v, list) else json.dumps(v) if isinstance(v, dict) else str(v)


def limit_bar(value, lo, hi, decided: bool = True, failed: bool = False) -> str:
    """Where a value lies relative to its limits. The numbers are printed beside it; this is never the only carrier."""
    if value is None or (lo is None and hi is None):
        return ""
    if lo is not None and hi is not None:
        span = (hi - lo) or abs(hi) or 1.0
        a, b = lo - 0.35 * span, hi + 0.35 * span
    else:
        lim = lo if lo is not None else hi
        span = max(abs(value - lim), abs(lim) * 0.25) or 1.0
        a, b = min(lim, value) - 0.4 * span, max(lim, value) + 0.4 * span
    x = lambda v: round(4 + 152 * min(max((v - a) / (b - a), 0.0), 1.0), 1)  # noqa: E731
    x0, x1 = x(lo if lo is not None else a), x(hi if hi is not None else b)
    ticks = "".join(f'<path class="lb-lim" d="M{x(v)} 2V14"/>' for v in (lo, hi) if v is not None)
    inside = (lo is None or value >= lo) and (hi is None or value <= hi)
    if failed and inside:
        return ""      # what failed is something else (a reverse voltage, another point), so a bar would only mislead
    m = x(value)
    mark = (f'<path class="lb-off" d="M4 8l7 -4v8z"/>' if value < a else f'<path class="lb-off" d="M156 8l-7 -4v8z"/>' if value > b else
            f'<circle class="{"lb-in" if decided else "lb-open"}" cx="{m}" cy="8" r="4"/>' if inside else f'<path class="lb-off" d="M{m} 3l5 5l-5 5l-5 -5z"/>')
    return (f'<svg class="limitbar" viewBox="0 0 160 16" role="img" aria-label="{"inside" if inside else "outside"} the limits{"" if decided else ", but the requirement is not decided by it"}">'
            f'<rect class="lb-track" x="4" y="6" width="152" height="4"/><rect class="lb-ok" x="{x0}" y="6" width="{round(max(x1 - x0, 1), 1)}" height="4"/>{ticks}{mark}</svg>')


LAYERS = (("execution", "Simulator execution"), ("measurement", "Measurement"), ("model", "Model applicability"), ("scenario", "Scenario validity"),
          ("limits", "Against the limits"))
_LAYER_MARK = {"established": ("✓", "ok"), "measured": ("✓", "ok"), "within": ("✓", "ok"), "not_established": ("✕", "no"), "violated": ("✕", "no"),
               "differs": ("✕", "no"),
               "none": ("–", "na"), "not_assessed": ("–", "na"), "not_needed": ("–", "na"), "not_compared": ("–", "na"), "undecided": ("≈", "na")}


def basis(r: dict) -> str:
    """The five layers of a simulated result (spice.contract): which are established, and what is missing and how to state it."""
    ev = r.get("evaluation") or {}
    if not ev:
        return ""
    rows = []
    for key, name in LAYERS:
        st = str((ev.get(key) or {}).get("state", ""))
        mark, cls = _LAYER_MARK.get(st, ("?", "na"))
        rows.append(f'<li class="ly ly-{cls}"><span class="mark" aria-hidden="true">{mark}</span>{esc(name)}: {esc(st.replace("_", " "))}</li>')
    board = ev.get("board") or {}
    if board.get("state"):
        mark, cls = _LAYER_MARK.get(board["state"], ("–", "na"))
        rows.append(f'<li class="ly ly-{cls}" title="{esc(board.get("detail", ""))}"><span class="mark" aria-hidden="true">{mark}</span>'
                    f'Board: {esc(board["state"].replace("_", " "))}</li>')
    return f'<ul class="basis" aria-label="What the verdict rests on">{"".join(rows)}</ul>'


def missing(r: dict) -> str:
    ev = r.get("evaluation") or {}
    gaps = [(k, g) for k in ("model", "scenario") for g in (ev.get(k) or {}).get("missing", [])]
    if not gaps:
        return ""
    items = "".join(f'<li><b>{esc(dict(LAYERS)[k].lower())}</b> (withholds {esc(g.get("withholds"))}): {esc(g.get("fact"))}'
                    + (f'<div class="how">To establish it: {esc(g["how"])}</div>' if g.get("how") else "") + "</li>" for k, g in gaps[:8])
    return f'<ul class="missing" aria-label="Facts not established">{items}</ul>'


def _measured(r: dict) -> str:
    """The numbers. Where a simulated result has no verified verdict they are shown as simulation output, without pass styling."""
    bare = bool(r.get("evaluation")) and r.get("verdict") not in ("pass", "fail") and bool(r.get("measurements"))
    inner = _measured_rows(r)
    return f'<div class="unverified"><div class="tag">Simulation output, not a verified result</div>{inner}</div>' if bare else inner


def _measured_rows(r: dict) -> str:
    out, aside, limits = [], [], r.get("limits") or {}
    ms = r.get("measurements") or []
    for m in ms:
        unit = m.get("unit") or ""
        text = f'<span class="name">{esc(m.get("name"))}</span> <b class="num">{esc(_value(m.get("value"), unit))}</b>'
        if m.get("name") in ("margin", "numerical uncertainty"):
            aside.append(text)
            continue
        out.append(f'<div class="meas">{text}' + (f' <span class="dim">{esc(m["detail"])}</span>' if m.get("detail") else "")
                   + limit_bar(_num(m.get("value")), _quantity(limits.get("min"), unit), _quantity(limits.get("max"), unit),
                               r.get("verdict") in ("pass", "fail"), r.get("verdict") == "fail") + "</div>")
    unit = ms[0].get("unit") or "" if ms else ""
    if limits:
        out.append('<div class="lims">limits ' + ", ".join(f'{esc(k)}&nbsp;<span class="num">{esc(_limit(v, unit if k in ("min", "max") else ""))}</span>'
                                                           for k, v in limits.items() if v is not None) + "</div>")
    if aside:
        out.append(f'<div class="lims">{", ".join(aside)}</div>')
    return "".join(out) or '<span class="dim">no measurement</span>'


def _rows_of(r: dict) -> list | None:
    """The placement row records of a result (mfg.placement_position), or None."""
    rows = (r.get("scope") or {}).get("rows") if isinstance(r.get("scope"), dict) else None
    return rows if isinstance(rows, list) and all(isinstance(x, dict) for x in rows) else None


def _scope(scope: dict) -> str:
    rows = scope.get("rows")
    scope = {k: v for k, v in scope.items() if k != "analysis"}      # shown in its own section
    if isinstance(rows, list) and all(isinstance(x, dict) for x in rows):       # placement rows: a table below the requirements
        scope["rows"] = f"{len(rows)} part(s), in the table of placement rows"
    return "; ".join(f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else json.dumps(v) if isinstance(v, dict) else v}" for k, v in scope.items())


def summary(rep: dict) -> str:
    key, text = OUTCOMES.get(rep.get("outcome"), ("not_verified", "Unknown outcome"))
    p, c = rep.get("project") or {}, rep.get("counts") or {}
    tiles = "".join(f'<div class="tile {"" if c.get(k) else "zero"}">{chip(k)}<b>{int(c.get(k) or 0)}</b></div>' for k in VERDICTS)
    warn = [f"The {x} file named by the project does not exist." for x in rep.get("missing_artifacts") or []]
    warn += [str(v) for v in (rep.get("load_errors") or {}).values()]
    warn += [str(w)[:1].upper() + str(w)[1:] + "." for w in [*(rep.get("notes") or []), *(rep.get("lineage_warnings") or [])]]
    if rep.get("changed_during_run"):
        warn.append("Files changed while the run was in progress: " + ", ".join(map(str, rep["changed_during_run"])) + ". Verdicts were withdrawn.")
    total = len(rep.get("requirements") or [])
    return (f'<div class="outcome v-{key}"><span class="mark" aria-hidden="true">{VERDICTS[key][0]}</span><div><strong>{esc(str(rep.get("outcome")).upper())}</strong> '
            f'<span>{esc(text if total else "The intent file states no requirement, so nothing was verified")}.</span></div></div>'
            f'<div class="tiles">{tiles}</div>'
            + (f'<p class="dim">{esc(p.get("title"))}{" · Requirements from: " + esc(p.get("source")) if p.get("source") else ""}</p>' if p.get("title") or p.get("source") else "")
            + ('<ul class="warns" aria-label="Warnings">' + "".join(f"<li>{esc(w)}</li>" for w in warn) + "</ul>" if warn else ""))


def requirements(rep: dict) -> str:
    rows, notes = [], {}
    for r in rep.get("requirements") or []:
        params = {k: v for k, v in (r.get("params") or {}).items() if k not in ("min", "max")}
        status, validity = r.get("status"), r.get("validity")
        cav = [notes.setdefault(str(c), len(notes) + 1) for c in r.get("caveats") or []]
        caveats = "".join(f"<li>{esc(c)}</li>" for c in r["caveats"]) if 0 < len(cav) <= 2 else ""
        if len(cav) > 2:
            caveats = f'<li>{len(cav)} caveats, listed below the table: {", ".join(map(str, cav))}</li>'
        rows.append(
            f'<tr data-verdict="{esc(r.get("verdict"))}" data-kind="{esc(r.get("kind"))}" data-engine="{esc(r.get("engine") or "none")}">'
            f'<td class="c-verdict" data-h="Verdict">{chip(r.get("verdict"))}</td>'
            f'<td data-h="Requirement"><b class="id">{esc(r.get("id"))}</b> <code>{esc(r.get("kind"))}</code>'
            + (f'<div>{esc(r["text"])}</div>' if r.get("text") else "")
            + (f'<div class="dim">scenario {esc(r["scenario"])}</div>' if r.get("scenario") else "")
            + (f'<div class="dim">source: {esc(r["source"])}</div>' if r.get("source") else "")
            + (f'<details><summary>parameters</summary><pre>{esc(json.dumps(params, indent=1, ensure_ascii=False))}</pre></details>' if params else "")
            + f'</td><td data-h="Measured">{_measured(r)}</td>'
            f'<td data-h="Reason">{esc(r.get("reason"))}' + missing(r) + diagnoses((r.get("evaluation") or {}).get("diagnosis"))
            + (f'<ul class="caveats" aria-label="Caveats">{caveats}</ul>' if caveats else "") + "</td>"
            f'<td data-h="Evidence"><div><span class="dim">{esc(r.get("engine") or "no engine")} run:</span> <span class="st st-{esc(status)}">{esc(str(status).replace("_", " "))}</span></div>'
            f'<div class="val val-{esc(validity)}">{esc(VALIDITY.get(validity, validity))}</div>' + basis(r)
            + (f'<details><summary>scope</summary>{esc(_scope(r["scope"]))}</details>' if r.get("scope") else "") + "</td></tr>")
    if not rows:
        return '<p class="empty">The intent file states no requirement.</p>'
    placed = "".join(f'<h3>Placement rows of {esc(r.get("id"))} {chip(r.get("verdict"))}</h3>{placement_rows(_rows_of(r))}'
                     for r in rep.get("requirements") or [] if _rows_of(r) is not None)
    return ('<div class="scroll"><table class="reqs stack"><thead><tr><th>Verdict</th><th>Requirement</th><th>Measured and limits</th><th>Reason</th>'
            f'<th>Evidence</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            + placed + ('<h3>Caveats of these verdicts</h3><ol class="caveats">' + "".join(f"<li>{esc(c)}</li>" for c in notes) + "</ol>" if notes else ""))


def findings(rep: dict) -> str:
    groups: dict = {}
    for f in rep.get("findings") or []:
        groups.setdefault(str(f.get("engine")), []).append(f)
    if not groups:
        return '<p class="empty">No engine reported a finding. Engines that did not run report nothing; see Engines.</p>'
    out = []
    for name, fs in groups.items():
        rows = "".join(f'<tr><td class="sev sev-{esc(f.get("severity"))}">{esc(f.get("severity"))}</td><td><code>{esc(f.get("kind"))}</code></td><td>{esc(f.get("message"))}'
                       + diagnoses((f.get("detail") or {}).get("diagnosis") if isinstance(f.get("detail"), dict) else None) + "</td></tr>"
                       for f in fs[:500])
        out.append(f'<h3>{esc(name)} <span class="dim">{len(fs)}</span></h3><div class="scroll"><table class="stack"><thead><tr><th>Severity</th><th>Kind</th><th>Finding</th>'
                   f'</tr></thead><tbody>{rows}</tbody></table></div>' + (f'<p class="dim">{len(fs) - 500} more in the JSON report.</p>' if len(fs) > 500 else ""))
    return "".join(out)


# ---- placement rows, diagnoses and recommendations

def _mm(v, unit: str = "mm") -> str:
    n = _num(v)
    return "-" if n is None else f"{n:.6g} {unit}".rstrip()


def _signed(v, unit: str) -> str:
    n = _num(v)
    return "-" if n is None else f"{n:+.4g} {unit}"


_ROW_RESULT = {"pass": "pass", "fail": "fail"}


def _row_result(result) -> str:
    """pass and fail as verdict chips; anything else (not compared) as an open question, never as a pass."""
    if result in _ROW_RESULT:
        return chip(_ROW_RESULT[result])
    return f'<span class="chip v-not_verified"><span class="mark" aria-hidden="true">?</span>{esc(str(result or "not compared").capitalize())}</span>'


def _where(what, frm, status, extra="") -> str:
    """A stated value, where it was stated and with what status ("not established" when nothing states it)."""
    if what in (None, ""):
        return '<span class="ly-no">not established</span>'
    return (f"{esc(what)}" + (f'<div class="dim">from {esc(frm)}</div>' if frm else "") + (f'<div class="dim">{esc(extra)}</div>' if extra else "")
            + (f'<div class="pst pst-{esc(str(status).replace(" ", "_"))}">{esc(status)}</div>' if status else ""))


def placement_rows(rows: list) -> str:
    """One line per compared part of a placement requirement (``scope['rows']`` of mfg.placement_position): expected and observed
    position and rotation, the difference, the tolerance and where it came from, and where the point and the zero rotation came from."""
    if not rows:
        return '<p class="empty">No part was compared.</p>'
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        e, o, d, t, c = (r.get(k) if isinstance(r.get(k), dict) else {} for k in ("expected", "observed", "error", "tolerance", "convention"))
        exp = (f'<span class="num">{esc(_mm(e.get("x"), ""))}, {esc(_mm(e.get("y"), ""))}</span>' if _num(e.get("x")) is not None else '<span class="ly-no">position not established</span>')
        exp += "<br>" + (f'<span class="num">{esc(_mm(e.get("rotation"), "deg"))}</span>' if _num(e.get("rotation")) is not None else '<span class="ly-no">rotation not established</span>')
        obs = f'<span class="num">{esc(_mm(o.get("x"), ""))}, {esc(_mm(o.get("y"), ""))}</span><br><span class="num">{esc(_mm(o.get("rotation"), "deg"))}</span>'
        diff = ((f'<span class="num">{esc(_mm(d.get("position_mm")))}</span> <span class="dim">({esc(_signed(d.get("dx_mm"), ""))}, {esc(_signed(d.get("dy_mm"), "mm"))})</span>'
                 if _num(d.get("position_mm")) is not None else '<span class="dim">position not compared</span>')
                + "<br>" + (f'<span class="num">{esc(_signed(d.get("rotation_deg"), "deg"))}</span>' if _num(d.get("rotation_deg")) is not None else '<span class="dim">rotation not compared</span>'))
        tol = (f'<span class="num">{esc(_mm(t.get("position_mm")))}</span>' + (f' <span class="dim">from {esc(t.get("from"))}' + (f": {esc(t['source'])}" if t.get("source") else "") + "</span>" if t.get("from") else "")
               + f'<br><span class="num">{esc(_mm(t.get("rotation_deg"), "deg"))}</span>'
               + (f' <span class="dim">from {esc(t.get("rotation_from"))}' + (f": {esc(t['rotation_source'])}" if t.get("rotation_source") else "") + "</span>" if t.get("rotation_from") else ""))
        point = _where(c.get("point"), c.get("point_from"), c.get("point_status"), c.get("location") or "")
        zero = _where(None if c.get("rotation_offset") is None else f'{_mm(c.get("rotation_offset"), "deg")} offset', c.get("rotation_from"), c.get("rotation_status"))
        ref = "; ".join(x for x in (c.get("reference"), c.get("source")) if x)
        clash = "".join(f'<div class="ly-no">{esc(x.get("field"))}: {esc(" and ".join(map(str, x.get("entries") or [])))} disagree</div>' for x in r.get("clashes") or [] if isinstance(x, dict))
        out.append(f'<tr data-result="{esc(r.get("result"))}"><td data-h="Part"><b class="id">{esc(r.get("ref"))}</b><div class="dim">{esc(r.get("footprint"))}, {esc(r.get("side"))}</div></td>'
                   f'<td data-h="Result">{_row_result(r.get("result"))}{clash}</td><td data-h="Expected">{exp}</td><td data-h="Observed">{obs}</td><td data-h="Difference">{diff}</td>'
                   f'<td data-h="Tolerance">{tol}</td><td data-h="Point">{point}</td><td data-h="Zero rotation">{zero}</td>'
                   f'<td data-h="Stated by">{esc(ref) or "-"}</td></tr>')
    return ('<div class="scroll"><table class="prows stack"><thead><tr><th>Part</th><th>Result</th><th>Expected x, y (mm), rotation</th><th>Observed</th>'
            '<th>Difference</th><th>Tolerance and where it comes from</th><th>Point</th><th>Zero rotation</th><th>Reference, source</th></tr></thead>'
            f'<tbody>{"".join(out)}</tbody></table></div>'
            '<p class="dim">Positions in mm in the stated frame. A status (documented, derived, user) is what the requirement file says about a convention; '
            'it is reported, not checked.</p>')


_DIAG = {"scenario": "In the scenario", "model": "In the model bindings", "design": "In the netlist itself"}


def diagnosis(d: dict) -> str:
    """One diagnosis of a simulation that could not be decided (spice.deck): the nodes, every attached pin and why it gives no DC path,
    the missing fact, the remedy and a template whose values are placeholders."""
    if not isinstance(d, dict):
        return ""
    cls = str(d.get("class") or "")
    word = "Held only through junctions" if d.get("kind") == "held_by_junctions" else _DIAG.get(cls, cls or "Diagnosis")
    rows = lambda items, keys: "".join("<tr>" + "".join(f"<td>{esc(x.get(k, ''))}</td>" for k in keys) + "</tr>" for x in items if isinstance(x, dict))  # noqa: E731
    out = [f'<div class="diag diag-{esc(cls)}"><div><b>{esc(word)}</b>' + (f' <span class="dim">nets {esc(", ".join(map(str, d.get("nets") or [])))}</span>' if d.get("nets") else "")
           + f'</div><p>{esc(d.get("summary"))}</p>']
    pins, other, held, runs = (d.get(k) or [] for k in ("pins", "other", "held_by", "runs"))
    if pins:
        out.append('<table class="dpins"><thead><tr><th>Pin</th><th>What it is</th><th>Role</th><th>Why it gives no DC path</th></tr></thead>'
                   f'<tbody>{rows(pins, ("pin", "kind", "role", "why"))}</tbody></table>')
    if other:
        out.append('<table class="dpins"><thead><tr><th>Element</th><th>What it is</th><th>Why it gives no DC path</th></tr></thead>'
                   f'<tbody>{rows(other, ("element", "kind", "why"))}</tbody></table>')
    if held:
        out.append('<table class="dpins"><thead><tr><th>Held through</th><th>What it is</th><th>How</th></tr></thead>'
                   f'<tbody>{rows(held, ("pin", "kind", "via"))}</tbody></table>')
    if runs:
        out.append('<table class="dpins"><thead><tr><th>Net</th><th>Finer run</th><th>Other run</th><th>Where</th></tr></thead><tbody>'
                   + "".join(f'<tr><td>{esc(x.get("net"))}</td><td class="num">{esc(_value(x.get("fine"), "V"))}</td><td class="num">{esc(_value(x.get("coarse"), "V"))}</td>'
                             f'<td>{esc(x.get("at"))}</td></tr>' for x in runs if isinstance(x, dict)) + "</tbody></table>")
    if d.get("missing"):
        out.append(f'<div><b>Missing:</b> {esc(d["missing"])}</div>')
    if d.get("remedy"):
        out.append(f'<div><b>Remedy:</b> {esc(d["remedy"])}</div>')
    if d.get("template"):
        out.append(f'<pre class="template">{esc(d["template"])}</pre>')
    return "".join(out) + "</div>"


def diagnoses(items, title: str = "diagnosis") -> str:
    items = [d for d in items or [] if isinstance(d, dict)]
    if not items:
        return ""
    return f'<details class="diags" open><summary>{esc(title)} ({len(items)})</summary>{"".join(diagnosis(d) for d in items)}</details>'


REC_CATEGORY = {"missing_requirement": "Missing requirement", "requirement_scope": "Requirement scope", "unexplained_miss": "Unexplained miss",
                "incomplete_model": "Incomplete model", "inadequate_scenario": "Inadequate scenario", "artifact_currency": "Artifact currency",
                "unsupported_capability": "Unsupported capability"}
OPEN_RECS = 5      # shown unfolded per group


def _recommendation(r: dict, open_: bool, actions: bool) -> str:
    p = r.get("priority") if isinstance(r.get("priority"), dict) else {}
    tags = [f'{int(p["uncovered_defects"])} unnoticed defect(s)'] if _num(p.get("uncovered_defects")) else []
    tags.append(f'addresses {esc(r.get("addresses"))}')
    if p.get("critical"):
        tags.append("critical: " + ", ".join(esc(c.get("part")) for c in p["critical"] if isinstance(c, dict)))
    if p.get("engine_available") is False:
        tags.append("its engine is not available here")
    if p.get("deliberate_exclusion"):
        tags.append("deliberate exclusion, listed to be confirmed")
    ev = [e for e in r.get("evidence") or [] if isinstance(e, dict)]
    body = [f'<div><b>Gap:</b> {esc(r.get("gap"))}</div>', f'<div><b>Establish:</b> {esc(r.get("missing_information"))}</div>']
    if ev:
        body.append(f'<div><b>Evidence</b> ({len(ev)}):</div><ul class="ev">' + "".join(f"<li>{esc(_evidence_text(e))}</li>" for e in ev[:12]) + "</ul>"
                    + (f'<p class="dim">{len(ev) - 12} more in the JSON report.</p>' if len(ev) > 12 else ""))
    if r.get("why"):
        body.append(f'<div class="dim">{esc(r["why"])}</div>')
    if r.get("template"):
        body.append(f'<div><b>Template</b> <span class="dim">(every value is for the engineer to state)</span></div><pre class="template">{esc(r["template"])}</pre>')
    test = r.get("targeted_test")
    if test:
        run = targeted_run(test) if actions else None
        body.append(f'<div><b>Targeted test:</b> <code>{esc(test)}</code></div>'
                    + (f'<button type="button" class="run-targeted" data-run="{esc(json.dumps(run))}">Run this targeted coverage</button>' if run else ""))
    kind = f' <code>{esc(r["requirement_kind"])}</code>' if r.get("requirement_kind") else ""
    return (f'<details class="rec rec-{esc(r.get("basis"))}"{" open" if open_ else ""}><summary><b class="id">{esc(r.get("id"))}</b> '
            f'{esc(REC_CATEGORY.get(r.get("category"), r.get("category")))}{kind} <span class="dim">[{"; ".join(tags)}]</span></summary>{"".join(body)}</details>')


def recommendations(recs, notes=(), actions: bool = False) -> str:
    """Recommendations of a report (recommend.py), observed ones and general ones apart. ``actions``: a button that starts the
    targeted coverage run of a recommendation (the browser application only)."""
    if recs is None:
        return ('<p class="empty">This report carries no recommendations (it was written before they were added); '
                '<code>circuitique recommend</code> on its JSON report makes them.</p>')
    recs = [r for r in recs if isinstance(r, dict)]
    obs = [r for r in recs if r.get("basis") == "observed"]
    gen = [r for r in recs if r.get("basis") != "observed"]
    out = ['<p class="dim">Each names a fact to establish from the design intent, a data sheet or the assembler, and the kind of requirement that '
           'states it. None states a value or changes a verdict; whether a new requirement notices the defect is shown only by running its test.</p>',
           f'<h3>Observed <span class="dim">{len(obs)}: from executed mutants and verification results</span></h3>',
           "".join(_recommendation(r, i < OPEN_RECS, actions) for i, r in enumerate(obs)) or '<p class="empty">None.</p>',
           f'<h3>General <span class="dim">{len(gen)}: from the project file alone, not observed on a mutant or a result</span></h3>',
           "".join(_recommendation(r, False, actions) for r in gen) or '<p class="empty">None.</p>']
    notes = [n for n in notes or [] if n]
    if notes:
        out.append('<h4>What limits them</h4><ul class="notes">' + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul>")
    return "".join(out)


def selection(cov: dict) -> str:
    """What a coverage campaign was restricted to. A targeted campaign's counts are about its selected mutants only."""
    s = cov.get("selection")
    if not isinstance(s, dict):
        return ""
    engines = ", ".join(map(str, s.get("engines") or []))
    if not _targeted(cov):
        return (f'<ul class="warns"><li>Only {esc(engines)} {"was" if len(s.get("engines") or []) == 1 else "were"} run; the checks of the other engines were not '
                'evaluated.</li></ul>' if engines else "")
    clauses = " or ".join(" and ".join(map(str, k)) for k in s.get("clauses") or []) or " ".join(map(str, s.get("selectors") or []))
    n = int(_num(cov.get("planned")) or 0)
    named = "".join(f'<li>target <b>{esc(t.get("name"))}</b>' + (f": {esc(t.get('text'))}" if t.get("text") else "") + "</li>" for t in s.get("named") or [] if isinstance(t, dict))
    ops = [x for x in s.get("operators") or [] if isinstance(x, dict) and x.get("matched")]
    return (f'<div class="targeted"><div><b>Targeted campaign.</b> Selection: <code>{esc(clauses)}</code></div>' + (f"<ul>{named}</ul>" if named else "")
            + f'<div>Engines run: {esc(engines) + "; the checks of the other engines were not evaluated" if engines else "all"}.</div>'
            + f'<p><b>The counts below are about {"this selected mutant" if n == 1 else f"these {n} selected mutants"} only.</b> They are not the coverage of the project '
              'and say nothing about what was not selected.</p>'
            + _fold("Operators that made mutants for this selection", len(ops), _table(("Operator", "Targets", "Matched", "Made"), [
                (x.get("operator"), int(_num(x.get("targets")) or 0), int(_num(x.get("matched")) or 0), int(_num(x.get("made")) or 0)) for x in ops]))
            + (f'<p class="dim">{len(s.get("unmatched_operators") or [])} operator(s) made no mutant for this selection (reasons in the JSON report).</p>' if s.get("unmatched_operators") else "")
            + "</div>")


# ---- waveforms

W, H, L, R, T, B = 800, 260, 72, 30, 12, 36     # the same geometry is used by charts.js
MAX_TRACES = 4


def _ticks(a: float, b: float, log: bool) -> list:
    if log:
        lo, hi = math.ceil(math.log10(a) - 1e-9), math.floor(math.log10(b) + 1e-9)
        step = max(1, round((hi - lo) / 8))
        out = [10.0 ** k for k in range(lo, hi + 1, step)]
        if len(out) >= 2:
            return out
    raw = (b - a) / 6
    if not raw > 0:
        return [a]
    mag = 10.0 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 5, 10) if s * mag >= raw * 0.999)
    k = math.ceil(a / step - 1e-9)
    return [(k + i) * step for i in range(60) if (k + i) * step <= b + step * 1e-9]


def annotation(a: dict, unit: str, x_unit: str, log: bool, x: tuple) -> dict | None:
    """What one waveform annotation draws in a panel of ``unit``: a shaded range, horizontal limits, levels, vertical lines.

    ``min`` / ``max`` are the requirement's limits in the requirement's unit: horizontal when that is the panel's unit, vertical
    when it is the unit of the x axis (a settling time counts from the start of its window), otherwise not drawable."""
    g = lambda k: _num(a.get(k))  # noqa: E731
    u, kind, at, x0, x1 = a.get("unit"), a.get("type"), g("x"), g("x0"), g("x1")
    lo, hi = (g("min"), g("max")) if u in (unit, None) else (None, None)
    if at is not None and (lo is not None or hi is not None):     # limits at one point only
        k = 0.02
        x0, x1 = (at * (x[1] / x[0]) ** -k, at * (x[1] / x[0]) ** k) if log else (at - k * (x[1] - x[0]), at + k * (x[1] - x[0]))
    out = {"label": str(a.get("requirement") or ""), "x0": x0, "x1": x1, "lines": [(at, "")] if at is not None else [],
           "band": (g("y0"), g("y1")) if kind == "band" and (g("y0") is not None or g("y1") is not None) else (lo, hi),
           "levels": [g("y")] if kind == "level" and g("y") is not None and at is None else []}
    if u == x_unit == "Hz":
        out["lines"] += [(v, k) for k in ("min", "max") if (v := g(k)) is not None]
    if u == x_unit == "s" and kind == "band" and x0 is not None and g("max") is not None:
        out["lines"].append((x0 + g("max"), "max"))
    return out if out["levels"] or out["lines"] or out["band"] != (None, None) else None


def _trace_of(req: dict, names: list) -> str | None:
    """The trace a requirement looks at, by the name the simulation engine gives it."""
    p = req.get("params") or {}
    want = [f"{p.get('at')} - {p.get('ref')}", p.get("at"), f"{p.get('part')} {str(req.get('kind')).split('.')[-1]}"]
    return next((n for w in want for n in names if n == w), None)


def _panel(wave: dict, unit: str, traces: list, notes: list, label: str) -> str:
    xs = [_num(v) for v in wave["x"]]
    ys = [[_num(v) for v in t.get("y") or []][:len(xs)] for t in traces]
    vals = [v for y in ys for v in y if v is not None]
    good = [v for v in xs if v is not None]
    if len(good) < 2 or not vals:
        return f'<p class="empty">{esc(label)}: the data holds no plottable point.</p>'
    log = wave.get("kind") == "ac" and min(good) > 0
    x0, x1 = min(good), max(good)
    if not x1 > x0:
        return f'<p class="empty">{esc(label)}: the data covers a single point.</p>'
    notes = [n for a in notes if (n := annotation(a, unit, wave.get("x_unit") or "", log, (x0, x1)))]
    lines = [v for n in notes for v in (*n["band"], *n["levels"]) if v is not None]
    a, b = min(vals), max(vals)
    reach = 2 * ((b - a) or abs(b) or 1.0)      # a limit far away from the data is named at the edge instead of flattening the data
    lines = [v for v in lines if a - reach <= v <= b + reach]
    y0, y1 = min(vals + lines), max(vals + lines)
    pad = (y1 - y0) * 0.06 or abs(y1) * 0.05 or 1.0
    y0, y1 = y0 - pad, y1 + pad
    fx = (lambda v: L + (W - L - R) * (math.log(v / x0) / math.log(x1 / x0))) if log else (lambda v: L + (W - L - R) * (v - x0) / (x1 - x0))
    fy = lambda v: H - B - (H - T - B) * (v - y0) / (y1 - y0)  # noqa: E731
    s = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{esc(label)}" tabindex="0">']
    for v in _ticks(y0, y1, False):
        s.append(f'<path class="grid" d="M{L} {fy(v):.1f}H{W - R}"/><text class="tick" x="{L - 6}" y="{fy(v) + 4:.1f}" text-anchor="end">{esc(show(0.0 if abs(v) < pad * 1e-9 else v, unit, 4))}</text>')
    s.append('<g class="xt">' + "".join(f'<path class="grid" d="M{fx(v):.1f} {T}V{H - B}"/><text class="tick" x="{fx(v):.1f}" y="{H - B + 16}" text-anchor="middle">'
                                        f'{esc(show(v, wave.get("x_unit") or "", 4))}</text>' for v in _ticks(x0, x1, log)) + "</g>")
    s.append(f'<text class="axis" x="{(L + W - R) / 2}" y="{H - 4}" text-anchor="middle">{esc(wave.get("x_label") or "")}</text>')
    s.append(f'<svg class="plot" x="{L}" y="{T}" width="{W - L - R}" height="{H - T - B}" viewBox="{L} {T} {W - L - R} {H - T - B}">')
    used, vert = [], {}
    for n in notes:
        a, b = max(x0, n["x0"] if n["x0"] is not None else x0), min(x1, n["x1"] if n["x1"] is not None else x1)
        lo, hi = n["band"]
        if lo is not None and hi is not None and b > a:
            top, bot = max(T, fy(hi)), min(H - B, fy(lo))
            s.append(f'<rect class="band" data-a="{a!r}" data-b="{b!r}" x="{fx(a):.1f}" y="{min(top, bot):.1f}" width="{fx(b) - fx(a):.1f}" height="{abs(bot - top):.1f}"/>')
        for v, name in ((lo, "min"), (hi, "max"), *((v, "level") for v in n["levels"])):
            if v is not None and b > a:
                if not y0 <= v <= y1:
                    used.append((float(T) if v > y1 else float(H - B - 10), f'{n["label"]} {name} {show(v, unit, 4)} (off scale)', a, b))
                    continue
                s.append(f'<path class="lim" data-a="{a!r}" data-b="{b!r}" data-y="{fy(v):.1f}" d="M{fx(a):.1f} {fy(v):.1f}H{fx(b):.1f}"/>')
                used.append((fy(v), f'{n["label"]} {name} {show(v, unit, 4)}', a, b))
        for v, name in n["lines"]:
            if x0 <= v <= x1:
                vert.setdefault(f'{name} {show(v, wave.get("x_unit") or "", 4)}', (v, []))[1].append(n["label"])
    spots: list = []
    for text, (v, who) in sorted(vert.items(), key=lambda kv: kv[1][0]):
        row = sum(1 for q in spots if abs(q - fx(v)) < 130)
        spots.append(fx(v))
        s.append(f'<path class="lim" data-x="{v!r}" d="M{fx(v):.1f} {T}V{H - B}"/><text class="limt" data-x="{v!r}" x="{fx(v) + 4:.1f}" y="{H - B - 5 - 13 * (row % 12)}">'
                 f'{esc(", ".join(dict.fromkeys(who)))} {esc(text)}</text>')
    for i, y in enumerate(ys):
        d, pen = [], False
        for xv, yv in zip(xs, y):
            if xv is None or yv is None or (log and xv <= 0):
                pen = False
                continue
            d.append(f'{"L" if pen else "M"}{fx(xv):.1f} {fy(yv):.1f}')
            pen = True
        s.append(f'<path class="trace t{i}" data-i="{i}" d="{"".join(d)}"/>')
    placed: list = []
    for y, text, a, b in sorted(used):
        ty = y - 4 if y > T + 14 else y + 13
        while any(abs(ty - q) < 13 for q in placed):
            ty += 13
        if ty > H - B - 2:
            continue
        placed.append(ty)
        s.append(f'<text class="limt" data-a="{a!r}" data-b="{b!r}" x="{min(max(fx(a), L), W - 180) + 4:.1f}" y="{ty:.1f}">{esc(text)}</text>')
    s.append('<path class="cross" d=""/></svg></svg>')
    legend = "".join(f'<button type="button" class="key" data-i="{i}" aria-pressed="true"><svg viewBox="0 0 20 8" aria-hidden="true"><path class="trace t{i}" d="M0 4H20"/></svg>{esc(t.get("name"))}</button>'
                     for i, t in enumerate(traces))
    data = {"x": xs, "y": ys, "names": [str(t.get("name")) for t in traces], "unit": unit, "x_unit": wave.get("x_unit") or "", "log": log,
            "d": [x0, x1, y0, y1]}
    stats = "".join(f'<tr><td>{esc(t.get("name"))}</td>' + "".join(f'<td class="num">{esc(show(v, unit))}</td>' for v in (k[0], min(k), max(k), k[-1])) + "</tr>"
                    for t, y in zip(traces, ys) if (k := [v for v in y if v is not None]))
    return (f'<figure class="wave"><figcaption>{esc(label)}</figcaption><div class="legend">{legend}<button type="button" class="reset" hidden>Reset zoom</button></div>'
            f'<div class="scroll">{"".join(s)}</div><output class="readout" aria-live="off">Point at the plot, or focus it and use the arrow keys, to read values. Drag to zoom.</output>'
            f'<details><summary>Table</summary><div class="scroll"><table><thead><tr><th>Trace</th><th>First</th><th>Minimum</th><th>Maximum</th><th>Last</th></tr></thead><tbody>{stats}</tbody></table></div>'
            f'</details>{data_block(data)}</figure>')


def waveforms(rep: dict) -> str:
    waves = rep.get("waveforms") or {}
    out = []
    for name, w in waves.items():
        if not isinstance(w, dict) or not isinstance(w.get("x"), list) or not isinstance(w.get("traces"), list):
            out.append(f'<h3>{esc(name)}</h3><p class="empty">The stored waveform has no readable data.</p>')
            continue
        reqs = {r.get("id"): r for r in rep.get("requirements") or []}
        names = [str(t.get("name")) for t in w["traces"]]
        notes = [(a, a.get("trace") or _trace_of(reqs.get(a.get("requirement"), {}), names)) for a in w.get("annotations") or [] if isinstance(a, dict)]
        out.append(f'<h3 class="id">{esc(name)} <span class="dim">{esc(w.get("kind"))}</span></h3>')
        units: dict = {}
        for t in w["traces"]:
            units.setdefault(str(t.get("unit") or ""), []).append(t)
        for unit, ts in units.items():
            for i in range(0, len(ts), MAX_TRACES):
                part = ts[i:i + MAX_TRACES]
                here = {str(t.get("name")) for t in part}
                mine = [a for a, t in notes if (t in here if t is not None else a.get("unit") in (unit, None, w.get("x_unit")))]
                out.append(_panel(w, unit, part, mine, f"{name}: {', '.join(str(t.get('name')) for t in part)}"))
    return "".join(out) or '<p class="empty">No engine produced a waveform in this run.</p>'


# ---- coverage

def _tags(counts: dict) -> str:
    return " ".join(f'<span class="o o-{k}" title="{esc(CELLS[k][1])}">{CELLS[k][0]}&#8202;{n}</span>' for k in CELLS if (n := counts.get(k)))


def coverage_matrix(cov: dict) -> str:
    cols = cov.get("columns") or []
    rows: dict = {}
    for m in cov.get("mutants") or []:
        if m.get("state") == "executed":
            rows.setdefault((m.get("category"), m.get("defect_class")), []).append(m)
    if not rows:
        return '<p class="empty">No mutant was executed, so there is nothing to tabulate.</p>'
    out, last = [], None
    order = list(CATEGORY)
    for (cat, cls), ms in sorted(rows.items(), key=lambda kv: (order.index(kv[0][0]) if kv[0][0] in order else 9)):
        if cat != last:
            out.append(f'<tr class="group"><th colspan="{len(cols) + 2}" scope="rowgroup">{esc(CATEGORY.get(cat, cat))}</th></tr>')
            last = cat
        tds = []
        for c in cols:
            n: dict = {}
            for m in ms:
                o = (m.get("cells") or {}).get(c["key"], {}).get("outcome", "not_evaluated")
                n[o] = n.get(o, 0) + 1
            tds.append(f"<td>{_tags(n)}</td>")
        out.append(f'<tr><th scope="row">{esc(cls)}</th><td class="num">{len(ms)}</td>{"".join(tds)}</tr>')
    legend = "".join(f'<li><span class="o o-{k}">{v[0]}</span> <b>{v[1]}</b>: {v[2]}</li>' for k, v in CELLS.items())
    return (f'<div class="scroll"><table class="matrix"><thead><tr><th>Defect class</th><th class="num">Mutants</th>{"".join("<th>" + esc(c.get("title")) + "</th>" for c in cols)}</tr></thead>'
            f'<tbody>{"".join(out)}</tbody></table></div><details open class="key"><summary>What the letters mean</summary><ul class="cells">{legend}</ul></details>')


def _table(head, rows, empty="None.") -> str:
    if not rows:
        return f'<p class="empty">{esc(empty)}</p>'
    return ('<div class="scroll"><table><thead><tr>' + "".join(f'<th{" class=num" if isinstance(c, int) else ""}>{esc(h)}</th>' for h, c in zip(head, rows[0])) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f'<td class="num">{c}</td>' if isinstance(c, int) else f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table></div>")


def _fold(title: str, n: int, body: str, opened=False) -> str:
    return f'<details class="fold"{" open" if opened else ""}><summary>{esc(title)} <span class="dim">{n}</span></summary>{body}</details>' if n else ""


def coverage(cov: dict | None, actions: bool = False) -> str:
    """The campaign: what it was restricted to, counts, matrix, gaps and its recommendations. ``actions``: see ``recommendations``."""
    if not cov:
        return '<p class="empty">No coverage campaign is attached to this report, so nothing here says how well the requirements were evaluated.</p>'
    a, st = cov.get("analysis") or {}, cov.get("states") or {}
    title = {c["key"]: c.get("title") or c["key"] for c in cov.get("columns") or []}
    name = lambda k: title.get(k, k)  # noqa: E731
    tiles = [("Defects executed", a.get("defects_executed", 0)), ("Detected", a.get("defects_detected", 0)), ("Pass withheld only", a.get("withheld_only", 0)),
             ("Not detected", len(a.get("residual") or [])), ("Controls executed", a.get("controls_executed", 0)), ("False alarms", len(a.get("controls_with_false_alarm") or []))]
    out = [selection(cov), '<div class="tiles">' + "".join(f'<div class="tile"><span>{esc(k)}</span><b>{int(v)}</b></div>' for k, v in tiles) + "</div>",
           f'<p class="dim">{int(cov.get("planned") or 0)} mutants made: ' + ", ".join(f"{int(v)} {esc(k)}" for k, v in st.items())
           + f'. Seed {esc(cov.get("seed"))}, at most {esc(cov.get("cap") or "all")} per operator. These are counts over the executed mutants; they say nothing about defects that were not tried.</p>']
    if cov.get("cancelled"):
        out.append('<ul class="warns"><li>The campaign was cancelled; the numbers cover only the mutants executed before that.</li></ul>')
    if cov.get("originals_unchanged") is False:
        out.append('<ul class="warns"><li>Files of the project changed while the campaign ran.</li></ul>')
    out += ["<h3>Checks and defect classes</h3>", coverage_matrix(cov)]
    out += ["<h3>Each check</h3>", _table(("Check", "Detected", "In scope", "Missed", "Withheld", "Blind", "Detected by no other check", "False alarms"), [
        (name(k), d.get("detected", 0), d.get("in_scope", 0), *(int(d.get("counts", {}).get(o, 0)) for o in ("missed", "withheld", "blind")), len(d.get("unique") or []),
         len(d.get("false_alarms") or [])) for k, d in (a.get("checks") or {}).items()], "No check had a requirement to evaluate.")]
    res = a.get("residual") or []
    out += ["<h3>Residual gaps</h3>", _table(("Mutant", "What was changed", "Outcome", "Missed by"), [
        (x.get("id"), x.get("description"), x.get("kind"), ", ".join(map(name, x.get("missed_by") or [])) or "-") for x in res],
        "Every executed defect made at least one requirement fail." if a.get("defects_executed") else "No defect was executed.")]
    if a.get("classes_without_a_check"):
        out.append("<h4>Defect classes no check examines</h4><ul>" + "".join(f"<li>{esc(c)}</li>" for c in a["classes_without_a_check"]) + "</ul>")
    reqs = a.get("requirements") or []
    idle = [r for r in reqs if r.get("state") != "sensitive"]
    out += ["<h3>Requirements not exercised</h3>", '<p class="dim">A requirement that never failed may be vacuous, or no executed mutant touched what it depends on.'
            + (" In a targeted campaign this says only that none of the selected mutants made it fail." if _targeted(cov) else "") + "</p>",
            _table(("Requirement", "Check", "On the unmutated project", "State", "Mutants in scope of its check"), [
                (r.get("id"), name(r.get("check")), r.get("baseline"), r.get("state"), int(r.get("in_scope_mutants_of_its_check") or 0)) for r in idle],
                "Every requirement failed on at least one executed mutant." if reqs else "The project states no requirement.")]
    parts = a.get("parts") or {}
    gaps = parts.get("gaps") or []
    out += ["<h3>Gaps by part</h3>", _table(("Part", "Aspect", "Wrong in", "Not noticed", "Noticed", "What could be added"), [
        (g.get("part"), g.get("aspect"), "every artifact" if g.get("where") == "design" else g.get("where"), len(g.get("mutants") or []), len(g.get("noticed") or []), g.get("suggest"))
        for g in gaps], "No executed single-part change went unnoticed.")]
    if "recommendations" in cov:
        out += ["<h3>Recommendations</h3>", recommendations(cov.get("recommendations"), cov.get("recommendation_notes"), actions)]
    un = parts.get("untested") or []
    out.append(_fold("Parts with facts no executed mutant changed", len(un), _table(("Part", "Aspects"), [(x.get("part"), ", ".join(x.get("aspects") or [])) for x in un])))
    infra = [m for m in cov.get("mutants") or [] if m.get("category") == "infrastructure" and m.get("state") == "executed"]
    loss = lambda m: (lambda x: f"{len(x.get('lost') or [])} of {len(x.get('tried') or [])} no longer noticed by the affected requirement, {len(x.get('undetected_now') or [])} by nothing" if x else "-")(m.get("sensitivity_loss"))  # noqa: E731
    out.append(_fold("Damage to the verification itself", len(infra), _table(("Mutant", "What was changed", "Seen as", "Defects tried again"), [
        (m.get("id"), m.get("description"), m.get("infrastructure") or (m.get("cells") or {}).get("evidence_guard", {}).get("outcome", "?"), loss(m)) for m in infra])))
    for what, text in (("equivalent", "Equivalent mutants (not counted)"), ("invalid", "Invalid mutants (not counted)"), ("unavailable", "Mutants that need a missing tool"),
                       ("error", "Mutants whose run failed"), ("cancelled", "Mutants not run because of the cancellation")):
        ms = [m for m in cov.get("mutants") or [] if m.get("state") == what]
        out.append(_fold(text, len(ms), _table(("Mutant", "Description", "Reason"), [(m.get("id"), m.get("description"), m.get("reason")) for m in ms])))
    for key, text in (("unavailable", "Operators that need a missing tool"), ("inapplicable", "Operators without a target")):
        xs = cov.get(key) or []
        out.append(_fold(text, len(xs), _table(("Operator", "Reason"), [(x.get("operator"), x.get("reason")) for x in xs])))
    ms = cov.get("mutants") or []
    out.append(_fold("Every mutant", len(ms), _table(("Mutant", "State", "Description", *(name(c["key"]) for c in cov.get("columns") or [])), [
        (m.get("id"), m.get("state"), m.get("description"), *(CELLS.get((m.get("cells") or {}).get(c["key"], {}).get("outcome"), (" ",))[0] for c in cov.get("columns") or [])) for m in ms])))
    return "".join(out)


# ---- engines, identity, meaning

def engines(rep: dict) -> str:
    rows = "".join(
        f'<tr><td><b>{esc(e.get("engine"))}</b></td><td>{"Circuitique" + chr(39) + "s own" if e.get("origin") == "circuitique" else "external tool"}</td>'
        f'<td><span class="st st-{esc(e.get("status"))}">{esc(str(e.get("status")).replace("_", " "))}</span></td><td>{esc(e.get("version") or "unknown")}</td>'
        f'<td class="num">{esc(e.get("requirements"))}</td><td class="num">{esc(e.get("findings"))}</td><td class="num">{esc(e.get("runtime_s"))} s</td><td>{esc(e.get("message"))}</td></tr>'
        for e in rep.get("engines") or [])
    if not rows:
        return '<p class="empty">No engine is recorded in this report.</p>'
    return ('<p class="dim">The execution status says what happened to the tool. It is not a verdict: an engine can complete and find the design wrong.</p>'
            '<div class="scroll"><table><thead><tr><th>Engine</th><th>Origin</th><th>Execution</th><th>Version</th><th class="num">Requirements</th><th class="num">Findings</th><th class="num">Time</th><th>Message</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>")


def identity(rep: dict, cov: dict | None = None) -> str:
    snap = rep.get("snapshot") or {}
    rows = [(f"{k} file", snap.get(k)) for k in ("project", "intent")] + [(k, v) for k, v in (snap.get("artifacts") or {}).items()]
    rows += [("Circuitique " + str(rep.get("version")) + " code", rep.get("code"))]
    out = ['<div class="scroll"><table class="hashes"><thead><tr><th>File</th><th>SHA-256</th></tr></thead><tbody>'
           + "".join(f'<tr><td>{esc(k)}</td><td><code>{esc(v or "does not exist")}</code></td></tr>' for k, v in rows) + "</tbody></table></div>"]
    for e in rep.get("engines") or []:
        ev = e.get("evidence") or {}
        if not ev or e.get("status") == "not_run":
            continue
        extra = {k: ev.get(k) for k in ("read_roles", "extra_inputs", "config", "created_utc", "python", "platform") if ev.get(k)}
        out.append(f'<details class="fold"><summary>{esc(e.get("engine"))} evidence <code>{esc(str(ev.get("id"))[:16])}</code></summary><pre>{esc(json.dumps({"id": ev.get("id"), **extra}, indent=1, ensure_ascii=False))}</pre></details>')
    out.append(f'<p class="dim">Started {esc(rep.get("started_utc"))}, {esc(rep.get("runtime_s"))} s.'
               + (f' Coverage campaign {esc(str(cov.get("identity"))[:16])}.' if cov else "") + "</p>")
    return "".join(out)


MEANING = """<ul>
<li>A pass covers the stated requirement, in the stated scenario, for the files whose hashes are listed here. Nothing else.</li>
<li>Requirements nobody wrote were not checked. Not verified and indeterminate are open questions, not weak passes.</li>
<li>A simulation says what the bound models do, on the netlist that was simulated. It does not show that a real part behaves like its model. A simulated number without a pass or fail is simulation output: a fact it needs (listed beside it) was not established.</li>
<li>Sampled variation (Monte Carlo) is a sample. Its extremes are not worst-case bounds.</li>
<li>Coverage counts concern the executed mutants. They are not a probability that the design is right.</li>
<li>This is not a safety, EMC, thermal or regulatory assessment unless a requirement says so.</li>
</ul>"""


_FAULT = {"detected": "D detected", "not_noticed": "M not noticed", "tolerated": "T tolerated", "indeterminate": "~ indeterminate", "unsimulatable": "x unsimulatable",
          "equivalent": "= equivalent", "not_applicable": "- not applicable", "not_run": "- not run"}


def statistics(rep: dict) -> str:
    """Tolerance and fault analyses of the statistics engine."""
    out = []
    for r in rep.get("requirements") or []:
        a = (r.get("scope") or {}).get("analysis")
        if not isinstance(a, dict):
            continue
        out.append(f"<h3>{esc(r.get('id'))} <span class=\"dim\">{esc(r.get('kind'))}</span></h3><p>{esc(r.get('reason'))}</p>")
        parts = (a.get("sensitivity") or {}).get("parts") or []
        if parts:
            shares = (a.get("sensitivity") or {}).get("variance_shares") or {}
            unit = next((m.get("unit") or "" for m in r.get("measurements") or [] if m.get("name") in ("lowest corner", "sampled value mean")), "")
            out.append(_table(("Part", "At its lower limit", "At its upper limit", "Change of the result per change of the part", "Share of the linear variance"), [
                (p.get("part"), _value(p.get("at_minus_limit"), unit), _value(p.get("at_plus_limit"), unit), _value(p.get("normalised")),
                 f"{100 * shares[p['part']]:.3g} %" if p.get("part") in shares else "-") for p in parts]))
            out.append('<p class="dim">One part at a time, all others nominal. Shares hold for independent parts and a linear response only.</p>')
        m = a.get("matrix") or {}
        if m:
            reqs = sorted({q for row in m.values() for q in row})
            text = a.get("faults") if isinstance(a.get("faults"), dict) else {}
            out.append(_table(("Fault", *reqs), [(text.get(f) if isinstance(text.get(f), str) else f, *(_FAULT.get((row.get(q) or {}).get("class"), "-") for q in reqs))
                                                 for f, row in m.items()]))
    return "".join(out) or '<p class="empty">No tolerance or fault analysis in this report.</p>'


def sections(rep: dict, cov: dict | None = None, actions: bool = False) -> list:
    """[(id, title, HTML fragment)] in report order. ``actions``: buttons for the browser application (see ``recommendations``)."""
    return [("summary", "Outcome", summary(rep)), ("requirements", "Requirements", requirements(rep)), ("findings", "Findings", findings(rep)),
            ("waveforms", "Waveforms", waveforms(rep)), ("statistics", "Tolerances and faults", statistics(rep)),
            ("recommendations", "Recommendations", recommendations(rep.get("recommendations"), rep.get("recommendation_notes"), actions)),
            ("coverage", "Coverage", coverage(cov, actions)), ("engines", "Engines", engines(rep)),
            ("identity", "Evidence identity", identity(rep, cov)), ("meaning", "What a pass does not mean", MEANING)]


def _static(name: str) -> str:
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


def _csp_hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def render(report: dict, coverage: dict | None = None) -> str:
    """The whole report as one HTML page."""
    css, js = _static("report.css"), _static("charts.js") + "\ncircuitiqueCharts(document);\n"
    secs = sections(report, coverage)
    if coverage and (coverage.get("snapshot") != report.get("snapshot") or coverage.get("code") != report.get("code")):
        note = '<ul class="warns"><li>this coverage campaign was made on other files, or with another version of Circuitique, than the verification report.</li></ul>'
        secs = [(i, t, note + h if i == "coverage" else h) for i, t, h in secs]
    csp = f"default-src 'none'; style-src {_csp_hash(css)}; script-src {_csp_hash(js)}; base-uri 'none'; form-action 'none'"
    name = (report.get("project") or {}).get("name")
    nav = "".join(f'<a href="#{i}">{esc(t)}</a>' for i, t, _ in secs)
    body = "".join(f'<section id="{i}"><h2>{esc(t)}</h2>{h}</section>' for i, t, h in secs)
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{csp}">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><meta name="referrer" content="no-referrer">'
            f'<title>{esc(name)}: verification report</title><style>{css}</style></head><body class="report">'
            f'<header class="top"><div><h1>{esc(name)}</h1><p>Verification report, {esc(report.get("started_utc"))}, Circuitique {esc(report.get("version"))}</p></div></header>'
            f'<nav class="toc" aria-label="Sections">{nav}</nav><main>{body}</main><script>{js}</script></body></html>\n')
