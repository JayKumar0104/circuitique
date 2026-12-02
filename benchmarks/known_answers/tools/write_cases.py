#!/usr/bin/env python3
"""Assemble WORKDIR/cases/<case>/ from the exported netlists (build/), the texts (case_texts.py) and the models."""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from case_texts import build  # noqa: E402
from circuits import CASES  # noqa: E402

WORK = os.path.abspath(sys.argv[1])
TOOLS = os.path.dirname(os.path.abspath(__file__))


def main():
    texts = build()
    assert set(texts) == set(CASES), set(texts) ^ set(CASES)
    for case, spec in CASES.items():
        t = texts[case]
        out = os.path.join(WORK, "cases", case)
        os.makedirs(out, exist_ok=False)
        f = spec["file"]
        shutil.copyfile(os.path.join(WORK, "build", case, f + ".net"), os.path.join(out, f + ".net"))
        proj = ("# The actual design files. What they are checked against is in requirements.yaml.\n"
                "circuitique_project: 1\n"
                f"name: {case}\n"
                "intent: requirements.yaml\n"
                "artifacts:\n"
                f"  netlist: {f}.net\n")
        if t["extra"] == "statistics":
            proj += "engines: {statistics: {workers: 1, time_limit: 600 s}}\n"
        open(os.path.join(out, "project.yaml"), "w").write(proj)
        open(os.path.join(out, "requirements.yaml"), "w").write(t["req"])
        open(os.path.join(out, "DESCRIPTION.md"), "w").write(t["desc"])
        if t["models"]:
            os.makedirs(os.path.join(out, "models"))
            for m in t["models"]:
                shutil.copyfile(os.path.join(TOOLS, "models", m), os.path.join(out, "models", m))
        if any(p["lib"] == "project_symbols" for p in spec["parts"]):
            for g in ("sym-lib-table", "project_symbols.kicad_sym"):
                shutil.copyfile(os.path.join(WORK, "build", case, g), os.path.join(out, g))
        print(case, sorted(os.listdir(out)))


if __name__ == "__main__":
    main()
