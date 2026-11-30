"""Review 9 (B): an ignored mutant's reason states the exclusion condition that actually fired, consistently in the text
report, the JSON report and the summary."""
import json

from circuitverify.cli import main
from circuitverify.mutate import _ADD_PREFIXES, _ADD_SUFFIXES, run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import mutate_report, mutate_text
from circuitverify.spec import parse_spec

PCB_HEAD = '(kicad_pcb (version 20260206) (generator "pcbnew") '


def _fp(ref, pads=""):
    return f'(footprint "X:{ref}" (property "Reference" "{ref}") {pads})'


def _by_op(result, op):
    return [m for m in result["mutants"] if m["operator"] == op]


def _report(r):
    s = summarise(r)
    rep = json.loads(json.dumps(mutate_report(r, s, {"files": [], "tool_version": "x", "created_utc": "t"}, {}, False, False)))
    return s, rep, mutate_text(rep)


# --- connected exempt board-only footprint -------------------------------------------------------------------------

NET_U1 = '(export (version "E") (components (comp (ref "U1") (value "~"))) (nets (net (code "1") (name "A") (node (ref "U1") (pin "1")))))'


def test_replay_removed_exempt_board_only_footprint_names_the_glob():
    """Codex review 9 replay: TP1 is board-only, has a pad on net A and is exempt by ignore_parts TP*."""
    sp = parse_spec({"nets": {"A": ["U1.1"]}, "options": {"ignore_parts": ["TP*"]}})
    board = parse_pcb(PCB_HEAD + _fp("U1", '(pad "1" smd rect (net "A"))') + _fp("TP1", '(pad "1" smd rect (net "A"))') + ")")
    r = run_mutation(sp, parse_netlist(NET_U1), board, seed=0, cap=60)
    removed = [m for m in _by_op(r, "board_footprint_removed") if "TP1" in m["description"]]
    assert removed and removed[0]["classification"] == "ignored" and not removed[0]["detected"]
    reason = removed[0]["reason"]
    assert "no pad carrying a net" not in reason, reason
    assert ("removed footprint TP1: a board-only footprint (not in the netlist) that is not named by the specification "
            "and matches ignore_parts 'TP*'") in reason
    s, rep, txt = _report(r)
    ig = {i["id"]: i["reason"] for i in rep["summary"]["ignored"]}
    assert ig[removed[0]["id"]] == reason and f"[{reason}]" in txt


# --- exhausted part_added candidates -------------------------------------------------------------------------------

NET_U12 = ('(export (version "E") (components (comp (ref "U1") (value "~"))) (nets '
           '(net (code "1") (name "A") (node (ref "U1") (pin "1"))) (net (code "2") (name "B") (node (ref "U1") (pin "2")))))')


def _all_candidates(k=1):
    return [f"{pre}{k}" if n == 1 else f"{pre}{k}_{n}" for pre in _ADD_PREFIXES for n in range(1, _ADD_SUFFIXES + 1)]


def _exhausted_board():
    pads = '(pad "1" smd rect (net "A"))', '(pad "2" smd rect (net "B"))'
    return parse_pcb(PCB_HEAD + _fp("U1", " ".join(pads)) + "".join(_fp(c) for c in _all_candidates()) + ")")


def test_replay_exhausted_candidates_reason_says_fallback():
    """Codex review 9 replay: every CVX1 / CVADD1 / ZZMUT1 candidate (and _2.._20) is a padless board-only footprint."""
    assert len(_all_candidates()) == 60
    sp = parse_spec({"nets": {"A": ["U1.1"], "B": ["U1.2"]}, "options": {"ignore_parts": ["CVX*"]}})
    r = run_mutation(sp, parse_netlist(NET_U12), _exhausted_board(), seed=0, cap=1)
    added = _by_op(r, "part_added")
    assert len(added) == 1 and added[0]["description"].startswith("add extra part CVX1_21 ")
    m = added[0]
    assert m["classification"] == "ignored" and not m["detected"]
    assert "first free candidate" not in m["reason"], m["reason"]
    assert ("every candidate reference the part_added operator may generate (CVX, CVADD, ZZMUT<k>[_n], 60 in all) was "
            "already used by the netlist, the specification or the board, so the fallback reference CVX1_21 was taken"
            ) in m["reason"]
    assert "CVX1_21 is not named by the specification and matches ignore_parts 'CVX*'" in m["reason"]
    s, rep, txt = _report(r)
    assert {i["id"]: i["reason"] for i in rep["summary"]["ignored"]}[m["id"]] == m["reason"] and f"[{m['reason']}]" in txt


