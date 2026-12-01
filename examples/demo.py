#!/usr/bin/env python3
"""Demonstration: verify a copy of the sensor_frontend example, then the same copy with one deliberate mistake at a time.

  python examples/demo.py [--out DIR]

Works on copies; nothing in the repository is changed. Every line printed comes from running ``circuitique verify``. Engines
that are not installed leave their requirements not verified, and the demonstration says so. With --out, the HTML report of
every step is kept there.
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


def sub(path, pattern, new, count=1):
    text = path.read_text(encoding="utf-8")
    out, n = re.subn(pattern, new, text, count=count, flags=re.S)
    if not n:
        raise SystemExit(f"demo: the example changed, {pattern!r} was not found in {path.name}")
    path.write_text(out, encoding="utf-8")


def table(path, change):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    change(rows)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, lineterminator="\n").writerows(rows)


def wrong_value(d):
    """R1 is 100k instead of 10k, consistently in schematic, netlist, board, BOM and position file."""
    sub(d / f"{NAME}.net", r'(\(ref "R1"\)\s*\(value )"10k"', r'\1"100k"')
    for ext in ("kicad_sch", "kicad_pcb"):
        sub(d / f"{NAME}.{ext}", r'(\(property "Reference" "R1".{0,400}?\(property "Value" )"10k"', r'\1"100k"')
    sub(d / "fab" / "pos.csv", r'("R1",)"10k"', r'\1"100k"')

    def change(rows):
        i = next(n for n, r in enumerate(rows) if "R1" in r[0].split(","))
        others = [x for x in rows[i][0].split(",") if x != "R1"]
        q = rows[0].index("Quantity")
        rest, one = list(rows[i]), list(rows[i])
        rest[0], rest[q] = ",".join(others), str(len(others))
        one[0], one[1], one[q] = "R1", "100k", "1"
        rows[i:i + 1] = [one, rest]
    table(d / "fab" / "bom.csv", change)
    table(d / "fab" / "assembly_pos.csv", lambda rows: [r.__setitem__(1, "100k") for r in rows if r[0] == "R1"])


def same_mistake_in_spec(d):
    """The same mistake, repeated in the connectivity specification: only the simulated behaviour can notice."""
    wrong_value(d)
    sub(d / "spec.yaml", r"(R1:[^\n]*value: )10k", r"\g<1>100k")


def swapped_inputs(d):
    """The op-amp's two inputs are exchanged in the netlist."""
    net = d / f"{NAME}.net"
    s = net.read_text(encoding="utf-8")
    a, b = r'\(ref "U1"\)\s*\(pin "3"\)', r'\(ref "U1"\)\s*\(pin "4"\)'
    ma, mb = re.search(a, s), re.search(b, s)
    first, second = sorted((ma, mb), key=lambda m: m.start())
    net.write_text(s[:first.start()] + second.group(0) + s[first.end():second.start()] + first.group(0) + s[second.end():], encoding="utf-8")


def pin_1_instead_of_centre(d):
    """The placement file gives pin 1 of J1 (KiCad's anchor) instead of the body centre."""
    def change(rows):
        i = [r[0] for r in rows].index("J1")
        x, y = rows[0].index("Mid X"), rows[0].index("Mid Y")
        rows[i][x], rows[i][y] = "4.6000", "21.0000"
    table(d / "fab" / "assembly_pos.csv", change)


def unfitted_part_in_bom(d):
    """The BOM no longer marks R6 as not fitted."""
    def change(rows):
        col = rows[0].index("DNP")
        for r in rows[1:]:
            if "R6" in r[0].split(","):
                r[col] = ""
    table(d / "fab" / "bom.csv", change)


def truncated_gerber(d):
    """The top copper file was cut off during transfer."""
    f = next((d / "fab" / "gerbers").glob("*F_Cu*"))
    data = f.read_bytes()
    f.write_bytes(data[:len(data) // 2])


def stale_schematic_export(d):
    """The schematic was changed after the netlist was exported."""
    sub(d / f"{NAME}.kicad_sch", r'(\(property "Value" )"22uF"', r'\1"2.2uF"')


def relaxed_rule(d):
    """The KiCad project switches off the check for overlapping courtyards."""
    p = d / f"{NAME}.kicad_pro"
    j = json.loads(p.read_text(encoding="utf-8"))
    j["board"]["design_settings"].setdefault("rule_severities", {})["courtyards_overlap"] = "ignore"
    p.write_text(json.dumps(j), encoding="utf-8")


STEPS = [wrong_value, same_mistake_in_spec, swapped_inputs, pin_1_instead_of_centre, unfitted_part_in_bom, truncated_gerber,
         stale_schematic_export, relaxed_rule]


def verify(d, html=None):
    out = d / "report.json"
    cmd = [sys.executable, "-m", "circuitique", "verify", str(d / "project.yaml"), "--json", str(out)] + (["--html", str(html)] if html else [])
    p = subprocess.run(cmd, capture_output=True, text=True)
    if not out.exists():
        raise SystemExit(f"demo: verify did not write a report\n{p.stdout}{p.stderr}")
    rep = json.loads(out.read_text(encoding="utf-8"))
    out.unlink()
    return rep


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, help="keep the HTML reports here")
    args = ap.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="circuitique-demo-") as tmp:
        base = Path(tmp) / "clean"
        shutil.copytree(HERE / NAME, base)
        rep = verify(base, args.out and args.out / "0_clean.html")
        c = rep["counts"]
        print(f"Unmodified design: {rep['outcome']} ({c['pass']} pass, {c['fail']} fail, {c['indeterminate']} indeterminate, {c['not_verified']} not verified)")
        for e in rep["engines"]:
            if e["requirements"] and e["status"] != "completed":
                print(f"  {e['engine']}: {e['status']}, {e['message']}")
        before = {r["id"]: r["verdict"] for r in rep["requirements"]}
        for n, step in enumerate(STEPS, 1):
            d = Path(tmp) / f"step{n}"
            shutil.copytree(HERE / NAME, d)
            step(d)
            rep = verify(d, args.out and args.out / f"{n}_{step.__name__}.html")
            print(f"\n{n}. {step.__doc__}")
            failed = [r for r in rep["requirements"] if r["verdict"] == "fail" and before[r["id"]] != "fail"]
            open_ = [r["id"] for r in rep["requirements"] if before[r["id"]] == "pass" and r["verdict"] not in ("pass", "fail")]
            for r in failed[:6]:
                print(f"   FAIL  {r['id']}: {r['reason'][:150]}")
            if len(failed) > 6:
                print(f"   FAIL  and {len(failed) - 6} more: {', '.join(r['id'] for r in failed[6:])}")
            if open_:
                print(f"   no longer vouched for: {', '.join(open_)}")
            if not failed and not open_:
                print("   nothing noticed it")
    if args.out:
        print(f"\nHTML reports: {args.out}")


if __name__ == "__main__":
    main()
