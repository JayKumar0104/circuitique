"""KiCad's native checks (external, through kicad-cli), and export currency checks built on re-export.

What KiCad finds is KiCad's. What is Circuitique's here: deciding when a report may be believed (rules switched off in the
project file, exclusions, a parity test that did not run, unreadable project files) and comparing the stored netlist, BOM,
placement and fabrication files with a fresh export of the current design.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time

from ...model import LoadError, decode_input, read_input
from ...sexp import ParseError, find, parse, uq
from .. import kicad_cli
from ..kicad_cli import KicadCli
from ..kicad_rules import IGNORED, PROBE_NAME, PROBE_RULE, default_severity, read_custom_rules, read_project_rules
from ..model import Capability, EngineResult, Finding, RequirementResult, Status, Validity, Verdict
from ..project import ProjectError, need_keys
from .base import Context, Engine, not_verified

KINDS = ("erc.clean", "drc.clean", "drc.connected", "drc.parity", "artifact.netlist_current", "artifact.bom_current",
         "artifact.placement_current", "artifact.fabrication_current")
_ERC_KEYS = ("min_severity", "waive", "accept_ignored", "accept_relaxed", "default_rules")
_FLAGS = {
    "gerber_options": {"--no-protel-ext", "--no-x2", "--no-netlist", "--subtract-soldermask", "--use-drill-file-origin",
                       "--disable-aperture-macros", "--exclude-refdes", "--exclude-value", "--check-zones", "--board-plot-params"},
    "drill_options": {"--excellon-separate-th", "--excellon-min-header", "--excellon-mirror-y", "--drill-origin plot",
                      "--drill-origin absolute"},
    "placement_options": {"--use-drill-file-origin", "--smd-only", "--exclude-fp-th", "--exclude-dnp", "--bottom-negate-x"},
    "bom_options": {"--exclude-dnp", "--include-excluded-from-bom"},
}
_PARAMS = {
    "erc.clean": _ERC_KEYS, "drc.clean": _ERC_KEYS, "drc.connected": ("accept_ignored", "default_rules"),
    "drc.parity": ("waive", "accept_ignored", "default_rules"),
    "artifact.netlist_current": (), "artifact.bom_current": ("bom_options", "fields", "labels", "group_by"),
    "artifact.placement_current": ("placement_options", "role"),
    "artifact.fabrication_current": ("gerber_options", "drill_options", "layers"),
}


def _list(v, where: str) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ProjectError(f"{where}: expected a list of text")
    return v


def check_params(req) -> None:
    w = f"requirement {req.id}"
    need_keys(req.params, w, _PARAMS[req.kind])
    if req.params.get("min_severity", "warning") not in ("error", "warning"):
        raise ProjectError(f"{w}: min_severity must be error or warning")
    waive = req.params.get("waive") or []
    if not isinstance(waive, list):
        raise ProjectError(f"{w}: waive must be a list")
    for x in waive:
        if not isinstance(x, dict) or set(x) != {"type", "match", "reason"} or not all(isinstance(v, str) and v.strip() for v in x.values()):
            raise ProjectError(f"{w}: each waiver needs type, match (text that must occur in the finding) and reason")
    if req.params.get("default_rules", "accept") != "accept":
        raise ProjectError(f"{w}: default_rules can only be 'accept'")
    if req.params.get("accept_relaxed", True) is not True:
        raise ProjectError(f"{w}: accept_relaxed can only be true")
    _list(req.params.get("accept_ignored"), f"{w}: accept_ignored")
    for key, allowed in _FLAGS.items():
        for f in _list(req.params.get(key), f"{w}: {key}"):
            if f not in allowed:
                raise ProjectError(f"{w}: {key}: {f!r} is not one of {', '.join(sorted(allowed))}")
    if req.params.get("role", "placement") not in ("placement", "kicad_pos"):
        raise ProjectError(f"{w}: role must be placement or kicad_pos")
    for key in ("fields", "labels", "group_by", "layers"):
        v = req.params.get(key)
        if v is not None and (not isinstance(v, str) or v.startswith("-")):
            raise ProjectError(f"{w}: {key} must be text and not start with '-'")


def _describe(v: dict) -> str:
    things = "; ".join(str(i.get("description", "")) for i in v.get("items", [])[:3])
    return f"{v.get('description', '')}" + (f" ({things})" if things else "") + (" [excluded in the project]" if v.get("excluded") else "")


def _finding(group: str, v: dict) -> Finding:
    items = sorted(str(i.get("uuid", "")) for i in v.get("items", []))
    sev = v.get("severity") if v.get("severity") in ("error", "warning") else "info"
    return Finding("kicad", f"{group}.{v.get('type', 'unknown')}", _describe(v), items, sev)


def _valid_violations(vs) -> bool:
    return all(isinstance(v, dict) and isinstance(v.get("type"), str) and isinstance(v.get("items", []), list)
               and all(isinstance(i, dict) for i in v.get("items", [])) for v in vs)


def rules_of(project, role: str) -> tuple:
    """([(what, text)] of relaxed rules, project file present?). Raises LoadError for rule files KiCad would silently drop."""
    stem = os.path.splitext(project.artifact(role))[0]
    relaxed, pro, dru = [], stem + ".kicad_pro", stem + ".kicad_dru"
    if os.path.exists(pro):
        relaxed += read_project_rules(pro)
    if os.path.exists(dru):
        relaxed += read_custom_rules(dru)
    return relaxed, os.path.exists(pro)


def _drop(node, heads):
    return [_drop(x, heads) if isinstance(x, list) else x for x in node
            if not (isinstance(x, list) and x and isinstance(x[0], str) and x[0] in heads)]


def netlist_facts(text: str) -> dict:
    """What a netlist states about the design, without its header (date, tool, paths): per component and per net."""
    root = parse(text)
    out = {}
    for lib in find(root, "libraries"):
        for it in find(lib, "library"):
            out[("library", json.dumps(find(it, "logical")))] = [json.dumps(it)]
    for lib in find(root, "libparts"):
        for it in find(lib, "libpart"):
            out.setdefault(("libpart", json.dumps([find(it, "lib"), find(it, "part")])), []).append(json.dumps(it))
    for sec, item, key in (("components", "comp", "ref"), ("nets", "net", "name")):
        for s in find(root, sec):
            for it in find(s, item):
                k = find(it, key)
                name = uq(k[0][1]) if k and len(k[0]) > 1 and isinstance(k[0][1], str) else "?"
                body = _drop(it, {"tstamps", "code", "sheetpath"})
                if item == "net":
                    # node order is not meaningful
                    body = sorted((json.dumps(x) for x in body), key=str)
                out.setdefault((item, name), []).append(json.dumps(body))
    return out


def compare_facts(old: dict, new: dict) -> list:
    """[(kind, name, what)] of the differences between two netlist_facts results."""
    out = []
    for k in sorted(set(old) | set(new)):
        if k not in new:
            out.append((*k, "is in the stored file but not in the design"))
        elif k not in old:
            out.append((*k, "is in the design but not in the stored file"))
        elif sorted(old[k]) != sorted(new[k]):
            out.append((*k, "differs"))
    return out


_GBR_VOLATILE = re.compile(r"(%TF\.CreationDate,[^*%]*\*%|G04 #@! TF\.CreationDate,[^*%]*\*|G04 Created by KiCad \([^*%]*\*|; DRILL file \{?KiCad.*|"
                           r"; #@! TF\.CreationDate,.*|%TF\.GenerationSoftware,[^*%]*\*%|G04 #@! TF\.GenerationSoftware,[^*%]*\*|"
                           r"; #@! TF\.GenerationSoftware,.*)\s*\Z")
_GBR_SOFTWARE = re.compile(r"TF\.GenerationSoftware,([^*\n%]*)")
_GBR_FUNCTION = re.compile(r"TF\.FileFunction,([^*\n%]*)")


def fab_file(data: bytes, name: str) -> tuple:
    """(key, generator, normalised lines) of one Gerber / Excellon / job file. The key is its X2 file function, or its
    extension for files without one."""
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    fn = _GBR_FUNCTION.search(text)
    sw = _GBR_SOFTWARE.search(text)
    ext = os.path.splitext(name)[1].lower()
    if ext == ".gbrjob":
        try:
            job = json.loads(text)
            gen = job.get("Header", {}).get("GenerationSoftware", {})
            job.get("Header", {}).pop("CreationDate", None)
            for f in job.get("FilesAttributes", []):
                f.pop("Path", None)
            job.get("Header", {}).pop("GenerationSoftware", None)
            return "job", f"{gen.get('Vendor', '')},{gen.get('Application', '')},{gen.get('Version', '')}", [json.dumps(job, sort_keys=True)]
        except (ValueError, AttributeError):
            return "job", "", text.splitlines()
    lines = [ln.rstrip() for ln in text.splitlines() if not _GBR_VOLATILE.match(ln)]
    return (fn.group(1) if fn else ext), (sw.group(1) if sw else ""), lines


def read_fab(path: str) -> dict:
    """file key -> list of (name, generator, lines)."""
    out: dict = {}
    names = sorted(os.listdir(path)) if os.path.isdir(path) else [os.path.basename(path)]
    base = path if os.path.isdir(path) else os.path.dirname(path)
    for n in names:
        full = os.path.join(base, n)
        if n.startswith(".") or not os.path.isfile(full):
            continue
        key, gen, lines = fab_file(read_input(full), n)
        out.setdefault(key, []).append((n, gen, lines))
    return out


def ipc_records(data: bytes) -> list:
    """The records of an IPC-D-356 file without its comment lines, which hold dates and names."""
    return [ln.rstrip() for ln in data.decode("utf-8", "replace").splitlines() if ln.strip() and not ln.startswith("C ")]


def rows_of(path: str) -> list:
    """Header and sorted rows of a CSV file, numbers normalised so formatting alone is not a difference."""
    text = decode_input(read_input(path), path, "table").lstrip("﻿")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]

    def cell(c):
        try:
            return f"{float(c):.6f}" if re.fullmatch(r"-?\d+\.\d{3,}", c.strip()) else c
        except ValueError:
            return c
    return [rows[0]] + sorted([cell(c) for c in r] for r in rows[1:]) if rows else []


def _tail(name: str) -> str:
    """The part of a fabrication file's name that says what is in it."""
    return name.lower().rsplit("-", 1)[-1]


