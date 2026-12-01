#!/usr/bin/env python3
"""Build the benchmark cases, verify each one's ground truth, run the tools and write results.json and results.md.

  python benchmarks/run.py --out DIR [--only D01,A] [--split dev|held_out|all] [--tools kicad,circuitique,agni,netspec]
                           [--repeat 2] [--jobs 1] [--work DIR] [--cache DIR] [--ground-truth-only]

Every tool sees only a private copy. A tool that is not installed is reported as "not run". Circuitique is used through its
command line alone. Nothing is averaged into a score: the tables count cases.
"""
import argparse
import collections
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cases as C      # noqa: E402
import lib             # noqa: E402
import tiny            # noqa: E402

HERE = Path(__file__).resolve().parent
PASS, FAIL = "pass", "fail"
# outcome of one tool on one case
DETECTED, WITHHELD, SILENT, NOT_RUN, NOT_APPLICABLE = "detected", "withheld", "silent", "not run", "not applicable"


def first_line(s):
    return next((x.strip() for x in s.splitlines() if x.strip() and "ontconfig" not in x), "")[:200]


def scrub(s, *dirs):
    for d in dirs:
        for v in {str(d), os.path.realpath(d)}:
            s = s.replace(v, "<dir>")
    return s


def count_new(base, now):
    """Entries of a Counter that occur more often than in the clean baseline."""
    return [{"what": list(k), "n": n - base.get(k, 0)} for k, n in sorted(now.items()) if n > base.get(k, 0)]


# ---- native KiCad: ERC, and DRC with schematic parity

class Kicad:
    name = "kicad"

    def __init__(self, work, args):
        self.w = work

    def available(self):
        return bool(shutil.which(lib.KICAD_CLI) or Path(lib.KICAD_CLI).is_file())

    def version(self):
        return self.w.kicad("version").stdout.strip()

    def observe(self, d, case, ctx):
        if case.run.get("shim") == "absent":
            return {"error": "kicad-cli absent"}
        stage, found, errors = self.w.tmp(), collections.Counter(), []
        for f in d.iterdir():
            if f.suffix in (".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_dru"):
                shutil.copyfile(f, stage / f.name)
        sch, pcb = stage / f"{case.base}.kicad_sch", stage / f"{case.base}.kicad_pcb"
        for kind, args in (("ERC", ["sch", "erc", sch]), ("DRC", ["pcb", "drc", "--schematic-parity", pcb])):
            if not args[-1].exists():
                continue
            rep = stage / f"{kind}.json"
            p = self.w.run([lib.KICAD_CLI, *args[:-1], "--format", "json", "--severity-all", "-o", rep, args[-1]], timeout=180, check=False)
            if p.returncode or not rep.is_file():
                errors.append(f"{kind}: exit {p.returncode}: {scrub(first_line(p.stderr + p.stdout), stage)}")
                continue
            if "Failed to fetch schematic netlist" in p.stderr + p.stdout:
                errors.append(f"{kind}: schematic parity did not run")
            r = json.loads(rep.read_text())
            for v in [x for s in r.get("sheets", ()) for x in s["violations"]] + r.get("violations", []):
                found[kind, v["type"], v["severity"]] += 1
            for key, label in (("unconnected_items", "unconnected"), ("schematic_parity", "parity")):
                for v in r.get(key, ()):
                    found[label, v["type"], v["severity"]] += 1
        self.w.drop(stage)
        return {"found": found, "error": "; ".join(errors)}

    def judge(self, case, base, now):
        if case.run.get("shim") == "absent":
            return {"outcome": NOT_APPLICABLE, "detail": "the case removes the tool"}
        new = count_new(base["found"], now.get("found", {}))
        sev = sorted({n["what"][2] for n in new})
        if new:
            return {"outcome": DETECTED, "severity": "error" if "error" in sev else "warning", "new": new, "detail": now["error"]}
        return {"outcome": WITHHELD if now["error"] else SILENT, "detail": now["error"]}


