"""End-to-end tests on examples/opamp_buffer (a new example design; not validated hardware)."""
import json
import os
import re
import shutil
import subprocess

import pytest

from circuitique.cli import main
from circuitique.provenance import sha256_file

EX = os.path.join(os.path.dirname(__file__), "..", "examples", "opamp_buffer")
P = lambda f: os.path.join(EX, f)


def test_end_to_end_check_passes(capsys):
    assert main(["check", P("spec.yaml"), P("opamp_buffer.net"), "--pcb", P("opamp_buffer.kicad_pcb")]) == 0
    assert "Result: PASS" in capsys.readouterr().out


def test_committed_files_match_manifest():
    """CI does not need KiCad: the committed example files must be exactly those recorded in manifest.json."""
    man = json.load(open(P("manifest.json")))
    names = {os.path.basename(f["path"]) for f in man["files"]}
    assert {"opamp_buffer.net", "opamp_buffer.kicad_sch", "opamp_buffer.kicad_pcb", "spec.yaml", "DESCRIPTION.md"} <= names
    for f in man["files"]:
        digest, size = sha256_file(P(os.path.basename(f["path"])))
        assert (digest, size) == (f["sha256"], f["bytes"]), f"{f['path']} changed since manifest.json was written"


def test_no_absolute_paths_in_example_files():
    bad = re.compile(r"(/Users/|/home/|/private/|/var/folders/|/tmp/|/Volumes/|/mnt/|~/|file://|\$HOME|[A-Za-z]:[\\\\/]|\\\\Users)")
    for root, _, files in os.walk(EX):
        for fn in files:
            if fn.endswith((".kicad_sch", ".kicad_pcb", ".kicad_pro", ".net", ".yaml", ".md", ".sh", ".py", ".json")):
                text = open(os.path.join(root, fn), encoding="utf-8").read()
                assert not bad.search(text), f"absolute path in {fn}"


def test_example_spec_and_description_are_present_and_the_spec_says_it_was_hand_written():
    """Presence and self-description only: this is NOT evidence of independence (README and LIMITATIONS say so)."""
    text = re.sub(r"[#\s]+", " ", open(P("spec.yaml")).read())
    assert "NOT generated" in text and os.path.exists(P("DESCRIPTION.md"))


def _example_summary(with_board=True, blank=False):
    import copy
    from circuitique.mutate import run_mutation, summarise
    from circuitique.netlist import load_netlist
    from circuitique.pcb import load_pcb
    from circuitique.spec import load_spec
    spec = load_spec(P("spec.yaml"))
    if blank:
        spec = copy.deepcopy(spec)
        for part in spec.parts.values():
            part["value"] = part["footprint"] = None
    board = load_pcb(P("opamp_buffer.kicad_pcb")) if with_board else None
    return summarise(run_mutation(spec, load_netlist(P("opamp_buffer.net")), board, seed=0))


def test_example_mutation_score_is_exactly_the_documented_one():
    s = _example_summary()
    # Review 7: the J1 / J2 value mutants (the spec states no connector values) are out of scope, not genuine misses.
    assert (s["detected"], s["total"], s["all_total"], s["all_detected"]) == (233, 233, 251, 249)
    assert s["undetected_ids"] == []
    assert [m["id"] for m in s["ignored"]] == ["value_changed-005", "value_changed-006"]
    assert all("does not state a value" in m["reason"] for m in s["ignored"])
    assert sorted({e["id"].rsplit("-", 1)[0] for e in s["equivalent"]}) == ["pad_swap", "pin_swap"] and len(s["equivalent"]) == 16
    assert len(s["equivalent_flagged"]) == 16 and s["equivalent_not_flagged"] == []   # false alarms of a pin-specific spec
    assert s["invalid"] == [] and len(s["trivially_detected"]) == 7


def test_example_mutation_score_netlist_only_and_with_a_value_free_spec():
    s = _example_summary(with_board=False)
    assert (s["detected"], s["total"], s["all_total"], len(s["equivalent"]), len(s["ignored"])) == (131, 131, 141, 8, 2)
    s = _example_summary(with_board=False, blank=True)
    # Review 7: a spec that states no values or footprints cannot see the 11 value and 11 footprint mutants; they are
    # out of scope (ignored, with reasons), no longer scored as misses.
    assert (s["detected"], s["total"], len(s["ignored"])) == (111, 111, 22)
    assert s["per_operator"]["value_changed"]["ignored"] == 11 and s["per_operator"]["footprint_changed"]["ignored"] == 11


@pytest.mark.skipif(not os.environ.get("CIRCUITIQUE_TEST_KICAD"), reason="set CIRCUITIQUE_TEST_KICAD=1 (needs kicad-cli on PATH)")
def test_regenerate_netlist_reproduces_committed_file(tmp_path):
    work = tmp_path / "ex"
    shutil.copytree(EX, work)
    subprocess.run(["sh", str(work / "regenerate.sh")], check=True, capture_output=True)
    # a distribution's build reports e.g. "10.0.8-10.0.8~ubuntu24.04.1" in the tool record; everything else must be identical
    tool = lambda t: re.sub(r'\(tool "Eeschema (\d+\.\d+\.\d+)[^"]*"\)', r'(tool "Eeschema \1")', t, count=1)
    assert tool(open(work / "opamp_buffer.net").read()) == open(P("opamp_buffer.net")).read()


def test_a_wrong_spec_is_reported(tmp_path, capsys):
    """If the spec author uses the pin order of the plain MCP6001 (VSS on pin 2) instead of the MCP6001R, the check fails."""
    s = open(P("spec.yaml")).read()
    s = s.replace("GND:    [J1.2, J2.2, C1.2, C2.2, C4.2, R3.2, U1.5]", "GND:    [J1.2, J2.2, C1.2, C2.2, C4.2, R3.2, U1.2]")
    s = s.replace("+5V:    [J1.3, R2.1, C4.1, U1.2]", "+5V:    [J1.3, R2.1, C4.1, U1.5]")
    bad = tmp_path / "wrong_spec.yaml"
    bad.write_text(s)
    assert main(["check", str(bad), P("opamp_buffer.net")]) == 1
    out = capsys.readouterr().out
    assert out.count("[moved_pin]") == 2 and "U1.2" in out and "U1.5" in out