def _tool_of(data: bytes) -> str:
    """``Eeschema 10.0`` from a netlist's tool record: the series, because the format only changes between series."""
    m = re.search(rb'\(tool "([A-Za-z]+)[^0-9"]*(\d+\.\d+)', data[:4000])
    return f"{m.group(1).decode()} {m.group(2).decode()}" if m else ""


def _same_version(generator: str, version: str) -> bool:
    """``KiCad,Pcbnew,10.0`` and ``10.0.8`` agree (a file may state the series only); ``10.0.1`` and ``10.0.8`` do not."""
    said = generator.split(",")[-1].split("-")[0].strip("() ").split(".")
    have = version.split(".")
    n = min(len(said), len(have))
    return n >= 2 and said[:n] == have[:n]


class KicadEngine(Engine):
    name = "kicad"
    origin = "external"
    kinds = KINDS

    def probe(self, project=None) -> Capability:
        exe = kicad_cli.find()
        v = kicad_cli.version(exe) if exe else None
        if v is None:
            return Capability(self.name, False, None, exe, self.origin, self.kinds,
                              f"kicad-cli was not found (on PATH, or named by {kicad_cli.ENV_VAR})" if exe is None else "kicad-cli did not report a version")
        return Capability(self.name, True, v, exe, self.origin, self.kinds,
                          "KiCad's ERC and DRC; export currency by re-export and comparison")

    def validate(self, project) -> list:
        out = []
        for r in project.intent.requirements:
            if r.kind in self.kinds:
                try:
                    check_params(r)
                except LoadError as e:
                    out.append(str(e))
        return out

    def run(self, ctx: Context, requirements: list) -> EngineResult:
        t0 = time.monotonic()
        cli = KicadCli(ctx.scratch("kicad"), timeout=ctx.timeout, cancel=ctx.cancel)
        res = EngineResult(self.name, Status.COMPLETED, version=kicad_cli.version(cli.exe) if cli.exe else None)
        cache: dict = {}
        inputs = set()
        for r in requirements:
            try:
                one, read = self._one(ctx, cli, r, cache, res)
            except (LoadError, ParseError) as e:
                one, read = not_verified([r], self.name, Status.UNSUPPORTED, str(e))[0], []
            one.scope.setdefault("inputs", sorted(read))
            inputs |= set(read) | set(one.scope["inputs"])
            res.results.append(one)
        res.inputs = sorted(inputs)
        seen, uniq = set(), []
        for f in res.findings:
            if (f.key, f.message) not in seen:
                seen.add((f.key, f.message))
                uniq.append(f)
        res.findings = uniq
        res.runtime_s = time.monotonic() - t0
        return res

    # ---- one requirement

    def _one(self, ctx, cli, r, cache, res):
        need = {"erc.clean": ["schematic"], "drc.clean": ["board"], "drc.connected": ["board"], "drc.parity": ["board", "schematic"],
                "artifact.netlist_current": ["netlist", "schematic"], "artifact.bom_current": ["bom", "schematic"],
                "artifact.placement_current": [r.params.get("role", "placement"), "board"],
                "artifact.fabrication_current": ["gerbers", "board"]}[r.kind]
        for role in need:
            p = ctx.project.artifact(role)
            if not p:
                return not_verified([r], self.name, Status.UNSUPPORTED, f"the project names no {role}")[0], []
            if not os.path.exists(p):
                return not_verified([r], self.name, Status.UNSUPPORTED, f"the {role} file does not exist")[0], []
        if r.kind.startswith("artifact."):
            return getattr(self, "_" + r.kind.split(".")[1])(ctx, cli, r, res), need
        return self._rules(ctx, cli, r, cache, res), need

    def _output(self, r, out):
        """A failed command as a result, or None."""
        if out.status is Status.COMPLETED:
            return None
        return not_verified([r], self.name, out.status, out.message or out.status.value)[0]

    def _rules(self, ctx, cli, r, cache, res):
        p = ctx.project
        relaxed, has_pro = rules_of(p, "schematic" if r.kind == "erc.clean" else "board")
        if not cli.tables:
            return not_verified([r], self.name, Status.UNSUPPORTED, "KiCad's stock library tables were not found beside kicad-cli, so every library "
                                "check would report nonsense")[0]
        if r.kind.startswith("drc.") and os.path.exists(os.path.splitext(p.artifact("board"))[0] + ".kicad_dru"):
            probe = cache.get("probe") or cache.setdefault("probe", cli.drc(p.artifact("board"), extra_rules=PROBE_RULE))
            bad = self._output(r, probe)
            if bad:
                return bad
            if not any(PROBE_NAME in json.dumps(v) for v in probe.data["violations"]):
                return not_verified([r], self.name, Status.UNSUPPORTED, "KiCad does not apply the custom rules in the .kicad_dru file: a rule added to a "
                                    "copy of it that must report something reported nothing (one bad rule silently disables the file)")[0]
        if r.kind == "erc.clean":
            out = cache.get("erc") or cache.setdefault("erc", cli.erc(p.artifact("schematic")))
        else:
            # parity is only asked for where the project names a schematic
            key = "drc+parity" if r.kind == "drc.parity" else "drc"
            sch = p.artifact("schematic") if key == "drc+parity" else None
            out = cache.get(key) or cache.setdefault(key, cli.drc(p.artifact("board"), sch))
        bad = self._output(r, out)
        if bad:
            return bad
        d = out.data
        if r.kind == "erc.clean":
            if not all(isinstance(s, dict) and isinstance(s.get("violations"), list) for s in d["sheets"]) or not d["sheets"]:
                return not_verified([r], self.name, Status.MALFORMED, "the ERC report has no sheets")[0]
            group, vs = "erc", [v for s in d["sheets"] for v in s["violations"]]
        else:
            group, vs = {"drc.clean": ("drc", d["violations"]), "drc.connected": ("unconnected", d["unconnected_items"]),
                         "drc.parity": ("parity", d.get("schematic_parity", []))}[r.kind]
        if not _valid_violations(vs):
            return not_verified([r], self.name, Status.MALFORMED, "the report contains a violation record that cannot be read")[0]
        if not isinstance(d.get("ignored_checks"), list) or not set(d.get("included_severities", [])) >= {"error", "warning"}:
            return not_verified([r], self.name, Status.MALFORMED, "the report does not say which checks and severities it covers")[0]
        src = d.get("source")
        want = os.path.basename(p.artifact("schematic" if group == "erc" else "board"))
        if src != want:
            return not_verified([r], self.name, Status.MALFORMED, f"the report is about {src!r}, not {want!r}", Validity.UNBOUND)[0]
        order = {"error": 2, "warning": 1}
        least = order[r.params.get("min_severity", "warning")]
        waivers, used = r.params.get("waive") or [], set()
        counted, waived, excluded = [], 0, 0
        for v in vs:
            f = _finding(group, v)
            res.findings.append(f)
            w = next((i for i, x in enumerate(waivers) if x["type"] == v["type"] and x["match"] in f.message), None)
            if w is not None:
                used.add(w)
                waived += 1
                f.severity = "info"
                continue
            if v.get("excluded"):
                excluded += 1      # an exclusion in the design file is not an independent waiver, so it still counts
            # the project can lower a severity, so KiCad's default counts if it is higher
            if max(order.get(v.get("severity"), 2), order[default_severity(group, v["type"])]) >= least:
                counted.append(f)
        caveats = []
        if waived:
            caveats.append(f"{waived} finding(s) waived by the requirement")
        for i, x in enumerate(waivers):
            if i not in used:
                caveats.append(f"waiver for {x['type']} matched nothing")
        if excluded:
            caveats.append(f"{excluded} finding(s) are excluded in the design file; they were counted")
        off = sorted({str(i.get("key")) for i in d["ignored_checks"] if isinstance(i, dict)} - IGNORED
                     - set(r.params.get("accept_ignored") or []))
        scope = {"ignored_checks": sorted(str(i.get("key")) for i in d["ignored_checks"] if isinstance(i, dict)), "findings": len(vs)}
        unresolved = [f for f in counted if f.kind.split(".")[1] in ("lib_symbol_issues", "lib_footprint_issues") and "does not include" in f.message]
        if counted and len(unresolved) == len(counted):
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"{len(counted)} finding(s), all about libraries that this KiCad configuration does not "
                                     f"include, so nothing else could be found about them; first: {counted[0].message}", self.name,
                                     Validity.INCOMPLETE, Status.COMPLETED, scope=scope, caveats=caveats)
        if counted:
            why = f"{len(counted)} finding(s); first: {counted[0].message}"
            return RequirementResult(r.id, Verdict.FAIL, why, self.name, Validity.VALID, Status.COMPLETED, scope=scope, caveats=caveats)
        lenient = [t for what, t in relaxed if what in ("pin_map", "custom")]
        caveats += [f"the project file is more lenient than KiCad's default: {t}" for what, t in relaxed if what == "rule"]
        if lenient and not r.params.get("accept_relaxed"):
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"nothing found, but: {'; '.join(lenient)} (accept_relaxed: true if that is intended)",
                                     self.name, Validity.INCOMPLETE, Status.COMPLETED, scope=scope, caveats=caveats)
        if not has_pro and r.params.get("default_rules") != "accept":
            return RequirementResult(r.id, Verdict.INDETERMINATE, "nothing found, but there is no .kicad_pro beside the file, so only KiCad's default rules "
                                     "were applied (default_rules: accept if that is intended)", self.name, Validity.INCOMPLETE, Status.COMPLETED,
                                     scope=scope, caveats=caveats)
        if off:
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"nothing found, but the project switches off: {', '.join(off)}",
                                     self.name, Validity.INCOMPLETE, Status.COMPLETED, scope=scope, caveats=caveats)
        return RequirementResult(r.id, Verdict.PASS, "no findings" + (f" ({waived} waived)" if waived else ""), self.name,
                                 Validity.VALID, Status.COMPLETED, scope=scope, caveats=caveats)

    # ---- currency of exported files

    def _verdict(self, r, res, kind: str, diffs: list, what: str) -> RequirementResult:
        for name, text in diffs:
            res.findings.append(Finding(self.name, kind, text, [name]))
        if diffs:
            return RequirementResult(r.id, Verdict.FAIL, f"{len(diffs)} difference(s) from a fresh export; first: {diffs[0][1]}", self.name,
                                     Validity.VALID, Status.COMPLETED)
        return RequirementResult(r.id, Verdict.PASS, what, self.name, Validity.VALID, Status.COMPLETED)

    def _netlist_current(self, ctx, cli, r, res):
        out = cli.netlist(ctx.project.artifact("schematic"))
        bad = self._output(r, out)
        if bad:
            return bad
        stored_path = ctx.project.artifact("netlist")
        new = netlist_facts(decode_input(read_input(out.path), out.path, "netlist"))
        old = netlist_facts(decode_input(read_input(stored_path), stored_path, "netlist"))
        if not new:
            return not_verified([r], self.name, Status.MALFORMED, "the fresh netlist export is empty")[0]
        diffs = [(f"{k} {n}", f"{'component' if k == 'comp' else k} {n} {w}") for k, n, w in compare_facts(old, new)]
        mine, theirs = (_tool_of(read_input(x)) for x in (out.path, stored_path))
        if diffs and mine != theirs:
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"differs from a fresh export, but was written by {theirs or 'an unknown program'}, not {mine}; "
                                     f"first difference: {diffs[0][1]}", self.name, Validity.NONE, Status.COMPLETED)
        if diffs and all(k.startswith(("library ", "libpart ")) for k, _ in diffs):
            for name, text in diffs:
                res.findings.append(Finding(self.name, "netlist_library", text, [name], "warning"))
            return RequirementResult(r.id, Verdict.INDETERMINATE, "components and nets equal a fresh export, but the library records differ "
                                     f"(another library table here?); first: {diffs[0][1]}", self.name, Validity.NONE, Status.COMPLETED)
        return self._verdict(r, res, "netlist_stale", diffs, "the stored netlist equals a fresh export of the schematic")

    def _table(self, r, res, stored, fresh, kind, label):
        if not read_input(fresh).endswith(b"\n"):
            return not_verified([r], self.name, Status.MALFORMED, f"the fresh {label} export is cut off")[0]
        a, b = rows_of(stored), rows_of(fresh)
        if len(b) < 2:
            return not_verified([r], self.name, Status.MALFORMED, f"the fresh {label} export has no rows")[0]
        if not a:
            return self._verdict(r, res, kind, [("file", f"the stored {label} file is empty")], "")
        if a[0] != b[0]:
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"the stored {label} file has other columns ({', '.join(a[0])}) than the export "
                                     f"({', '.join(b[0])}); state the export options in the requirement", self.name, Validity.NONE, Status.COMPLETED)
        old, new = [tuple(x) for x in a[1:]], [tuple(x) for x in b[1:]]
        gone = {x[0]: x for x in old if old.count(x) > new.count(x)}
        more = {x[0]: x for x in new if new.count(x) > old.count(x)}
        diffs = []
        for k in sorted(set(gone) | set(more)):
            if k in gone and k in more:
                cols = [f"{c} {p!r}, fresh {q!r}" for c, p, q in zip(a[0], gone[k], more[k]) if p != q] or ["it occurs a different number of times"]
                diffs.append((k, f"{label} row {k} differs: " + "; ".join(cols[:3])))
            elif k in gone:
                diffs.append((k, f"{label} row {k} is not in a fresh export"))
            else:
                diffs.append((k, f"{label} row {k} of a fresh export is missing from the stored file"))
        return self._verdict(r, res, kind, diffs, f"the stored {label} file equals a fresh export")

    def _bom_current(self, ctx, cli, r, res):
        q = r.params
        out = cli.bom(ctx.project.artifact("schematic"), q.get("fields") or kicad_cli.BOM_FIELDS, q.get("labels") or kicad_cli.BOM_LABELS,
                      q.get("group_by") or "Value,Footprint,${DNP},MPN", tuple(q.get("bom_options") or ()))
        return self._output(r, out) or self._table(r, res, ctx.project.artifact("bom"), out.path, "bom_stale", "BOM")

    def _placement_current(self, ctx, cli, r, res):
        out = cli.positions(ctx.project.artifact("board"), tuple(r.params.get("placement_options") or ()))
        return self._output(r, out) or self._table(r, res, ctx.project.artifact(r.params.get("role", "placement")), out.path, "placement_stale", "placement")

    def _fabrication_current(self, ctx, cli, r, res):
        p = ctx.project
        stored = read_fab(p.artifact("gerbers"))
        drill = p.artifact("drill")
        if drill and os.path.exists(drill) and os.path.realpath(drill) != os.path.realpath(p.artifact("gerbers")):
            for k, v in read_fab(drill).items():
                stored.setdefault(k, []).extend(v)
        extra = list(r.params.get("gerber_options") or ())
        if r.params.get("layers"):
            extra += ["--layers", r.params["layers"]]
        fresh: dict = {}
        g, d = cli.gerbers(p.artifact("board"), tuple(extra)), None
        bad = self._output(r, g)
        if bad:
            return bad
        sources = [g.path]
        if any(k.startswith(("Plated", "NonPlated", "MixedPlating", ".drl", ".xln")) for k in stored):
            d = cli.drill(p.artifact("board"), tuple(w for o in (r.params.get("drill_options") or ("--excellon-separate-th",)) for w in o.split()))
            bad = self._output(r, d)
            if bad:
                return bad
            sources.append(d.path)
        for s in sources:
            for k, v in read_fab(s).items():
                fresh.setdefault(k, []).extend(v)
        cut = [f[0] for k, v in fresh.items() for f in v if k != "job" and (not f[2] or f[2][-1].strip() not in ("M02*", "M30"))]
        if cut:
            return not_verified([r], self.name, Status.MALFORMED, f"the fresh export is cut off: {', '.join(sorted(cut)[:3])}")[0]
        version = (kicad_cli.version(cli.exe) or "").split("-")[0]
        other = sorted({gen for v in stored.values() for _, gen, _ in v if gen and not _same_version(gen, version)})
        diffs, compared, unknown = [], 0, []
        # what each file name promises: KiCad's own names end in -<layer>.<ext>
        promised = {}
        for key, files in fresh.items():
            for name, _, _ in files:
                promised.setdefault(_tail(name), key)
        for key, files in stored.items():
            for name, _, _ in files:
                if key in fresh and promised.get(_tail(name), key) != key:
                    diffs.append((key, f"{name} is named like {promised[_tail(name)]} but contains {key}"))
        for key, files in sorted(stored.items()):
            if key not in fresh:
                if key.startswith("."):
                    unknown += [f[0] for f in files[1:]]
                    unknown.append(files[0][0])
                else:
                    diffs.append((key, f"{files[0][0]} ({key}) is not produced by a fresh export"))
                continue
            for name, _, lines in files:
                compared += 1
                if not any(lines == f[2] for f in fresh[key]):
                    diffs.append((key, f"{name} ({key}) differs from a fresh export of the board"))
            if len(files) > len(fresh[key]):
                diffs.append((key, f"{key} appears {len(files)} times, a fresh export has {len(fresh[key])}"))
        for d_ in {p.artifact("gerbers"), drill or p.artifact("gerbers")}:
            if d_ and os.path.isdir(d_):
                unknown += [x + "/" for x in sorted(os.listdir(d_)) if not x.startswith(".") and os.path.isdir(os.path.join(d_, x))]
        ipc = p.artifact("ipc356")
        if ipc and os.path.exists(ipc):
            f = cli.ipc356(p.artifact("board"))
            bad = self._output(r, f)
            if bad:
                return bad
            if ipc_records(read_input(f.path))[-1:] != ["999"]:
                return not_verified([r], self.name, Status.MALFORMED, "the fresh IPC-D-356 export is cut off")[0]
            compared += 1
            if ipc_records(read_input(ipc)) != ipc_records(read_input(f.path)):
                diffs.append(("ipc356", f"{os.path.basename(ipc)} differs from a fresh export of the board"))
        if not any(k for k in stored if k != "job" and k in fresh):
            return not_verified([r], self.name, Status.UNSUPPORTED, "no stored Gerber or drill file could be compared")[0]
        if unknown and not diffs:
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"not everything could be compared with a fresh export: {', '.join(unknown[:5])}",
                                     self.name, Validity.INCOMPLETE, Status.COMPLETED)
        if diffs and other:
            return RequirementResult(r.id, Verdict.INDETERMINATE, f"differs from a fresh export, but was made by {other[0]}, not KiCad {version}",
                                     self.name, Validity.NONE, Status.COMPLETED)
        if not any(gen for v in stored.values() for _, gen, _ in v) and diffs:
            return RequirementResult(r.id, Verdict.INDETERMINATE, "differs from a fresh export, and the files do not say which program made them",
                                     self.name, Validity.NONE, Status.COMPLETED)
        out = self._verdict(r, res, "fabrication_stale", diffs, f"{compared} fabrication file(s) equal a fresh export of the board")
        out.scope = {"inputs": ["gerbers", "board"] + (["drill"] if d is not None else []) + (["ipc356"] if ipc and os.path.exists(ipc) else []), "files_compared": compared}
        out.caveats.append("only the files present were compared; which files are required is a separate requirement (mfg.fab_files)")
        return out