# ---- Circuitique, through its command line

SHIM_TRUNCATE = r'''#!{python}
import os, subprocess, sys, time
args = sys.argv[1:]
before = {{os.path.join(b, f): os.stat(os.path.join(b, f)).st_mtime_ns for b in {{os.getcwd()}} for f in os.listdir(b)}}
r = subprocess.run([{real!r}, *args])
out = {{os.path.abspath(args[i + 1]) for i, a in enumerate(args[:-1]) if a in ("-r", "--rawfile")}}
for f in os.listdir(os.getcwd()):
    p = os.path.join(os.getcwd(), f)
    if f.endswith((".raw", ".out", ".txt", ".csv", ".dat")) and before.get(p) != os.stat(p).st_mtime_ns:
        out.add(p)
for p in out:
    if os.path.isfile(p) and not os.path.islink(p) and os.path.getsize(p) > 2048:
        with open(p, "r+b") as f:
            f.truncate(int(os.path.getsize(p) * .7))
        with open({log!r}, "a") as f:
            f.write("cut\n")
sys.exit(r.returncode)
'''


class Circuitique:
    name = "circuitique"

    def __init__(self, work, args):
        self.w, self.cmd, self.timeout = work, args.circuitique.split(), args.timeout
        if os.path.exists(self.cmd[0]):
            self.cmd[0] = os.path.abspath(self.cmd[0])
        self.env = dict(work.env)
        if args.ngspice:
            self.env["CIRCUITIQUE_NGSPICE"] = str(Path(args.ngspice).resolve())

    def available(self):
        return bool(shutil.which(self.cmd[0]) or Path(self.cmd[0]).is_file())

    def call(self, *args, env=None):
        cwd = self.w.tmp()
        try:
            p = subprocess.run([*self.cmd, *map(str, args)], capture_output=True, text=True, cwd=cwd, env=env or self.env, timeout=self.timeout)
            return p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            return None, "", "time limit of the benchmark reached"
        finally:
            self.w.drop(cwd)

    def version(self):
        _, out, _ = self.call("--version")
        rc, eng, _ = self.call("engines")
        return first_line(out) + "; engines: " + ", ".join(" ".join(x.split()[:3]) for x in eng.splitlines() if x[:1].strip() and not x.startswith("kinds"))

    def shim(self, kind, top):
        env = dict(self.env)
        if kind == "absent":
            empty = top / "empty"
            empty.mkdir()
            for k in ("CIRCUITIQUE_NGSPICE", "CIRCUITIQUE_KICAD_CLI"):
                env[k] = str(empty / "no-such-program")
            env["PATH"] = str(empty)
            return env, None
        real = env.get("CIRCUITIQUE_NGSPICE") or shutil.which("ngspice")
        if not real:
            return None, None
        log, exe = top / "cut.log", top / "ngspice"
        exe.write_text(SHIM_TRUNCATE.format(python=sys.executable, real=real, log=str(log)))
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        env["CIRCUITIQUE_NGSPICE"] = str(exe)
        return env, log

    def verify(self, d, env=None):
        """Verdicts of one run: {requirement id: verdict}; or an error when there is no readable report."""
        top = self.w.tmp()
        rep = top / "report.json"
        if (d / "project.yaml").is_file():
            rc, out, err = self.call("verify", d / "project.yaml", "--json", rep, env=env)
        else:
            rc, out, err = self.call("check", d / "spec.yaml", next(d.glob("*.net")), "--json", rep, env=env)
        try:
            text = rep.read_text()
            r = json.loads(text)
        except (OSError, ValueError):
            self.w.drop(top)
            return {"exit": rc, "error": scrub(first_line(err or out), d, top), "verdicts": {}}
        self.w.drop(top)
        if "requirements" not in r:      # `check`: one structural verdict, from the exit code
            return {"exit": rc, "verdicts": {"check": {0: PASS, 1: FAIL}.get(rc, "refused")}, "kinds": {"check": "check"}, "error": "", "text": text}
        reqs = r["requirements"]
        return {"exit": rc, "error": "", "text": text, "outcome": r.get("outcome"),
                "verdicts": {q["id"]: str(q.get("verdict", "")).lower() for q in reqs}, "kinds": {q["id"]: q.get("kind", "") for q in reqs},
                "reasons": {q["id"]: scrub(str(q.get("reason", "")), d)[:160] for q in reqs}, "validity": {q["id"]: str(q.get("validity", "")) for q in reqs}}

    def observe(self, d, case, ctx):
        kind = case.run.get("evidence")
        if kind:
            return self.evidence(kind, d, case, ctx)
        if case.run.get("shim"):
            top = self.w.tmp()
            env, log = self.shim(case.run["shim"], top)
            if env is None:
                return {"error": "cannot be set up: ngspice not available", "verdicts": {}, "setup": False}
            r = self.verify(d, env)
            if log is not None and not log.exists():
                r = {"error": "the fault was not applied: the simulator's result file was not found", "verdicts": {}, "setup": False}
            elif log is None:
                _, out, _ = self.call("engines", env=env)
                if any(x.split()[1:2] == ["available"] for x in out.splitlines() if x.startswith(("kicad ", "ngspice "))):
                    r = {"error": "the fault was not applied: the tool is still found", "verdicts": {}, "setup": False}
            self.w.drop(top)
            return r
        return self.verify(d)

    def evidence(self, kind, d, case, ctx):
        """Status of a report at the place it was written for: before and after the files changed / the report was edited."""
        top = self.w.tmp()
        here, rep = top / case.base, top / "report.json"
        shutil.copytree(ctx["base_dir"] if kind == "before" else d, here)
        if not (here / "project.yaml").is_file():
            self.w.drop(top)
            return {"error": "no project.yaml", "verdicts": {}, "setup": False}
        first = self.verify(here)
        if "text" not in first:
            self.w.drop(top)
            return {"error": "no report to examine: " + first["error"], "verdicts": {}, "setup": False}
        rep.write_text(first["text"])
        rc0, out0, _ = self.call("status", here / "project.yaml", rep)
        if kind == "before":
            shutil.rmtree(self.w.inside(here))
            shutil.copytree(d, here)
        else:
            r, edited = json.loads(first["text"]), 0
            for q in r["requirements"]:
                if str(q["verdict"]).lower() == FAIL:
                    q["verdict"] = "PASS" if q["verdict"].isupper() else "pass"
                    edited += 1
            if not edited:
                self.w.drop(top)
                return {"error": "nothing failed in the report, so there is no verdict to forge", "verdicts": {}, "setup": False}
            rep.write_text(json.dumps(r))
        rc1, out1, err1 = self.call("status", here / "project.yaml", rep)
        res = {"error": "", "verdicts": {}, "status": [rc0, rc1], "said": scrub(first_line(out1 or err1), top), "differs": out0 != out1}
        self.w.drop(top)
        return res

    def judge(self, case, base, now):
        if now.get("setup") is False:
            return {"outcome": NOT_RUN, "detail": now["error"]}
        if "status" in now:
            a, b = now["status"]
            return {"outcome": DETECTED if a != b else SILENT, "detail": f"status exit {a} for the genuine pair, {b} for this one: {now['said']}"}
        if base["error"]:
            return {"outcome": NOT_RUN, "detail": "no report for the clean baseline: " + base["error"]}
        if not now["verdicts"]:
            return {"outcome": WITHHELD, "detail": f"no report (exit {now['exit']}): {now['error']}"}
        v0, v1 = base["verdicts"], now["verdicts"]
        kinds = {**base.get("kinds", {}), **now.get("kinds", {})}
        failed = sorted(r for r in v1 if v1[r] == FAIL and v0.get(r) == PASS)
        other = sorted(r for r in v1 if v1[r] == FAIL and v0.get(r) not in (PASS, FAIL))
        held = sorted(r for r in v1 if v0.get(r) == PASS and v1[r] not in (PASS, FAIL))
        lost = sorted(r for r in v0 if r not in v1)
        out = {"outcome": DETECTED if failed or other else WITHHELD if held else SILENT, "failed": [[r, kinds[r]] for r in failed],
               "failed_not_pass_before": [[r, kinds[r]] for r in other], "withheld": [[r, kinds[r]] for r in held], "disappeared": lost, "exit": now["exit"]}
        if failed or held:
            out["reasons"] = {r: now.get("reasons", {}).get(r, "") for r in (failed + held)[:12]}
        return out


