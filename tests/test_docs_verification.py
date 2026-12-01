"""The requirement file printed in docs/VERIFICATION.md is run as it stands, on a correct and on a wrong RC filter."""
import re
from pathlib import Path

import pytest

from circuitique.verify.project import load_project
from circuitique.verify.runner import run_project
from circuitique.verify.spice.simulate import find

DOC = Path(__file__).resolve().parent.parent / "docs" / "VERIFICATION.md"
NET = """(export (version "E") (components
  (comp (ref "J1") (value "Conn_01x02") (libsource (lib "Connector_Generic") (part "Conn_01x02") (description "")))
  (comp (ref "R1") (value "{r}") (libsource (lib "Device") (part "R") (description "Resistor")))
  (comp (ref "C1") (value "100nF") (libsource (lib "Device") (part "C") (description "Unpolarized capacitor"))))
 (libraries (library (logical "Device") (uri "${{KICAD10_SYMBOL_DIR}}/Device.kicad_sym")))
 (nets (net (code "1") (name "VIN") (node (ref "J1") (pin "1")) (node (ref "R1") (pin "1")))
  (net (code "2") (name "GND") (node (ref "J1") (pin "2")) (node (ref "C1") (pin "2")))
  (net (code "3") (name "VOUT") (node (ref "R1") (pin "2")) (node (ref "C1") (pin "1")))))
"""


@pytest.mark.skipif(not find(), reason="ngspice is not installed")
@pytest.mark.parametrize("r, want", [("10k", "pass"), ("100k", "fail"), ("11k", "fail")])
def test_documented_example(tmp_path, r, want):
    text = DOC.read_text(encoding="utf-8")
    intent = next(b for b in re.findall(r"```yaml\n(.*?)```", text, re.S) if b.startswith("circuitique_intent"))
    (tmp_path / "requirements.yaml").write_text(intent, encoding="utf-8")
    (tmp_path / "rc.net").write_text(NET.format(r=r))
    (tmp_path / "spec.yaml").write_text("parts: {J1: {}, R1: {value: 10k}, C1: {value: 100nF}}\n"
                                        "nets: {VIN: [J1.1, R1.1], GND: [J1.2, C1.2], VOUT: [R1.2, C1.1]}\n")
    (tmp_path / "project.yaml").write_text("circuitique_project: 1\nname: rc\nintent: requirements.yaml\nartifacts: {spec: spec.yaml, netlist: rc.net}\n")
    rep = run_project(load_project(str(tmp_path / "project.yaml")))
    got = {x["id"]: x for x in rep["requirements"]}
    # 1 / (2 pi R C) is 159.2 Hz for 10k, 15.9 Hz for 100k and 144.7 Hz for 11k; the accepted range is 150 to 170 Hz
    assert (got["F1"]["verdict"], got["S1"]["verdict"]) == (want, "pass" if r == "10k" else "fail"), got["F1"]["reason"]
