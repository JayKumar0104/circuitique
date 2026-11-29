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


def test_mutate_on_example(tmp_path, capsys):
    out = tmp_path / "m.json"
    assert main(["mutate", SPEC, NET, "--pcb", PCB, "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Mutation score:" in text and "applies only to the operators" in text
    rep = json.loads(out.read_text())
    assert rep["baseline"] == "PASS" and rep["summary"]["total"] == len(rep["mutants"])
    assert rep["summary"]["total"] > 200 and rep["summary"]["undetected"] == len(rep["undetected"])
    assert {f["role"] for f in rep["identity"]["files"]} == {"spec", "netlist", "board"}


def test_mutate_is_deterministic_for_a_seed(tmp_path):
    a, b, c = (tmp_path / n for n in ("a.json", "b.json", "c.json"))
    main(["mutate", SPEC, NET, "--pcb", PCB, "--seed", "7", "--json", str(a)])
    main(["mutate", SPEC, NET, "--pcb", PCB, "--seed", "7", "--json", str(b)])
    main(["mutate", SPEC, NET, "--pcb", PCB, "--seed", "8", "--json", str(c)])
    ja, jb, jc = (json.loads(p.read_text())["mutants"] for p in (a, b, c))
    assert ja == jb and ja != jc


def test_mutate_without_pcb_has_no_board_operators(tmp_path):
    out = tmp_path / "m.json"
    assert main(["mutate", SPEC, NET, "--json", str(out)]) == 0
    ops = {m["operator"] for m in json.loads(out.read_text())["mutants"]}
    assert "pad_swap" not in ops and "pin_swap" in ops


def test_mutate_max_per_operator(tmp_path):
    out = tmp_path / "m.json"
    main(["mutate", SPEC, NET, "--max-per-operator", "3", "--json", str(out)])
    per = json.loads(out.read_text())["summary"]["per_operator"]
    assert max(v["total"] for v in per.values()) == 3


def test_mutate_aborts_when_baseline_fails(tmp_path, capsys):
    spec = tmp_path / "s.yaml"
    spec.write_text(open(SPEC).read().replace("R1: {value: 10k,", "R1: {value: 22k,"))
    out = tmp_path / "m.json"
    assert main(["mutate", str(spec), NET, "--json", str(out)]) == 1
    assert "Baseline: FAIL" in capsys.readouterr().out
    rep = json.loads(out.read_text())
    assert rep["baseline"] == "FAIL" and rep["mutants"] == [] and rep["summary"] is None


def test_mutate_fail_under(tmp_path):
    assert main(["mutate", SPEC, NET, "--fail-under", "50"]) == 0
    assert main(["mutate", SPEC, NET, "--fail-under", "100"]) == 1      # the J1 / J2 value mutants are undetected


def test_mutate_usage_and_input_errors(tmp_path):
    assert main(["mutate", SPEC]) == 2
    assert main(["mutate", SPEC, str(tmp_path / "nope.net")]) == 2


def test_binary_netlist_and_board_exit_2(tmp_path, capsys):
    b = tmp_path / "bin.net"
    b.write_bytes(b"\xff\xfe\x00\x80\x81")
    assert main(["check", SPEC, str(b)]) == 2
    assert main(["check", SPEC, NET, "--pcb", str(b)]) == 2
    assert capsys.readouterr().err.count("error:") == 2
    assert main(["check", SPEC, str(tmp_path)]) == 2          # a directory


# ---- Review A1: malformed KiCad records exit 2 through the CLI (they used to raise AttributeError or pass)

def _edited(tmp_path, name, old, new):
    text = open(os.path.join(EX, name)).read()
    assert old in text
    p = tmp_path / name
    p.write_text(text.replace(old, new, 1))
    return str(p)


def test_malformed_component_ref_exits_2(tmp_path, capsys):
    net = _edited(tmp_path, "opamp_buffer.net", '(ref "R1")', "(ref (oops more))")
    assert main(["check", SPEC, net]) == 2
    assert "error:" in capsys.readouterr().err


def test_malformed_pad_net_exits_2(tmp_path, capsys):
    pcb = _edited(tmp_path, "opamp_buffer.kicad_pcb", '(net "/OUT")', "(net (oops more))")
    assert main(["check", SPEC, NET, "--pcb", pcb]) == 2


def test_undeclared_ref_in_net_exits_2_not_pass(tmp_path, capsys):
    net = _edited(tmp_path, "opamp_buffer.net", '\t\t\t\t(ref "J1")\n\t\t\t\t(pin "1")', '\t\t\t\t(ref "X9")\n\t\t\t\t(pin "1")')
    assert main(["check", SPEC, net]) == 2
    assert "X9" in capsys.readouterr().err
