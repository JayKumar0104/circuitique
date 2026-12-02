import hashlib

import pytest

from circuitique import __version__
from circuitique.model import LoadError
from circuitique.provenance import make_manifest, sha256_file, utc_now


def test_sha256_known_answer(tmp_path):
    p = tmp_path / "a.txt"
    p.write_bytes(b"abc")
    d, n = sha256_file(str(p))
    assert d == hashlib.sha256(b"abc").hexdigest() == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert n == 3


def test_manifest_fields(tmp_path, monkeypatch):
    p = tmp_path / "a.txt"
    p.write_bytes(b"abc")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    m = make_manifest([str(p)], {str(p): "spec"})
    assert m["tool"] == "circuitique" and m["tool_version"] == __version__
    assert m["python_version"] == __import__("platform").python_version()
    assert m["created_utc"] == "1970-01-01T00:00:00Z"
    assert m["files"][0]["role"] == "spec" and m["files"][0]["bytes"] == 3
    assert "kicad_cli_version" in m


def test_make_manifest_reads_duplicate_path_once(tmp_path, monkeypatch):
    from circuitique import provenance
    p = tmp_path / "a.txt"
    p.write_bytes(b"first")
    real = provenance.read_input
    calls = []

    def racing(path):
        data = real(path)
        calls.append(path)
        p.write_bytes(b"second-different")
        return data

    monkeypatch.setattr(provenance, "read_input", racing)
    m = make_manifest([str(p), str(p)])
    assert len(calls) == 1
    assert m["files"][0]["sha256"] == m["files"][1]["sha256"] == hashlib.sha256(b"first").hexdigest()


def test_missing_file(tmp_path):
    with pytest.raises(LoadError):
        make_manifest([str(tmp_path / "nope")])


def test_utc_now_format():
    assert len(utc_now()) == 20 and utc_now().endswith("Z")


# ---- Review 3: robust kicad-cli version probe

def test_kicad_cli_version_handles_non_utf8_bytes_timeout_and_failures(tmp_path, monkeypatch):
    import stat
    import subprocess
    from circuitique import provenance

    # Non-UTF-8 byte 0xFF from a real shim on PATH must not raise UnicodeDecodeError
    shim = tmp_path / "kicad-cli"
    shim.write_text("#!/bin/sh\nprintf '\\377\\n'\n")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("CIRCUITIQUE_KICAD_CLI", raising=False)
    ver = provenance.kicad_cli_version()
    assert isinstance(ver, str) and ver != ""

    # Non-zero exit -> "unknown"
    shim.write_text("#!/bin/sh\necho 10.0.8\nexit 1\n")
    assert provenance.kicad_cli_version() == "unknown"

    # Empty output -> "unknown"
    shim.write_text("#!/bin/sh\nexit 0\n")
    assert provenance.kicad_cli_version() == "unknown"

    # Timeout -> "unknown"
    def boom_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd=["kicad-cli", "--version"], timeout=15)

    monkeypatch.setattr(provenance.subprocess, "run", boom_timeout)
    assert provenance.kicad_cli_version() == "unknown"

    # OSError -> "unknown"
    def boom_oserror(*a, **kw):
        raise OSError("exec format error")

    monkeypatch.setattr(provenance.subprocess, "run", boom_oserror)
    assert provenance.kicad_cli_version() == "unknown"


def test_kicad_cli_version_follows_the_variable_the_engines_use(tmp_path, monkeypatch):
    """CIRCUITIQUE_KICAD_CLI names the program for hash, check and mutate as it does for verify; a name that is no
    executable file gives None rather than a fallback to PATH (the same rule as the engines)."""
    import stat
    from circuitique import provenance

    named, onpath = tmp_path / "named", tmp_path / "bin"
    named.mkdir()
    onpath.mkdir()
    for d, v in ((named, "10.0.8"), (onpath, "9.0.0")):
        (d / "kicad-cli").write_text(f"#!/bin/sh\necho {v}\n")
        (d / "kicad-cli").chmod((d / "kicad-cli").stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(onpath))
    monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", str(named / "kicad-cli"))
    assert provenance.kicad_cli_version() == "10.0.8"
    monkeypatch.setenv("CIRCUITIQUE_KICAD_CLI", str(named / "missing"))
    assert provenance.kicad_cli_version() is None
    monkeypatch.delenv("CIRCUITIQUE_KICAD_CLI")
    assert provenance.kicad_cli_version() == "9.0.0"
    # neither the variable nor PATH: KiCad's usual install location, as the engines find it
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr("circuitique.verify.kicad_cli.LOCATIONS", (str(named / "kicad-cli"),))
    assert provenance.kicad_cli_version() == "10.0.8"
