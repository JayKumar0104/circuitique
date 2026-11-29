import json
import os
import shutil
import stat

import pytest

from circuitverify.cli import main

EX = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")
SPEC, NET, PCB = (os.path.join(EX, f) for f in ("spec.yaml", "opamp_buffer.net", "opamp_buffer.kicad_pcb"))


def test_check_pass_exit_0_and_json(tmp_path, capsys):
    out = tmp_path / "r.json"
    assert main(["check", SPEC, NET, "--pcb", PCB, "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Result: PASS" in text and "sha256" in text
    rep = json.loads(out.read_text())
    assert rep["result"] == "PASS" and rep["findings"] == [] and len(rep["identity"]["files"]) == 3
    assert rep["options"]["pad_parity"] is True
    assert {f["role"] for f in rep["identity"]["files"]} == {"spec", "netlist", "board"}


def test_check_difference_exit_1(tmp_path, capsys):
    spec = tmp_path / "s.yaml"
    spec.write_text(open(SPEC).read().replace("R1: {value: 10k,", "R1: {value: 22k,"))
    out = tmp_path / "r.json"
    assert main(["check", str(spec), NET, "--json", str(out)]) == 1
    assert "[value_mismatch]" in capsys.readouterr().out
    assert json.loads(out.read_text())["counts"] == {"value_mismatch": 1}


def test_compare_net_names_flag(tmp_path):
    spec = tmp_path / "s.yaml"
    spec.write_text(open(SPEC).read().replace("  OUT:  ", "  OUTPUT:"))
    assert main(["check", str(spec), NET]) == 0
    assert main(["check", str(spec), NET, "--compare-net-names"]) == 1


@pytest.mark.parametrize("argv", [
    [], ["check"], ["check", SPEC], ["bogus"], ["check", SPEC, NET, "--nope"],
])
def test_usage_errors_exit_2(argv, capsys):
    assert main(argv) == 2


def test_missing_files_exit_2(tmp_path, capsys):
    assert main(["check", str(tmp_path / "no.yaml"), NET]) == 2
    assert "error:" in capsys.readouterr().err
    assert main(["check", SPEC, str(tmp_path / "no.net")]) == 2
    assert main(["check", SPEC, NET, "--pcb", str(tmp_path / "no.kicad_pcb")]) == 2


def test_malformed_inputs_exit_2(tmp_path, capsys):
    bad_net = tmp_path / "bad.net"
    bad_net.write_text("(export (components")
    assert main(["check", SPEC, str(bad_net)]) == 2
    bad_spec = tmp_path / "bad.yaml"
    bad_spec.write_text("nets: {A: [R1]}")
    assert main(["check", str(bad_spec), NET]) == 2
    bad_pcb = tmp_path / "bad.kicad_pcb"
    bad_pcb.write_text("(kicad_pcb (footprint")
    assert main(["check", SPEC, NET, "--pcb", str(bad_pcb)]) == 2
    not_pcb = tmp_path / "x.kicad_pcb"
    not_pcb.write_text("(export)")
    assert main(["check", SPEC, NET, "--pcb", str(not_pcb)]) == 2
    err = capsys.readouterr().err
    assert err.count("error:") == 4


def test_version_and_help_exit_0(capsys):
    assert main(["--version"]) == 0
    assert main(["--help"]) == 0
    assert "Exit codes" in capsys.readouterr().out


def test_hash_command(tmp_path, capsys):
    out = tmp_path / "m.json"
    assert main(["hash", SPEC, NET, "-o", str(out)]) == 0
    m = json.loads(out.read_text())
    assert [f["path"] for f in m["files"]] == [SPEC, NET]
    assert main(["hash", str(tmp_path / "nope")]) == 2


def test_kicad_cli_version_picked_up_from_path(tmp_path, monkeypatch):
    fake = tmp_path / "kicad-cli"
    fake.write_text("#!/bin/sh\necho 10.0.8\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    out = tmp_path / "m.json"
    assert main(["hash", SPEC, "-o", str(out)]) == 0
    assert json.loads(out.read_text())["kicad_cli_version"] == "10.0.8"


def test_no_kicad_cli_is_fine(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    out = tmp_path / "m.json"
    assert main(["hash", SPEC, "-o", str(out)]) == 0
    assert json.loads(out.read_text())["kicad_cli_version"] is None