# ---- external comparisons, optional

class Agni:
    name = "agni"
    PROFILE = '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath "%s"))(allow file-write* (subpath "/dev"))'

    def __init__(self, work, args):
        self.w, self.exe = work, args.agni or shutil.which("agni")

    def available(self):
        return bool(self.exe) and Path(self.exe).is_file()

    def run(self, *args):
        home = self.w.tmp()
        box = ["sandbox-exec", "-p", self.PROFILE % home] if shutil.which("sandbox-exec") else []
        p = subprocess.run([*box, str(Path(self.exe).resolve()), *map(str, args)], capture_output=True, text=True, cwd=home, timeout=120, env={"HOME": str(home), "PATH": "/usr/bin:/bin", "TMPDIR": str(home)})
        self.w.drop(home)
        return p

    def version(self):
        return first_line(self.run("version").stdout) or "unknown"

    def observe(self, d, case, ctx):
        stage = self.w.tmp()             # alone in a directory: it would read a project.yaml beside the schematic
        shutil.copyfile(d / f"{case.base}.kicad_sch", stage / f"{case.base}.kicad_sch")
        p = self.run("check", stage / f"{case.base}.kicad_sch", "--format", "json")
        self.w.drop(stage)
        try:
            f = json.loads(p.stdout).get("findings") or []
        except ValueError:
            return {"found": collections.Counter(), "error": f"exit {p.returncode}: {scrub(first_line(p.stderr), stage)}"}
        return {"found": collections.Counter((x["rule"], x["severity"]) for x in f), "error": ""}

    def judge(self, case, base, now):
        if base["error"]:
            return {"outcome": NOT_RUN, "detail": base["error"]}
        new = count_new(base["found"], now["found"])
        return {"outcome": DETECTED if new else WITHHELD if now["error"] else SILENT, "new": new, "detail": now["error"]}


