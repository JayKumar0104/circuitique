#!/usr/bin/env python3
"""Demonstration of recommendations: a gap a coverage campaign finds, the recommendation for it, the missing statement taken
from the example's own design notes, and the targeted case run again.

  python examples/recommend_demo.py --out DIR

Works on a copy of examples/opamp_buffer in a private temporary directory; nothing in the repository is changed. The copy starts
from a draft specification that leaves the value of C4 open (the published example states it). That is the situation a pilot
met on a real board, where value changes went unnoticed because the intent left those values open. The value is then taken
from DESCRIPTION.md, the example's design notes, and never from the schematic or the netlist. If the notes did not state it, the
demonstration would stop rather than read it anywhere else.

Needs kicad-cli: the value operators edit the schematic and export it again. Without ngspice the simulated requirements are not
evaluated, and the demonstration says so. Every line printed comes from an executed run. DIR keeps the JSON of each step.

The targeted case is the test the recommendation names, ``circuitique coverage project.yaml --select part=C4 --select
operator=value_x10``. Where this version's coverage campaign takes a selection, its selectors are used as they are; otherwise the
plan is narrowed to the same part and operators here, and the demonstration says which of the two it did.
"""
import argparse
from contextlib import contextmanager
import inspect
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE / "opamp_buffer"
PART = "C4"
OPERATORS = ["value_x10"]


def notes_value(description: Path, ref: str):
    """(value, the line it is on) that the design notes give a part: the 'Value' column of the first row for it in a Markdown table
    with 'Ref' and 'Value' columns. None if the notes state none (or say it is not specified)."""
    head = None
    for line in description.read_text(encoding="utf-8").splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else None
        if not cells:
            head = None
            continue
        if head is None:
            head = cells if "Ref" in cells and "Value" in cells else None
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        row = dict(zip(head, cells))
        if row.get("Ref") == ref:
            value = row.get("Value", "")
            return (value, line.strip()) if value and value.lower() not in ("not specified", "-") else None
    return None


def set_spec_value(spec: Path, ref: str, value):
    """Leave the value of ``ref`` open (value None) or state it, in a specification written as one flow mapping per part."""
    text = spec.read_text(encoding="utf-8")
    line = re.compile(rf"^(  {re.escape(ref)}: \{{)(?:value: [^,}}]+,\s*)?", re.M)
    if not line.search(text):
        raise SystemExit(f"demo: the example changed, {ref} was not found in {spec.name}")
    spec.write_text(line.sub(lambda m: m.group(1) + ("" if value is None else f"value: {json.dumps(value)}, "), text, count=1), encoding="utf-8")


@contextmanager
def narrowed_to(parts):
    """Keep only the mutants of ``parts`` in a campaign's plan (until targeted selection is in the coverage command)."""
    from circuitique.verify import mutators
    real = mutators.plan

    def plan(*a, **k):
        p = real(*a, **k)
        p.mutations = [m for m in p.mutations if set(m.parts) & set(parts)]
        for s in p.sampled:
            s["made"] = sum(1 for m in p.mutations if m.operator == s["operator"])
        return p
    mutators.plan = plan
    try:
        yield
    finally:
        mutators.plan = real


def targeted(run_coverage, project, test: str, parts, operators, timeout: float):
    """Run the recommendation's targeted test: (report, how it was narrowed)."""
    args = shlex.split(test)
    selects = [a for i, a in enumerate(args) if i and args[i - 1] == "--select"]
    try:
        from circuitique.verify.selection import build
    except ImportError:
        build = None
    if build is not None and "selection" in inspect.signature(run_coverage).parameters:
        from circuitique.model import LoadError
        try:
            return (run_coverage(project, cap=0, workers=1, timeout=timeout, selection=build(select=selects)),
                    "with the coverage campaign's own selection: " + " ".join(selects))
        except LoadError as e:
            print(f"   the selection could not be used ({str(e)[:200]}); narrowing the plan here instead")
    with narrowed_to(parts):
        return (run_coverage(project, operators=operators, cap=0, workers=1, timeout=timeout),
                f"narrowed in this script to {', '.join(parts)} and {', '.join(operators)}")


