#!/usr/bin/env python3
"""Demonstration of placement verification once the assembler's convention is stated.

  python examples/placement_demo.py [--out DIR]

An assembly file's rotations mean nothing until somebody says which rotation the assembler calls zero. The sensor_frontend
example's design notes don't say, so its placement requirement M-POS is not verified. This script works on copies of the
example and states a convention for an invented assembler, in a convention file of its own: rotations are measured from
KiCad's footprint zero. With that statement it checks the unchanged assembly file and then two deliberate mistakes.

The convention belongs to this demonstration only. The published example and the cases in benchmarks/ state none, and their
placement rotations stay not verified. Runs the manufacturing engine alone, so it needs neither KiCad nor ngspice.
With --out, the HTML report of every step is kept there. Exit status 0 when every step comes out as described, 1 if not.
"""
import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "sensor_frontend"
CONVENTION = """\
# Invented for examples/placement_demo.py. A real project states what its assembler documents, and says how it knows.
circuitique_convention: 1
name: demonstration assembler
source: examples/placement_demo.py, invented for this demonstration
default: {rotation_offset: 0, status: user}     # the assembler's zero rotation is the footprint's zero in KiCad
"""


def state_convention(d: Path) -> None:
    (d / "conventions").mkdir()
    (d / "conventions" / "demo_assembler.yaml").write_text(CONVENTION, encoding="utf-8")
    req = d / "requirements.yaml"
    text, n = re.subn(r"(?m)^(  placement:\n)", r"\g<1>    convention: conventions/demo_assembler.yaml\n", req.read_text(encoding="utf-8"), count=1)
    if not n:
        raise SystemExit("demo: the example changed, manufacturing.placement was not found in requirements.yaml")
    req.write_text(text, encoding="utf-8")


def set_row(d: Path, ref: str, **new) -> None:
    path = d / "fab" / "assembly_pos.csv"
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    head = rows[0]
    found = [r for r in rows[1:] if r[head.index("Designator")] == ref]
    if len(found) != 1:
        raise SystemExit(f"demo: the example changed, {ref} is not in {path.name} exactly once")
    for column, value in new.items():
        found[0][head.index(column.replace("_", " "))] = value
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, lineterminator="\n").writerows(rows)


def regulator_turned(d: Path) -> None:
    """The assembly file turns the regulator U2 by 180 degrees."""
    set_row(d, "U2", Rotation="180.00")


def header_at_pin_1(d: Path) -> None:
    """The assembly file gives pin 1 of the header J2 (KiCad's anchor) instead of the centre of its body."""
    set_row(d, "J2", Mid_X="12.0000", Mid_Y="3.5000")


def verify(d: Path, html) -> dict:
    out = d / "report.json"
    cmd = [sys.executable, "-m", "circuitique", "verify", str(d / "project.yaml"), "--engine", "manufacturing", "--json", str(out)]
    p = subprocess.run(cmd + (["--html", str(html)] if html else []), capture_output=True, text=True)
    if not out.exists():
        raise SystemExit(f"demo: verify did not write a report\n{p.stdout}{p.stderr}")
    return {r["id"]: r for r in json.loads(out.read_text(encoding="utf-8"))["requirements"]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, help="keep the HTML reports here")
    args = ap.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    steps = [("0_no_convention", "The example as published: no convention for the zero rotation.", [], "not_verified", None),
             ("1_convention", "The same files with the demonstration's convention stated.", [state_convention], "pass", None),
             ("2_regulator_turned", regulator_turned.__doc__, [state_convention, regulator_turned], "fail", "U2"),
             ("3_header_at_pin_1", header_at_pin_1.__doc__, [state_convention, header_at_pin_1], "fail", "J2")]
    as_described = True
    with tempfile.TemporaryDirectory(prefix="circuitique-placement-demo-") as tmp:
        for name, title, changes, want, ref in steps:
            d = Path(tmp) / name
            shutil.copytree(HERE / NAME, d)
            for change in changes:
                change(d)
            got = verify(d, args.out and (args.out / f"{name}.html").resolve())
            m = got["M-POS"]
            ok = m["verdict"] == want and (ref is None or re.search(rf"\b{ref}\b", m["reason"]) is not None)
            as_described = as_described and ok
            print(f"\n{title}")
            print(f"   M-POS-ROWS: {got['M-POS-ROWS']['verdict'].replace('_', ' ')}")
            print(f"   M-POS: {m['verdict'].replace('_', ' ')}: {m['reason'][:200]}")
            if not ok:
                print(f"   NOT AS DESCRIBED: expected {want.replace('_', ' ')}" + (f" naming {ref}" if ref else ""))
    if args.out:
        print(f"\nHTML reports: {args.out}")
    return 0 if as_described else 1


if __name__ == "__main__":
    sys.exit(main())