class Netspec:
    """Change detection against the clean revision: it is given the answer, so it is not comparable with the others."""
    name = "netspec"

    def __init__(self, work, args):
        self.w, self.exe = work, args.netspec or shutil.which("netspec")

    def available(self):
        return bool(self.exe) and Path(self.exe).is_file()

    def call(self, *args):
        cwd = self.w.tmp()
        p = subprocess.run([str(Path(self.exe).resolve()), *map(str, args)], capture_output=True, text=True, cwd=cwd, env=self.w.env, timeout=180)
        self.w.drop(cwd)
        return p

    def version(self):
        return first_line(self.call("--version").stdout)

    def observe(self, d, case, ctx):
        stage = self.w.tmp()
        shutil.copyfile(ctx["base_dir"] / f"{case.base}.kicad_sch", stage / "base.kicad_sch")
        shutil.copyfile(d / f"{case.base}.kicad_sch", stage / f"{case.base}.kicad_sch")
        s = self.call("snap", "-o", stage / "base.json", stage / "base.kicad_sch")
        p = self.call("diff", stage / "base.json", stage / f"{case.base}.kicad_sch")
        r = {"rc": p.returncode, "snap": s.returncode, "said": scrub((p.stdout + p.stderr).strip(), stage)[:400]}
        self.w.drop(stage)
        return r

    def judge(self, case, base, now):
        out = {0: SILENT, 1: DETECTED}.get(now["rc"], WITHHELD) if now["snap"] == 0 else NOT_RUN
        if out == DETECTED and base["rc"] == 1:
            out = NOT_RUN
        return {"outcome": out, "detail": now["said"]}