def write(out: Path, name: str, obj) -> None:
    path = out / name
    if path.is_symlink() or (path.exists() and b'"tool": "circuitique"' not in path.read_bytes()[:400000]):
        raise SystemExit(f"demo: refusing to overwrite {path}: it is not an output of this demonstration")
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def outcomes(cov: dict, ref: str) -> list:
    """(mutant, what each check did) for the mutants of one part, as the report says."""
    title = {c["key"]: c["title"] for c in cov["columns"]}
    rows = []
    for m in cov["mutants"]:
        if ref not in m.get("parts", []) or m["state"] != "executed":
            continue
        cells = {k: c["outcome"] for k, c in m["cells"].items() if k in title}
        det = [title[k] for k, o in cells.items() if o in ("detected", "detected_outside")]
        miss = [title[k] for k, o in cells.items() if o in ("missed", "withheld", "noted")]
        failed = sorted(r for r, v in m["verdicts"].items() if v == "fail")
        rows.append((m["id"], det, miss, failed))
    return rows


def _count(result) -> str:
    return "this mutant" if len(result) == 1 else f"these {len(result)} mutants"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="directory for the JSON of each step (made if missing)")
    ap.add_argument("--timeout", type=float, default=60.0, help="limit per external process in seconds (default 60)")
    args = ap.parse_args(argv)
    sys.path.insert(0, str(HERE.parent / "src"))
    from circuitique.verify import kicad_cli
    from circuitique.verify.coverage import run_coverage
    from circuitique.verify.engines.base import find_executable
    from circuitique.verify.project import load_project
    from circuitique.verify.recommend import recommend
    from circuitique.verify.runner import run_project

    if kicad_cli.find() is None:
        print("kicad-cli was not found (PATH or CIRCUITIQUE_KICAD_CLI): the value operators cannot run, so there is nothing to demonstrate.")
        return 3
    sim = find_executable("ngspice", "CIRCUITIQUE_NGSPICE") is not None
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="circuitique-recommend-demo-")).resolve()
    try:
        d = work / "opamp_buffer"
        shutil.copytree(EXAMPLE, d, ignore=shutil.ignore_patterns("tools", "regenerate.sh"))
        set_spec_value(d / "spec.yaml", PART, None)
        print(f"Copy of {EXAMPLE.name} in a private temporary directory. Its spec.yaml leaves the value of {PART} open, as a draft would.")
        if not sim:
            print("ngspice was not found: the simulated requirements are not evaluated in this run.")
        project = load_project(str(d / "project.yaml"))

        print("\n1. Verification of the copy")
        ver = run_project(project, timeout=args.timeout)
        write(out, "verify_before.json", ver)
        c = ver["counts"]
        print(f"   outcome {ver['outcome']}: {c['pass']} pass, {c['fail']} fail, {c['not_verified']} not verified, {c['indeterminate']} indeterminate")

        print(f"\n2. Coverage campaign: {', '.join(OPERATORS)} on every part it applies to")
        cov = run_coverage(project, operators=OPERATORS, cap=0, workers=1, timeout=args.timeout)
        write(out, "coverage_before.json", cov)
        title = {k["key"]: k["title"] for k in cov["columns"]}
        for m in cov["mutants"]:
            if m["state"] != "executed":
                print(f"   {m['id']}: {m['state']} ({m['reason'][:100]})")
                continue
            det = [title[k] for k, x in m["cells"].items() if k in title and x["outcome"] in ("detected", "detected_outside")]
            print(f"   {m['id']}: " + (f"detected by {', '.join(det)}" if det else "noticed by no check"))
        missed = [r for r in cov["analysis"]["residual"] if PART in next(m for m in cov["mutants"] if m["id"] == r["id"]).get("parts", [])]
        if not missed:
            print(f"\n   No change of {PART} went unnoticed, so there is no gap to close for it. Nothing more to show.")
            return 0

        print("\n3. Recommendation for the defects nothing noticed")
        rec = recommend(cov, project)
        write(out, "recommendations_before.json", rec)
        mine = [r for r in rec["recommendations"] if any(e.get("mutant") in {x["id"] for x in missed} for e in r["evidence"])]
        for r in mine:
            print(f"   {r['id']} {r['category'].replace('_', ' ')}, {r['requirement_kind']}: {r['gap']}")
            print(f"      establish: {r['missing_information']}")
            print("      evidence: " + "; ".join(f"{e['mutant']} {e['outcome']} ({', '.join(e['checks'])})" if e.get("mutant") else
                                              e.get("statement") or json.dumps(e) for e in r["evidence"]))
            print("      template:\n" + "\n".join("        " + x for x in (r["template"] or "").splitlines()))
            print(f"      test: {r['targeted_test']}")
        if not mine:
            print("   No recommendation addresses it: nothing more to show.")
            return 0
        target = mine[0]

        print("\n4. The missing facts, from the design notes (DESCRIPTION.md), never from the design files")
        stated = {}
        for ref in target["affects"]["parts"]:
            got = notes_value(d / "DESCRIPTION.md", ref)
            print(f"   {ref}: " + (f"the notes say {got[1]}" if got else "the notes state no value, so none is written"))
            if got:
                stated[ref] = got
        if PART not in stated:
            print(f"   Without a value for {PART} from the notes there is nothing to test; the demonstration stops here.")
            return 0
        value, line = stated[PART]
        for ref, (v, _line) in sorted(stated.items()):
            set_spec_value(d / "spec.yaml", ref, v)
        print("   spec.yaml now states " + ", ".join(f"{ref}: value {v}" for ref, (v, _line) in sorted(stated.items())))

        print("\n5. The targeted case again: " + target["targeted_test"])
        project = load_project(str(d / "project.yaml"))
        after = run_project(project, timeout=args.timeout)
        write(out, "verify_after.json", after)
        net = [r for r in after["requirements"] if r["kind"] == "structure.netlist"]
        for r in net:
            print(f"   before the campaign: {r['id']} is {r['verdict']} on the unmutated copy ({r['reason'][:100]})")
        ops = sorted({e["operator"] for e in target["evidence"] if e.get("operator")})
        tried = {m["id"]: m for m in cov["mutants"]}
        parts = sorted({p for e in target["evidence"] if e.get("mutant") in tried for p in tried[e["mutant"]]["parts"]})
        cov2, how = targeted(run_coverage, project, target["targeted_test"], parts, ops, args.timeout)
        print(f"   run {how}")
        write(out, "coverage_after.json", cov2)
        rec2 = recommend(cov2, project)
        write(out, "recommendations_after.json", rec2)
        before = {mid: (det, miss) for mid, det, miss, _ in outcomes(cov, PART)}
        result = []
        for mid, det, miss, failed in outcomes(cov2, PART):
            b = before.get(mid, ([], []))
            print(f"   {mid}: before " + (f"detected by {', '.join(b[0])}" if b[0] else "noticed by no check") + "; after " +
                  (f"detected by {', '.join(det)} ({', '.join(failed)} failed)" if det else "still noticed by no check"))
            result.append({"mutant": mid, "before": {"detected_by": b[0], "missed_by": b[1]}, "after": {"detected_by": det, "missed_by": miss,
                                                                                                         "failed": failed}})
        still = [r for r in rec2["recommendations"] if r["basis"] == "observed" and any(e.get("mutant") in before for e in r["evidence"])]
        detected = bool(result) and all(x["after"]["detected_by"] for x in result)
        print("\n   " + (f"The statement taken from the notes makes the targeted case fail: the gap is closed for {_count(result)}."
                         if detected else "The new statement does not make every targeted case fail; the gap stays open, and the report says so."))
        if still:
            print(f"   Recommendations still made for these mutants: {', '.join(r['id'] for r in still)}")
        write(out, "summary.json", {"tool": "circuitique", "kind": "recommend_demo", "example": EXAMPLE.name, "part": PART, "value_from_notes": value,
                                    "notes_line": line, "recommendation": {k: target[k] for k in ("category", "missing_information", "requirement_kind",
                                                                                                   "template", "targeted_test")},
                                    "targeted": result, "targeted_run": how, "closed": detected, "simulation_evaluated": sim})
        print(f"\nJSON of every step in {out}")
        return 0
    finally:
        if work.is_dir() and not work.is_symlink() and work.name.startswith("circuitique-recommend-demo-") and \
                os.path.realpath(work) == str(work):
            shutil.rmtree(work)


if __name__ == "__main__":
    sys.exit(main())
