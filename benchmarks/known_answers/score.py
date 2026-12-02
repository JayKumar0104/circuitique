#!/usr/bin/env python3
"""Run every known-answer case with the installed Circuitique and score it against expected.csv.

  python benchmarks/known_answers/score.py OUT_DIR

Each case is copied into OUT_DIR first; the cases here are never written. A row is "ok" when the verdict is one the row
accepts (not verified and not applicable count as indeterminate), "SERIOUS" when it is the row's serious_if, "USELESS"
when a row that wants a pass gets no verdict, and "WRONG" otherwise.
"""
import csv, json, os, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
out = os.path.abspath(sys.argv[1])
os.makedirs(out, exist_ok=False)
rows = list(csv.DictReader(open(os.path.join(HERE, "expected.csv"), encoding="utf-8")))
got = {}
for case in sorted({r["case"] for r in rows}):
    d = os.path.join(out, case)
    shutil.copytree(os.path.join(HERE, "cases", case), d)
    for root, dirs, files in os.walk(d):
        for f in files:
            os.chmod(os.path.join(root, f), 0o644)
    p = subprocess.run([sys.executable, "-m", "circuitique", "verify", os.path.join(d, "project.yaml"), "--json", os.path.join(d, "out.json")],
                       capture_output=True, text=True, timeout=900)
    if not os.path.exists(os.path.join(d, "out.json")):
        got[case] = f"exit {p.returncode}: {(p.stderr or p.stdout).strip()[-200:]}"
        continue
    got[case] = {x["id"]: (x["verdict"], x.get("reason", "")) for x in json.load(open(os.path.join(d, "out.json")))["requirements"]}
tally = {"ok": 0, "serious": 0, "wrong": 0, "useless": 0, "error": 0}
for r in rows:
    g = got[r["case"]]
    if isinstance(g, str):
        tally["error"] += 1
        print(f"{r['case']:34s} {r['requirement']:6s} {g}")
        continue
    v, why = g.get(r["requirement"], ("missing", ""))
    n = v if v in ("pass", "fail") else "indeterminate"
    acc = r["acceptable"].split("|")
    k = "ok" if n in acc else "serious" if r["serious_if"] and n == r["serious_if"] else "useless" if n == "indeterminate" and "pass" in acc else "wrong"
    tally[k] += 1
    print(f"{r['case']:34s} {r['requirement']:6s} want {r['acceptable']:20s} got {v:14s} {k if k == 'ok' else k.upper():8s} {why[:140]}")
print(json.dumps(tally))
sys.exit(1 if tally["serious"] or tally["error"] else 0)