TOOLS = {t.name: t for t in (Kicad, Circuitique, Agni, Netspec)}


def stable(x):
    """Comparable form of a judgement, for the reproducibility check."""
    return json.dumps({k: v for k, v in x.items() if k not in ("reasons", "detail")}, sort_keys=True)


def verdict_rows(results):
    return [r for r in results if r["ground_truth"] == "verified"]


# ---- report

def outcome(r, tool):
    j = r["tools"].get(tool)
    return j["outcome"] if j else NOT_RUN


def cell(r, tool):
    j = r["tools"].get(tool)
    if not j:
        return "not run"
    s = j["outcome"]
    if tool == "circuitique" and j.get("failed"):
        s += ": " + ", ".join(i for i, _ in j["failed"][:6]) + (" ..." if len(j["failed"]) > 6 else "")
    elif tool == "circuitique" and j.get("withheld") and s == WITHHELD:
        s += ": " + ", ".join(i for i, _ in j["withheld"][:4]) + (" ..." if len(j["withheld"]) > 4 else "")
    elif j.get("new"):
        s += f" ({j['severity']})" if j.get("severity") else ""
        s += ": " + ", ".join(sorted({n["what"][1] if tool == "kicad" else n["what"][0] for n in j["new"]}))
    if j.get("disappeared"):
        s += f"; no longer listed: {', '.join(j['disappeared'])}"
    return s.replace("|", "/")


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]) + "\n"


def tally(rs, tool):
    c = collections.Counter(outcome(r, tool) for r in rs)
    ran = [r for r in rs if outcome(r, tool) not in (NOT_RUN, NOT_APPLICABLE)]
    if not ran:
        return "not run"
    s = f"{c[DETECTED]} / {c[WITHHELD]} / {c[SILENT]} of {len(ran)}"
    return s + (f" ({len(rs) - len(ran)} not run)" if len(ran) < len(rs) else "")


