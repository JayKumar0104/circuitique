import json
import os
import shutil
import stat

import pytest

from circuitique.cli import main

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
    monkeypatch.delenv("CIRCUITIQUE_KICAD_CLI", raising=False)
    out = tmp_path / "m.json"
    assert main(["hash", SPEC, "-o", str(out)]) == 0
    assert json.loads(out.read_text())["kicad_cli_version"] == "10.0.8"


def test_no_kicad_cli_is_fine(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("CIRCUITIQUE_KICAD_CLI", raising=False)
    monkeypatch.setattr("circuitique.verify.kicad_cli.LOCATIONS", ())
    out = tmp_path / "m.json"
    assert main(["hash", SPEC, "-o", str(out)]) == 0
    assert json.loads(out.read_text())["kicad_cli_version"] is None


def test_non_utf8_kicad_cli_shim_never_crashes_hash_check_or_mutate(tmp_path, monkeypatch):
    """Codex review 3: a kicad-cli shim emitting byte 0xFF must not crash hash, check, or mutate."""
    fake = tmp_path / "kicad-cli"
    fake.write_text("#!/bin/sh\nprintf '\\377'\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path))
    out_h = tmp_path / "h.json"
    out_c = tmp_path / "c.json"
    out_m = tmp_path / "m.json"
    assert main(["hash", SPEC, "-o", str(out_h)]) == 0
    assert main(["check", SPEC, NET, "--pcb", PCB, "--json", str(out_c)]) == 0
    assert main(["mutate", SPEC, NET, "--max-per-operator", "1", "--json", str(out_m)]) == 0
    assert isinstance(json.loads(out_h.read_text())["kicad_cli_version"], str)
    assert isinstance(json.loads(out_c.read_text())["identity"]["kicad_cli_version"], str)
    assert isinstance(json.loads(out_m.read_text())["identity"]["kicad_cli_version"], str)


def test_mutate_on_example(tmp_path, capsys):
    out = tmp_path / "m.json"
    assert main(["mutate", SPEC, NET, "--pcb", PCB, "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Mutation score (genuine mutants only):" in text and "applies only to the operators" in text
    rep = json.loads(out.read_text())
    s = rep["summary"]
    assert rep["baseline"] == "PASS" and s["all_total"] == len(rep["mutants"])
    assert s["total"] > 200 and s["total"] + len(s["equivalent"]) + len(s["invalid"]) + len(s["ignored"]) == s["all_total"]
    assert s["undetected"] == len([m for m in rep["undetected"] if m["classification"] == "genuine"])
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


def _library_less_footprint_case(tmp_path):
    """R1's footprint is stated without its library, so a footprint change that keeps the name but changes the library
    is read by the check but not reported: a genuine, undetected mutant (score 2/3 for footprint_changed)."""
    net = tmp_path / "lib.net"
    net.write_text('(export (version "E") (components '
                   '(comp (ref "R1") (value "1k") (footprint "A:R") (libsource (lib "L") (part "P"))) '
                   '(comp (ref "R2") (value "1k") (footprint "B:R") (libsource (lib "L") (part "P")))) '
                   '(nets (net (code "1") (name "N1") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1"))) '
                   '(net (code "2") (name "N2") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))', encoding="utf-8")
    spec = tmp_path / "lib.yaml"
    spec.write_text("parts: {R1: {value: 1k, footprint: R}, R2: {value: 1k, footprint: 'B:R'}}\n"
                    "nets: {N1: [R1.1, R2.1], N2: [R1.2, R2.2]}\n", encoding="utf-8")
    return str(spec), str(net)


def test_mutate_fail_under(tmp_path):
    assert main(["mutate", SPEC, NET, "--fail-under", "50"]) == 0
    # Review 7: the J1 / J2 value mutants are out of scope (the spec states no connector values), so the example scores
    # 100 %; the threshold is exercised on a case with a genuine miss.
    assert main(["mutate", SPEC, NET, "--fail-under", "100"]) == 0
    spec, net = _library_less_footprint_case(tmp_path)
    assert main(["mutate", spec, net, "--fail-under", "100"]) == 1
    assert main(["mutate", spec, net, "--fail-under", "50"]) == 0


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


# ---- Review A7: argument domains, score gate, SOURCE_DATE_EPOCH

@pytest.mark.parametrize("extra", [
    ["--max-per-operator", "-1"], ["--max-per-operator", "0"], ["--max-per-operator", "x"],
    ["--max-per-operator", "1" * 4301], ["--seed", "1" * 4301], ["--seed", "abc"],
    ["--fail-under", "nan"], ["--fail-under", "inf"], ["--fail-under", "-1"], ["--fail-under", "100.5"], ["--fail-under", "abc"],
])
def test_invalid_mutate_arguments_exit_2(extra, capsys):
    assert main(["mutate", SPEC, NET] + extra) == 2


def test_gate_with_no_score_is_an_error_not_a_pass():
    from circuitique.cli import score_gate
    assert score_gate(0, 0, None) == "ok"                 # no gate requested: nothing to fail
    assert score_gate(0, 0, __import__("fractions").Fraction(100)) == "no_score"


def test_no_score_with_fail_under_exits_2(monkeypatch, capsys):
    from circuitique import cli
    monkeypatch.setattr(cli, "run_mutation", lambda *a, **k: {"baseline_clean": True, "baseline_findings": [], "seed": 0,
                                                              "cap_per_operator": 1, "mutants": [], "skipped_pads": []})
    assert main(["mutate", SPEC, NET, "--fail-under", "100"]) == 2
    assert "no mutants" in capsys.readouterr().err
    assert main(["mutate", SPEC, NET]) == 0


def test_threshold_comparison_is_exact():
    from fractions import Fraction
    from circuitique.cli import score_gate
    assert score_gate(29, 50, Fraction("58")) == "ok"          # exactly 58 %: 100 * (29 / 50) is 57.99999... in floating point
    assert score_gate(29, 50, Fraction("58.01")) == "below"
    assert score_gate(1, 3, Fraction("33.3")) == "ok" and score_gate(1, 3, Fraction("33.4")) == "below"
    assert score_gate(7, 7, Fraction(100)) == "ok" and score_gate(6, 7, Fraction(100)) == "below"


def test_fail_under_exit_codes(capsys, tmp_path):
    # Review 7: the two connector value mutants are out of scope, so the example passes at 100 %.
    assert main(["mutate", SPEC, NET, "--pcb", PCB, "--fail-under", "100"]) == 0
    assert main(["mutate", SPEC, NET, "--pcb", PCB, "--fail-under", "99"]) == 0
    spec, net = _library_less_footprint_case(tmp_path)
    assert main(["mutate", spec, net, "--fail-under", "100"]) == 1


@pytest.mark.parametrize("val", ["99999999999999999999", "abc", "-5", "1e3", "253402300800"])
def test_invalid_source_date_epoch_exits_2(val, monkeypatch, capsys):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", val)
    assert main(["check", SPEC, NET]) == 2
    assert "SOURCE_DATE_EPOCH" in capsys.readouterr().err


def test_source_date_epoch_empty_is_ignored_and_valid_is_used(monkeypatch, capsys):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "")
    assert main(["check", SPEC, NET]) == 0
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "86400")
    assert main(["check", SPEC, NET]) == 0
    assert "1970-01-02T00:00:00Z" in capsys.readouterr().out


# ---- Review A8: one read per input, hashed and parsed from the same bytes; outputs never overwrite inputs

def test_parsed_bytes_are_the_hashed_bytes(tmp_path, monkeypatch, capsys):
    import hashlib
    from circuitique import cli
    net = tmp_path / "n.net"
    net.write_bytes(open(NET, "rb").read())
    original = net.read_bytes()
    real = cli.read_input
    calls = []

    def racing_read(path):
        data = real(path)
        calls.append(path)
        if path == str(net):                       # the file changes right after it was read
            net.write_bytes(original.replace(b'"R1"', b'"RX"'))
        return data
    monkeypatch.setattr(cli, "read_input", racing_read)
    assert main(["check", SPEC, str(net), "--json", str(tmp_path / "r.json")]) == 0
    rep = json.loads((tmp_path / "r.json").read_text())
    entry = next(f for f in rep["identity"]["files"] if f["role"] == "netlist")
    assert entry["sha256"] == hashlib.sha256(original).hexdigest() and entry["bytes"] == len(original)
    assert calls.count(str(net)) == 1


@pytest.mark.parametrize("which", ["spec", "netlist", "board"])
def test_json_output_may_not_overwrite_an_input(which, tmp_path, capsys):
    files = {"spec": SPEC, "netlist": NET, "board": PCB}
    copies = {}
    for k, v in files.items():
        copies[k] = tmp_path / os.path.basename(v)
        shutil.copy(v, copies[k])
    before = copies[which].read_bytes()
    assert main(["check", str(copies["spec"]), str(copies["netlist"]), "--pcb", str(copies["board"]), "--json", str(copies[which])]) == 2
    assert copies[which].read_bytes() == before
    assert "overwrite" in capsys.readouterr().err


def test_output_alias_through_symlink_hardlink_and_dot_segments(tmp_path, capsys):
    spec = tmp_path / "spec.yaml"
    shutil.copy(SPEC, spec)
    before = spec.read_bytes()
    link = tmp_path / "link.json"
    link.symlink_to(spec)
    hard = tmp_path / "hard.json"
    os.link(spec, hard)
    sub = tmp_path / "sub"
    sub.mkdir()
    for out in (link, hard, sub / ".." / "spec.yaml"):
        assert main(["check", str(spec), NET, "--json", str(out)]) == 2
        assert main(["mutate", str(spec), NET, "--json", str(out)]) == 2
        assert spec.read_bytes() == before


def test_hash_output_may_not_overwrite_an_input(tmp_path, capsys):
    f = tmp_path / "a.txt"
    f.write_text("data")
    assert main(["hash", str(f), "-o", str(f)]) == 2
    assert f.read_text() == "data"


# ---- Class 7: single read on mutate & all inputs, symlinked-dir output aliasing, version fields

def test_mutate_reads_each_input_once_and_hashes_parsed_bytes(tmp_path, monkeypatch, capsys):
    import hashlib
    from circuitique import cli
    spec = tmp_path / "s.yaml"; shutil.copy(SPEC, spec)
    net = tmp_path / "n.net"; shutil.copy(NET, net)
    pcb = tmp_path / "b.kicad_pcb"; shutil.copy(PCB, pcb)
    orig = {str(p): p.read_bytes() for p in (spec, net, pcb)}
    real = cli.read_input
    calls = []

    def racing_read(path):
        data = real(path)
        calls.append(path)
        with open(path, "wb") as fh:
            fh.write(b"CORRUPTED AFTER READ")
        return data

    monkeypatch.setattr(cli, "read_input", racing_read)
    out = tmp_path / "m.json"
    assert main(["mutate", str(spec), str(net), "--pcb", str(pcb), "--max-per-operator", "2", "--json", str(out)]) == 0
    rep = json.loads(out.read_text())
    assert rep["tool_version"] == rep["identity"]["tool_version"]
    assert rep["identity"]["python_version"] == __import__("platform").python_version()
    for p in (spec, net, pcb):
        assert calls.count(str(p)) == 1
        entry = next(f for f in rep["identity"]["files"] if f["path"] == str(p))
        assert entry["sha256"] == hashlib.sha256(orig[str(p)]).hexdigest()
        assert entry["bytes"] == len(orig[str(p)])


def test_output_alias_through_symlinked_dir_and_relative_cwd_refused(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.yaml"; shutil.copy(SPEC, spec)
    before = spec.read_bytes()
    sub = tmp_path / "sub"; sub.mkdir()
    dirlink = tmp_path / "dirlink"
    dirlink.symlink_to(tmp_path)
    sublink = tmp_path / "sublink"
    sublink.symlink_to(sub)
    assert main(["check", str(spec), NET, "--json", str(dirlink / "spec.yaml")]) == 2
    assert main(["hash", str(spec), "-o", str(dirlink / "spec.yaml")]) == 2
    monkeypatch.chdir(tmp_path)
    assert main(["check", "spec.yaml", NET, "--json", "./spec.yaml"]) == 2
    assert main(["mutate", "spec.yaml", NET, "--json", "./sublink/../spec.yaml"]) == 2
    assert main(["hash", "spec.yaml", "-o", "./dirlink/spec.yaml"]) == 2
    assert spec.read_bytes() == before


# ---- Review 4 Class 3: surrogates, invalid escapes, and safe CLI output encoding

def test_review4_yaml_surrogate_exits_2_without_unicode_traceback_subprocess(tmp_path):
    """Codex review 4: nets: {"\\uD800": [U1.2]} with UTF-8 stdout must exit 2, never UnicodeEncodeError."""
    import subprocess
    import sys
    from helpers import make_net

    s = tmp_path / "s.yaml"
    s.write_text('nets: {"\\uD800": [U1.2]}\n', encoding="utf-8")
    n = tmp_path / "n.net"
    n.write_text(make_net({"U1": ("IC", "")}, {"A": [("U1", "1")]}), encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-m", "circuitique", "check", str(s), str(n)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 2
    assert "error:" in r.stderr
    assert "Traceback" not in r.stderr and "UnicodeEncodeError" not in r.stderr


def test_review4_ascii_stdout_never_raises_encoding_traceback_subprocess(tmp_path):
    """CLI output under strict ASCII stdout must render Unicode (e.g. Ω / µ) with backslashreplace, never crash."""
    import subprocess
    import sys
    from helpers import make_net

    s = tmp_path / "s.yaml"
    s.write_text('nets:\n  "Ω_net": [R1.1]\nparts:\n  R1: {value: "10kΩ"}\n', encoding="utf-8")
    n = tmp_path / "n.net"
    n.write_text(make_net({"R1": ("22kΩ", "")}, {"Ω_net": [("R1", "1")]}), encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="ascii")
    r = subprocess.run([sys.executable, "-m", "circuitique", "check", str(s), str(n)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 1
    assert "Traceback" not in r.stderr and "UnicodeEncodeError" not in r.stderr
    assert "value_mismatch" in r.stdout

    # mutate with ASCII stdout (mutated 4k7 -> 47kΩ contains Ω)
    s2 = tmp_path / "s2.yaml"
    s2.write_text('nets:\n  A: [R1.1]\n  B: [R1.2]\nparts:\n  R1: {value: 4k7}\n', encoding="utf-8")
    n2 = tmp_path / "n2.net"
    n2.write_text(make_net({"R1": ("4k7", "")}, {"A": [("R1", "1")], "B": [("R1", "2")]}), encoding="utf-8")
    r2 = subprocess.run([sys.executable, "-m", "circuitique", "mutate", str(s2), str(n2), "--max-per-operator", "2"],
                        capture_output=True, text=True, env=env)
    assert r2.returncode == 0
    assert "Traceback" not in r2.stderr and "UnicodeEncodeError" not in r2.stderr


def test_review4_invalid_kicad_escape_exits_2_end_to_end(tmp_path, capsys):
    s = tmp_path / "s.yaml"
    s.write_text("nets:\n  A: [R1.1]\n")
    n = tmp_path / "n.net"
    n.write_text(r'(export (version "E") (components (comp (ref "R1") (value "10\q"))) (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")))))')
    assert main(["check", str(s), str(n)]) == 2
    err = capsys.readouterr().err
    assert "error:" in err and "Traceback" not in err


# ---- coverage: a selection is checked before anything runs, and a bad one ends with 2

@pytest.fixture
def cov_project(tmp_path, monkeypatch):
    from test_mutators import build
    monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", "/no/such/kicad-cli")
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", "/no/such/ngspice")
    (tmp_path / "p").mkdir()
    return str(build(tmp_path / "p"))


@pytest.mark.parametrize("extra, words", [
    (["--select", "part=RF9"], "part=RF9 matches nothing in this project (did you mean R9?)"),     # R9 is a row of the BOM
    (["--select", "part"], "expected KEY=VALUE"),
    (["--select", "parts=R1"], "unknown key 'parts'"),
    (["--select", "pin=R1"], "a pin is written REF.PIN"),
    (["--select", "part=R1,"], "has an empty value"),
    (["--target", "afe"], "target 'afe' is not defined in the project file's coverage section (it defines no target)"),
    (["--engine", "spice"], "no such engine: spice"),
    (["--select", "part=R9", "--select", "operator=placement_shift"], "not started: the selection matches no mutation"),
])
def test_coverage_selection_errors_exit_2(cov_project, capsys, extra, words):
    assert main(["coverage", cov_project, *extra, "--workers", "1"]) == 2
    err = capsys.readouterr().err
    assert words in err and "Traceback" not in err


def test_coverage_with_a_target_of_the_project_file(cov_project, capsys, tmp_path):
    with open(cov_project, "a") as fh:
        fh.write("coverage:\n  targets:\n    rows: {select: {part: [C2], operator: [bom_*]}, text: the C2 row of the BOM}\n")
    out = tmp_path / "r.json"
    code = main(["coverage", cov_project, "--target", "rows", "--workers", "1", "--json", str(out)])
    rep = json.loads(out.read_text())
    # by hand: the C2/C4 row of the BOM has a value, a quantity, a footprint and can go missing; it has no MPN and is not DNP
    assert code in (0, 3) and [m["id"] for m in rep["mutants"]] == ["bom_value:C2", "bom_quantity:C2", "bom_footprint:C2", "bom_row_missing:C2"]
    text = capsys.readouterr().out
    assert "target rows: the C2 row of the BOM" in text and "COUNTS ARE ABOUT THESE 4 MUTANTS ONLY" in text
    with open(cov_project, "a") as fh:      # a malformed section is a malformed project file
        fh.write("  critical: {R1: ''}\n")
    assert main(["coverage", cov_project]) == 2 and "critical R1: the reason: expected text" in capsys.readouterr().err