def test_replay_exhausted_candidates_cli_text_and_json_agree(tmp_path, capsys):
    spec = tmp_path / "spec.yaml"
    spec.write_text('nets: {A: [U1.1], B: [U1.2]}\noptions: {ignore_parts: ["CVX*"]}\n', encoding="utf-8")
    net = tmp_path / "d.net"
    net.write_text(NET_U12, encoding="utf-8")
    pads = '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))'
    pcb = tmp_path / "d.kicad_pcb"
    pcb.write_text(PCB_HEAD + _fp("U1", pads) + "".join(_fp(c) for c in _all_candidates()) + ")", encoding="utf-8")
    js = tmp_path / "out.json"
    code = main(["mutate", str(spec), str(net), "--pcb", str(pcb), "--seed", "0", "--max-per-operator", "1",
                 "--json", str(js)])
    out, _ = capsys.readouterr()
    assert code == 0
    rep = json.loads(js.read_text(encoding="utf-8"))
    added = [m for m in rep["mutants"] if m["operator"] == "part_added"]
    assert len(added) == 1 and "so the fallback reference CVX1_21 was taken" in added[0]["reason"]
    assert f"[{added[0]['reason']}]" in out and "first free candidate" not in out


def test_occupied_but_not_exhausted_still_says_first_free():
    """Only some candidates outside ignore_parts are taken: the first free (ignored) candidate is used, as before."""
    sp = parse_spec({"nets": {"A": ["U1.1"], "B": ["U1.2"]}, "options": {"ignore_parts": ["CVX*", "CVADD*"]}})
    board = parse_pcb(PCB_HEAD + _fp("U1", '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))')
                      + "".join(_fp(c) for c in _all_candidates() if c.startswith("ZZMUT")) + ")")
    r = run_mutation(sp, parse_netlist(NET_U12), board, seed=0, cap=1)
    m = _by_op(r, "part_added")[0]
    assert m["classification"] == "ignored" and m["description"].startswith("add extra part CVX1 ")
    assert "so the first free candidate was taken" in m["reason"] and "fallback" not in m["reason"]


def test_exhausted_fallback_outside_ignore_parts_is_genuine():
    sp = parse_spec({"nets": {"A": ["U1.1"], "B": ["U1.2"]}})
    r = run_mutation(sp, parse_netlist(NET_U12), _exhausted_board(), seed=0, cap=1)
    m = _by_op(r, "part_added")[0]
    assert m["description"].startswith("add extra part CVX1_21 ") and m["classification"] == "genuine" and m["detected"]


def test_board_only_exempt_pad_change_reason_names_the_glob():
    """Audit of the other ignored-reason branches: a pad change on an exempt board-only footprint is ignored because the
    footprint is exempt (a non-exempt board-only footprint with a netted pad would be reported), so the glob is named."""
    sp = parse_spec({"nets": {"A": ["U1.1"]}, "options": {"ignore_parts": ["TP*"]}})
    board = parse_pcb(PCB_HEAD + _fp("U1", '(pad "1" smd rect (net "A"))')
                      + _fp("TP1", '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))') + ")")
    r = run_mutation(sp, parse_netlist(NET_U1), board, seed=0, cap=60)
    pads = [m for m in r["mutants"] if m["operator"] in ("pad_net_changed", "pad_net_cleared", "pad_swap", "pad_removed")
            and "TP1" in m["description"]]
    assert pads
    for m in pads:
        assert m["classification"] == "ignored", m
        assert ("TP1 is a board-only footprint (not in the netlist), so its pads are not compared with the netlist, and "
                "it is not named by the specification and matches ignore_parts 'TP*'") in m["reason"], m["reason"]