def markdown(doc, names):
    rs = verdict_rows(doc["results"])
    out = ["# Benchmark results\n", "Counts are numbers of cases. Cells read detected / withheld / silent of the cases run. *Detected*: something that "
           "passed on the clean design fails (Circuitique), or there are more findings of some type than on the clean design (the others). *Withheld*: a "
           "pass was taken back without a failure, or no result was given. *Silent*: the case looks like the clean design.\n",
           f"Cases: {len(doc['results'])}; ground truth verified for {len(rs)}; not verified (excluded below): "
           f"{', '.join(r['id'] for r in doc['results'] if r not in rs) or 'none'}.\n",
           table(["tool", "version", "total time, s"], [[n, doc["versions"].get(n, "not run"), doc["seconds"].get(n, "")] for n in names])]
    if doc["repeat"] > 1:
        out.append(f"Repeated {doc['repeat']} times: identical judgement in " + "; ".join(
            f"{n}: {sum(r['reproducible'].get(n, False) for r in rs)} of {sum(n in r['reproducible'] for r in rs)} cases" for n in names) + ".\n")
    for title, part in (("All cases", rs), ("Development part", [r for r in rs if not r["truth"]["held_out"]]), ("Held-out part", [r for r in rs if r["truth"]["held_out"]])):
        rows = []
        for cat in (C.CLEAN, C.EQUIV, C.DESIGN, C.ARTIFACT, C.INFRA, C.OOS):
            g = [r for r in part if r["category"] == cat]
            if g:
                rows.append([cat, *[tally(g, n) for n in names]])
        harmless = [r for r in part if r["truth"]["defect"] is True and not r["truth"]["harmful"]]
        rows.append(["of these, deviations without harm", *[tally(harmless, n) for n in names]])
        out += [f"## {title}\n", table(["category", *names], rows)]
    ctl = [r for r in rs if r["category"] in (C.CLEAN, C.EQUIV)]
    out += ["## False alarms on controls\n", "Every entry is a design without a defect.\n"]
    for cat in (C.CLEAN, C.EQUIV):
        g = [r for r in ctl if r["category"] == cat]
        out.append(table([cat, "class", *names], [[r["id"], r["class"], *[cell(r, n) for n in names]] for r in g]))
    if "circuitique" in names and "kicad" in names:
        out.append("## Circuitique and native KiCad together\n")
        rows = []
        for cat in (C.DESIGN, C.ARTIFACT, C.INFRA, C.OOS):
            g = [r for r in rs if r["category"] == cat and outcome(r, "circuitique") not in (NOT_RUN, NOT_APPLICABLE)]
            f = {k: [] for k in ("both", "only Circuitique", "only KiCad", "neither")}
            for r in g:
                a, b = outcome(r, "circuitique") == DETECTED, outcome(r, "kicad") == DETECTED
                f["both" if a and b else "only Circuitique" if a else "only KiCad" if b else "neither"].append(r["id"])
            rows.append([cat, len(g), *[f"{len(v)}: {' '.join(v)}" if v else "0" for v in f.values()]])
        out.append(table(["category", "cases", "both detect", "only Circuitique", "only KiCad", "neither"], rows))
    out.append("## By defect class\n")
    classes = {}
    for r in rs:
        if r["category"] not in (C.CLEAN, C.EQUIV):
            classes.setdefault((r["category"], r["class"]), []).append(r)
    out.append(table(["category", "class", "cases", *names], [[k[0], k[1], len(v), *[tally(v, n) for n in names]] for k, v in classes.items()]))
    out.append("## Every case\n")
    out.append(table(["id", "held out", "description", "defect", "harmful", "detectable", "violates", *names],
                     [[r["id"], "yes" if r["truth"]["held_out"] else "", r["description"], *[{True: "yes", False: "no", "-": "-"}[r["truth"][k]] for k in ("defect", "harmful", "detectable")],
                       ", ".join(r["truth"]["violates"]), *[cell(r, n) for n in names]] for r in rs]))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="directory for results.json and results.md (created if absent)")
    ap.add_argument("--only", default="", help="comma-separated case ids or id prefixes")
    ap.add_argument("--split", default="all", choices=("all", "dev", "held_out"))
    ap.add_argument("--tools", default="kicad,circuitique,agni,netspec")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--work", help="private working directory, new or made by an earlier run")
    ap.add_argument("--cache", help="directory that keeps rebuilt (rerouted) boards between runs")
    ap.add_argument("--ground-truth-only", action="store_true")
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--circuitique", default="circuitique", help="command to run")
    ap.add_argument("--ngspice", default=os.environ.get("CIRCUITIQUE_NGSPICE"))
    ap.add_argument("--agni")
    ap.add_argument("--netspec")
    a = ap.parse_args()
    truth = yaml.safe_load((HERE / "expected.yaml").read_text())["cases"]
    lib.need({c.id for c in C.CASES} == set(truth) and all(c.category == truth[c.id]["category"] and c.cls == truth[c.id]["class"] for c in C.CASES),
             "cases.py and expected.yaml do not describe the same cases")
    pick = [x for x in a.only.split(",") if x]
    sel = [c for c in C.CASES if (not pick or any(c.id.startswith(p) for p in pick)) and
           (a.split == "all" or truth[c.id]["held_out"] == (a.split == "held_out"))]
    work = lib.Work(a.work)
    for f in (a.out, *([a.cache] if a.cache else [])):
        Path(f).mkdir(parents=True, exist_ok=True)
    cache = Path(a.cache).resolve() if a.cache else work.root / "cache"
    cache.mkdir(exist_ok=True)
    names = [n for n in a.tools.split(",") if n]
    tools = {} if a.ground_truth_only else {n: TOOLS[n](work, a) for n in names}
    versions = {n: (t.version() if t.available() else "not run (not installed)") for n, t in tools.items()}
    tools = {n: t for n, t in tools.items() if t.available()}
    seconds, lock, base_obs = collections.Counter(), threading.Lock(), {}

    def timed(n, d, c, ctx):
        t = time.monotonic()
        try:
            r = tools[n].observe(d, c, ctx)
        except (subprocess.TimeoutExpired, lib.Failed, OSError, ValueError, KeyError) as e:
            r = {"error": f"{type(e).__name__}: {str(e)[:200]}", "found": collections.Counter(), "verdicts": {}, "exit": None, "rc": None, "snap": 0, "said": ""}
        dt = time.monotonic() - t
        with lock:
            seconds[n] += dt
        return r, round(dt, 2)

    def one(c):
        here = work.fresh(f"case-{c.id}")
        rec = {"id": c.id, "base": c.base, "category": c.category, "class": c.cls, "description": c.description,
               "truth": {k: v for k, v in truth[c.id].items() if k not in ("category", "class")}, "tools": {}, "seconds": {}, "reproducible": {}}
        try:
            base, d = C.build(work, c, cache, here)
            rec["evidence"] = C.ground_truth(work, c, base, d, truth[c.id])
            rec["ground_truth"] = "verified"
        except (lib.Failed, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            rec["ground_truth"] = scrub(f"not verified: {type(e).__name__}: {e}", here)[:400]
        else:
            for n in tools:
                obs = []
                ctx = {"base_dir": base}
                for _ in range(a.repeat):
                    o, dt = timed(n, d, c, ctx)
                    obs.append(o)
                    rec["seconds"].setdefault(n, []).append(dt)
                b = base_obs[n, c.base]
                js = [tools[n].judge(c, b, o) for o in obs]
                rec["tools"][n] = js[0]
                if a.repeat > 1:
                    rec["reproducible"][n] = len({stable(j) for j in js}) == 1
                if n == "circuitique":
                    rec["verdicts"] = {k: obs[0].get(k) for k in ("exit", "outcome", "verdicts", "error")}
        work.drop(here)
        print(f"{c.id} {rec['ground_truth'][:160]} " + " ".join(f"{n}={j['outcome']}" for n, j in rec["tools"].items()), flush=True)
        return rec

    snap = work.fresh("examples")        # one state of the examples for the whole run, also when they are edited meanwhile
    for b in (C.S, C.O):
        shutil.copytree(lib.EXAMPLES / b, snap / b, ignore=shutil.ignore_patterns("*.kicad_prl", "__pycache__"))
    lib.EXAMPLES = snap
    for b in sorted({c.base for c in sel}) if tools else ():
        c0 = C.Case("base", b, C.CLEAN, "clean", "", C.nothing)
        here = work.fresh(f"baseline-{b}")
        base, d = C.build(work, c0, cache, here)
        for n in tools:
            base_obs[n, b], _ = timed(n, d, c0, {"base_dir": base})
        work.drop(here)
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(one, sel))
    doc = {"expected_sha256": lib.hashlib.sha256((HERE / "expected.yaml").read_bytes()).hexdigest(), "versions": versions, "repeat": a.repeat, "jobs": a.jobs,
           "seconds": {n: round(s, 1) for n, s in seconds.items()}, "baselines": {}, "results": results}
    for (n, b), o in base_obs.items():
        doc["baselines"].setdefault(b, {})[n] = ({"findings": count_new({}, o["found"]), "error": o["error"]} if "found" in o else
                                                  {k: v for k, v in o.items() if k != "text"})
    out = Path(a.out)
    (out / "results.json").write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")
    (out / "results.md").write_text(markdown(doc, names))
    bad = [r["id"] for r in results if r["ground_truth"] != "verified"]
    print(f"{len(results)} cases, ground truth verified for {len(results) - len(bad)}" + (f"; not verified: {' '.join(bad)}" if bad else ""))
    if not a.work:
        shutil.rmtree(work.root)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
