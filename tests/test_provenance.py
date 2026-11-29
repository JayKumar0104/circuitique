import hashlib

import pytest

from circuitverify import __version__
from circuitverify.model import LoadError
from circuitverify.provenance import make_manifest, sha256_file, utc_now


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
    assert m["tool"] == "circuitverify" and m["tool_version"] == __version__
    assert m["python_version"] == __import__("platform").python_version()
    assert m["created_utc"] == "1970-01-01T00:00:00Z"
    assert m["files"][0]["role"] == "spec" and m["files"][0]["bytes"] == 3
    assert "kicad_cli_version" in m


def test_make_manifest_reads_duplicate_path_once(tmp_path, monkeypatch):
    from circuitverify import provenance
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
